from datetime import date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Date,
    DateTime,
    ForeignKey,
    Sequence,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base

APPROVED = "APPROVED"
DECLINED = "DECLINED"
REVERSED = "REVERSED"
REVERSAL_PENDING = "REVERSAL_PENDING"
# A void is the merchant cancelling a sale. A reversal is the system undoing one whose outcome
# is unknown.
VOIDED = "VOIDED"
VOID_PENDING = "VOID_PENDING"


class Host(Base):
    __tablename__ = "hosts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="up")


class Route(Base):
    __tablename__ = "routes"

    prefix: Mapped[str] = mapped_column(String(11), primary_key=True)
    primary_host_id: Mapped[str] = mapped_column(ForeignKey("hosts.id"))
    fallback_host_id: Mapped[str | None] = mapped_column(ForeignKey("hosts.id"), nullable=True)


class SettlementBatch(Base):
    __tablename__ = "settlement_batches"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    business_date: Mapped[date] = mapped_column(Date)
    closed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    transaction_count: Mapped[int]
    totals: Mapped[dict] = mapped_column(JSON)


# Created on PostgreSQL by create_all. SQLite has no sequences and uses RrnCounter instead.
RRN_SEQUENCE = Sequence("rrn_seq", metadata=Base.metadata)


class RrnCounter(Base):
    """Sequence stand-in for SQLite, which serializes writes anyway."""

    __tablename__ = "rrn_counter"

    name: Mapped[str] = mapped_column(String(16), primary_key=True)
    value: Mapped[int] = mapped_column(BigInteger)


class ReversalAdvice(Base):
    """A terminal asked to reverse a purchase the switch had not recorded yet.

    If that purchase arrives later, it is reversed as soon as it is approved.
    """

    __tablename__ = "reversal_advices"
    __table_args__ = (UniqueConstraint("terminal_id", "stan", "business_date"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    terminal_id: Mapped[str] = mapped_column(String(8))
    stan: Mapped[str] = mapped_column(String(6))
    business_date: Mapped[date] = mapped_column(Date)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    transaction_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class Terminal(Base):
    """A terminal allowed to send transactions for one merchant. Only its key's hash is kept."""

    __tablename__ = "terminals"

    terminal_id: Mapped[str] = mapped_column(String(8), primary_key=True)
    merchant_id: Mapped[str] = mapped_column(String(15))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Transaction(Base):
    __tablename__ = "transactions"
    __table_args__ = (UniqueConstraint("terminal_id", "stan", "business_date"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    business_date: Mapped[date] = mapped_column(Date, index=True)
    type: Mapped[str] = mapped_column(String(16))
    stan: Mapped[str] = mapped_column(String(6))
    rrn: Mapped[str] = mapped_column(String(12), unique=True)
    terminal_id: Mapped[str] = mapped_column(String(8))
    merchant_id: Mapped[str] = mapped_column(String(15))
    pan_masked: Mapped[str] = mapped_column(String(19))
    pan_hash: Mapped[str] = mapped_column(String(64), index=True)
    amount: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    host_id: Mapped[str | None] = mapped_column(ForeignKey("hosts.id"), nullable=True)
    response_code: Mapped[str] = mapped_column(String(2))
    auth_code: Mapped[str | None] = mapped_column(String(6), nullable=True)
    status: Mapped[str] = mapped_column(String(20), index=True)
    attempts: Mapped[list] = mapped_column(JSON, default=list)
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    batch_id: Mapped[str | None] = mapped_column(
        ForeignKey("settlement_batches.id"), nullable=True, index=True
    )
