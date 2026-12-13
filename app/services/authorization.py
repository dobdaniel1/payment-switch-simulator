import uuid
from datetime import date, datetime

from sqlalchemy import select, text
from sqlalchemy.dialects import sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import hosts
from ..cards import hash_pan, luhn_valid, mask_pan
from ..config import settings
from ..errors import Conflict, NotFound
from ..models import (
    APPROVED,
    DECLINED,
    REVERSAL_PENDING,
    REVERSED,
    RRN_SEQUENCE,
    VOID_PENDING,
    VOIDED,
    Host,
    ReversalAdvice,
    RrnCounter,
    Transaction,
)
from ..schemas import AuthorizationRequest, ReversalByOriginal
from ..security import OPERATOR, Caller
from .routing import resolve


def _next_sequence(session: Session) -> int:
    if session.get_bind().dialect.name == "postgresql":  # pragma: no cover (Docker and load tests)
        # No row lock, so concurrent authorizations never wait on each other.
        return session.execute(RRN_SEQUENCE.next_value()).scalar_one()
    return session.execute(
        sqlite.insert(RrnCounter)
        .values(name="rrn", value=1)
        .on_conflict_do_update(index_elements=["name"], set_={"value": RrnCounter.value + 1})
        .returning(RrnCounter.value)
    ).scalar_one()


def _next_rrn(session: Session, now: datetime) -> str:
    """YDDDHH plus the last 6 digits of a sequence, unique while an hour has under a million
    transactions. Random digits collided after a few thousand transactions an hour."""
    return f"{now:%y}"[-1] + f"{now:%j%H}" + f"{_next_sequence(session) % 1_000_000:06d}"


def _lock_original(
    session: Session, terminal_id: str, stan: str, business_date: date, *, reversal: bool
) -> None:
    """A purchase and a reversal of it take turns, so neither can miss the other.

    Without this, a reversal arriving while its purchase is still in flight could find nothing,
    record itself, and commit at the same moment the purchase commits without seeing it.
    Purchases share the lock, so identical retries never queue behind each other; the unique
    constraint already settles those.
    """
    if session.get_bind().dialect.name == "postgresql":  # pragma: no cover (SQLite has one writer)
        lock = "pg_advisory_xact_lock" if reversal else "pg_advisory_xact_lock_shared"
        key = f"{terminal_id}:{stan}:{business_date}"
        session.execute(text(f"SELECT {lock}(hashtext(:key))"), {"key": key})


def _original(session: Session, terminal_id: str, stan: str, business_date: date):
    return session.scalar(
        select(Transaction).where(
            Transaction.terminal_id == terminal_id,
            Transaction.stan == stan,
            Transaction.business_date == business_date,
        )
    )


def _find_duplicate(session: Session, req: AuthorizationRequest, now: datetime):
    return _original(session, req.terminal_id, req.stan, now.date())


def _advice(session: Session, terminal_id: str, stan: str, business_date: date):
    return session.scalar(
        select(ReversalAdvice).where(
            ReversalAdvice.terminal_id == terminal_id,
            ReversalAdvice.stan == stan,
            ReversalAdvice.business_date == business_date,
        )
    )


def _send_to_hosts(session: Session, req: AuthorizationRequest, now: datetime):
    """Try the primary host then the fallback. Returns (code, auth_code, host_id, attempts)."""
    if not luhn_valid(req.pan):
        return "14", None, None, []
    route = resolve(session, req.pan)
    if route is None:
        return "92", None, None, []

    attempts = []
    for host_id in filter(None, (route.primary_host_id, route.fallback_host_id)):
        host = session.get(Host, host_id)
        try:
            code, auth = hosts.authorize(
                host,
                txn_type=req.type,
                pan=req.pan,
                expiry=req.expiry,
                amount=req.amount,
                stan=req.stan,
                today=now.date(),
            )
        except hosts.HostUnavailable:
            attempts.append({"host": host_id, "result": "unavailable"})
            continue
        except hosts.HostTimeout:
            # A late approval may still arrive at the issuer, so reverse before failing over.
            attempts.append({"host": host_id, "result": "timeout", "reversal_sent": True})
            continue
        attempts.append({"host": host_id, "result": code})
        return code, auth, host_id, attempts
    return "91", None, None, attempts


