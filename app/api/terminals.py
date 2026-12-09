from collections.abc import Callable
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Path, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import NotFound
from ..models import Terminal
from ..schemas import TERMINAL_ID, TerminalKey, TerminalOut, TerminalProvision
from ..security import hash_key, new_key, require_operator
from .deps import get_clock, get_session

router = APIRouter(
    prefix="/v1/terminals", tags=["terminals"], dependencies=[Depends(require_operator)]
)
SessionDep = Annotated[Session, Depends(get_session)]
TerminalId = Annotated[str, Path(pattern=TERMINAL_ID)]


@router.get("", response_model=list[TerminalOut])
def list_terminals(session: SessionDep):
    return session.scalars(select(Terminal).order_by(Terminal.terminal_id)).all()


@router.put("/{terminal_id}", response_model=TerminalKey)
def issue_key(
    terminal_id: TerminalId,
    req: TerminalProvision,
    session: SessionDep,
    clock: Annotated[Callable[[], datetime], Depends(get_clock)],
):
    """Register a terminal for a merchant and issue its key. Calling again replaces the key, so
    the old one stops working at once. The key is shown only in this response."""
    key = new_key()
    terminal = session.get(Terminal, terminal_id) or Terminal(terminal_id=terminal_id)
    terminal.merchant_id = req.merchant_id
    terminal.key_hash = hash_key(key)
    terminal.issued_at = clock()
    session.add(terminal)
    session.commit()
    return TerminalKey(**TerminalOut.model_validate(terminal).model_dump(), api_key=key)


@router.delete("/{terminal_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_terminal(terminal_id: TerminalId, session: SessionDep):
    terminal = session.get(Terminal, terminal_id)
    if terminal is None:
        raise NotFound(f"Terminal {terminal_id} not found")
    session.delete(terminal)
    session.commit()
