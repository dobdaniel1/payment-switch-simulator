from collections.abc import Callable
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from ..models import ReversalAdvice, Transaction
from ..schemas import (
    AuthorizationRequest,
    RetryResult,
    ReversalByOriginal,
    ReversalRecorded,
    TransactionOut,
)
from ..security import CallerDep, forbid_other_terminal, require_operator
from ..services import authorization
from .deps import get_clock, get_session

router = APIRouter(prefix="/v1", tags=["transactions"])
SessionDep = Annotated[Session, Depends(get_session)]
ClockDep = Annotated[Callable[[], datetime], Depends(get_clock)]


@router.post("/transactions", response_model=TransactionOut, status_code=status.HTTP_201_CREATED)
def create_transaction(
    req: AuthorizationRequest,
    response: Response,
    session: SessionDep,
    clock: ClockDep,
    caller: CallerDep,
):
    """Authorize a purchase or refund. A repeated terminal and STAN on the same day returns
    the original result with duplicate=true instead of charging twice. A terminal key may only
    send for its own terminal and merchant."""
    forbid_other_terminal(caller, req.terminal_id, req.merchant_id)
    txn, duplicate = authorization.authorize(session, req, clock())
    if duplicate:
        response.status_code = status.HTTP_200_OK
    return TransactionOut.model_validate(txn).model_copy(update={"duplicate": duplicate})


@router.get("/transactions", response_model=list[TransactionOut])
def list_transactions(
    session: SessionDep,
    caller: CallerDep,
    status_filter: Annotated[
        str | None, Query(alias="status", pattern=r"^[A-Za-z_]{1,20}$")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
    before: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9-]{1,36}$")] = None,
):
    """Newest first; the id breaks ties. For paging, pass the last id of the previous page as
    before: new transactions do not shift later pages, as they do with offset.
    A terminal key sees only its own terminal's transactions."""
    query = (
        select(Transaction)
        .order_by(Transaction.created_at.desc(), Transaction.id)
        .offset(offset)
        .limit(limit)
    )
    if before:
        last = authorization.get(session, before, caller)
        query = query.where(
            or_(
                Transaction.created_at < last.created_at,
                and_(Transaction.created_at == last.created_at, Transaction.id > last.id),
            )
        )
    if status_filter:
        query = query.where(Transaction.status == status_filter.upper())
    if not caller.is_operator:
        query = query.where(Transaction.terminal_id == caller.terminal_id)
    return session.scalars(query).all()


@router.get("/transactions/{txn_id}", response_model=TransactionOut)
def get_transaction(txn_id: str, session: SessionDep, caller: CallerDep):
    return authorization.get(session, txn_id, caller)


@router.post("/transactions/{txn_id}/reversal", response_model=TransactionOut)
def reverse_transaction(txn_id: str, session: SessionDep, clock: ClockDep, caller: CallerDep):
    authorization.get(session, txn_id, caller)
    return authorization.reverse(session, txn_id, clock())


@router.post("/transactions/{txn_id}/void", response_model=TransactionOut)
def void_transaction(txn_id: str, session: SessionDep, caller: CallerDep):
    """The merchant cancels an approved sale or refund before settlement. Unlike a reversal, which
    the system sends when an outcome is unknown, a void is a deliberate cancellation."""
    authorization.get(session, txn_id, caller)
    return authorization.void(session, txn_id)


@router.post(
    "/reversals",
    response_model=TransactionOut,
    responses={202: {"model": ReversalRecorded, "description": "Original not found yet"}},
)
def reverse_by_original(
    req: ReversalByOriginal, session: SessionDep, clock: ClockDep, caller: CallerDep
):
    """Reverse by terminal and STAN, for a terminal that timed out and never got the transaction
    id. If the original has not arrived yet, the reversal is recorded and applied when it does.
    A declined original is returned unchanged."""
    forbid_other_terminal(caller, req.terminal_id)
    result = authorization.reverse_by_original(session, req, clock())
    if isinstance(result, ReversalAdvice):
        recorded = ReversalRecorded(
            terminal_id=result.terminal_id, stan=result.stan, business_date=result.business_date
        )
        return JSONResponse(recorded.model_dump(mode="json"), status_code=status.HTTP_202_ACCEPTED)
    return result


@router.post(
    "/reversals/retry", response_model=RetryResult, dependencies=[Depends(require_operator)]
)
def retry_reversals(session: SessionDep):
    delivered, pending = authorization.retry_pending_reversals(session)
    return RetryResult(delivered=delivered, still_pending=pending)