def authorize(
    session: Session, req: AuthorizationRequest, now: datetime
) -> tuple[Transaction, bool]:
    """Returns the transaction and whether it was a duplicate of an earlier request."""
    _lock_original(session, req.terminal_id, req.stan, now.date(), reversal=False)
    if existing := _find_duplicate(session, req, now):
        return existing, True

    code, auth, host_id, attempts = _send_to_hosts(session, req, now)
    txn = Transaction(
        id=str(uuid.uuid4()),
        created_at=now,
        business_date=now.date(),
        type=req.type,
        stan=req.stan,
        rrn=_next_rrn(session, now),
        terminal_id=req.terminal_id,
        merchant_id=req.merchant_id,
        pan_masked=mask_pan(req.pan),
        pan_hash=hash_pan(req.pan, settings.pan_hash_key),
        amount=req.amount,
        currency=req.currency,
        host_id=host_id,
        response_code=code,
        auth_code=auth,
        status=APPROVED if code == "00" else DECLINED,
        attempts=attempts,
    )
    # The terminal already gave up on this purchase and asked for it to be reversed.
    if advice := _advice(session, req.terminal_id, req.stan, now.date()):
        advice.transaction_id = txn.id
        if txn.status == APPROVED:
            _apply_reversal(session, txn, now)
    session.add(txn)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        # Lost a race with an identical request. Any other conflict is a real error.
        if existing := _find_duplicate(session, req, now):
            return existing, True
        raise
    return txn, False


def get(session: Session, txn_id: str, caller: Caller = OPERATOR) -> Transaction:
    """Another terminal's transaction is reported as not found, so its id stays private."""
    txn = session.get(Transaction, txn_id)
    if txn is None or not caller.owns(txn.terminal_id):
        raise NotFound(f"Transaction {txn_id} not found")
    return txn


CANCELLED = (REVERSED, REVERSAL_PENDING, VOIDED, VOID_PENDING)


def reverse(session: Session, txn_id: str, now: datetime) -> Transaction:
    """Reverse an approved transaction. Repeating it is safe; a voided one is left as it is."""
    txn = get(session, txn_id)
    if txn.status in CANCELLED:
        return txn
    if txn.status != APPROVED:
        raise Conflict(f"Only approved transactions can be reversed, status is {txn.status}")
    if txn.batch_id:
        raise Conflict("Transaction is already settled; raise a refund instead")
    _apply_reversal(session, txn, now)
    session.commit()
    return txn


def void(session: Session, txn_id: str) -> Transaction:
    """The merchant cancels an approved transaction before settlement. The issuer is told so it can
    release the hold; while its host is unreachable the void waits as VOID_PENDING. Repeating the
    call is safe."""
    txn = get(session, txn_id)
    if txn.status in (VOIDED, VOID_PENDING):
        return txn
    if txn.status != APPROVED:
        raise Conflict(f"Only approved transactions can be voided, status is {txn.status}")
    if txn.batch_id:
        raise Conflict("Transaction is already settled; raise a refund instead")
    delivered = hosts.deliver_reversal(session.get(Host, txn.host_id))
    txn.status = VOIDED if delivered else VOID_PENDING
    session.commit()
    return txn


def _apply_reversal(session: Session, txn: Transaction, now: datetime) -> None:
    txn.reversed_at = now
    delivered = hosts.deliver_reversal(session.get(Host, txn.host_id))
    txn.status = REVERSED if delivered else REVERSAL_PENDING


def reverse_by_original(
    session: Session, req: ReversalByOriginal, now: datetime
) -> Transaction | ReversalAdvice:
    """Reverse by terminal and STAN, as a terminal does after a timeout without a transaction id.

    Returns the transaction when the original is known (a declined one is left as it is), or
    the recorded advice when it is not, so the original is reversed if it arrives later.
    """
    day = req.business_date or now.date()
    _lock_original(session, req.terminal_id, req.stan, day, reversal=True)
    txn = _original(session, req.terminal_id, req.stan, day)
    if txn is not None:
        return txn if txn.status in (DECLINED, *CANCELLED) else reverse(session, txn.id, now)
    advice = _advice(session, req.terminal_id, req.stan, day)
    if advice is None:
        advice = ReversalAdvice(
            id=str(uuid.uuid4()),
            terminal_id=req.terminal_id,
            stan=req.stan,
            business_date=day,
            received_at=now,
        )
        session.add(advice)
        session.commit()
    return advice


def retry_pending_reversals(session: Session) -> tuple[list[str], list[str]]:
    """Store and forward: resend queued reversals and voids to hosts that are back up."""
    delivered, pending = [], []
    queued = select(Transaction).where(Transaction.status.in_((REVERSAL_PENDING, VOID_PENDING)))
    for txn in session.scalars(queued):
        if hosts.deliver_reversal(session.get(Host, txn.host_id)):
            txn.status = VOIDED if txn.status == VOID_PENDING else REVERSED
            delivered.append(txn.id)
        else:
            pending.append(txn.id)
    session.commit()
    return delivered, pending
