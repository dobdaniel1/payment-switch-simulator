"""API keys. Terminals act only for their own terminal and merchant; the operator acts for all."""

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from .api.deps import get_session
from .models import Terminal

bearer = HTTPBearer(auto_error=False, description="Terminal key or operator key")

# The same answer for a missing, malformed or unknown key, so a caller learns nothing.
UNAUTHORIZED = HTTPException(
    status.HTTP_401_UNAUTHORIZED,
    "Missing or invalid API key",
    headers={"WWW-Authenticate": "Bearer"},
)


def new_key() -> str:
    return secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    """Keys are random and long, so a plain SHA-256 is enough; only the hash is stored."""
    return hashlib.sha256(key.encode()).hexdigest()


@dataclass(frozen=True)
class Caller:
    terminal_id: str | None = None
    merchant_id: str | None = None

    @property
    def is_operator(self) -> bool:
        return self.terminal_id is None

    def owns(self, terminal_id: str) -> bool:
        return self.is_operator or terminal_id == self.terminal_id


OPERATOR = Caller()


def authenticate(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    session: Annotated[Session, Depends(get_session)],
) -> Caller:
    if credentials is None or not credentials.credentials:
        raise UNAUTHORIZED
    key = credentials.credentials
    operator_key = request.app.state.operator_key
    if operator_key and hmac.compare_digest(key.encode(), operator_key.encode()):
        return OPERATOR
    terminal = session.scalar(select(Terminal).where(Terminal.key_hash == hash_key(key)))
    if terminal is None:
        raise UNAUTHORIZED
    return Caller(terminal.terminal_id, terminal.merchant_id)


CallerDep = Annotated[Caller, Depends(authenticate)]


def require_operator(caller: CallerDep) -> Caller:
    if not caller.is_operator:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Operator key required")
    return caller


def forbid_other_terminal(caller: Caller, terminal_id: str, merchant_id: str | None = None):
    if not caller.owns(terminal_id) or (
        merchant_id is not None and not caller.is_operator and merchant_id != caller.merchant_id
    ):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "This key cannot act for that terminal or merchant"
        )
