import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session

from .api import network, settlement, transactions
from .api.deps import get_session
from .config import settings
from .db import Base, Database
from .deadline import Deadline
from .errors import Conflict, InvalidInput, NotFound
from .seed import reset, seed

STATIC = Path(__file__).parent / "static"
READY_TIMEOUT = 1.0


def create_app(database_url: str | None = None, request_timeout: float | None = None) -> FastAPI:
    app = FastAPI(
        title="Payment Switch Simulator",
        version="0.2.0",
        description="Routes card transactions to simulated issuer hosts, with failover, "
        "reversals, settlement and reconciliation.",
    )
    db = Database(database_url or settings.database_url)
    Base.metadata.create_all(db.engine)
    with db.sessions() as session:
        seed(session)
    app.state.db = db
    # Readiness checks get their own threads, so busy request threads cannot delay them.
    ready_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ready")

    for exc_type, code in ((NotFound, 404), (Conflict, 409), (InvalidInput, 422)):
        app.add_exception_handler(
            exc_type,
            lambda _req, exc, code=code: JSONResponse({"detail": str(exc)}, status_code=code),
        )

    app.include_router(transactions.router)
    app.include_router(network.router)
    app.include_router(settlement.router)

    # Both checks are async so they run on the event loop, not on the request threads that a
    # stalled database can use up.
    @app.get("/health", tags=["ops"])
    async def health():
        """Liveness: the process is up and serving. Says nothing about the database."""
        return {"status": "ok"}

    @app.get("/ready", tags=["ops"])
    async def ready():
        """Readiness: the database answers within a second. Route traffic here only on 200."""
        loop = asyncio.get_running_loop()
        try:
            await asyncio.wait_for(loop.run_in_executor(ready_pool, db.ping), READY_TIMEOUT)
        except Exception:  # any failure to reach the database means not ready
            return JSONResponse({"status": "unavailable", "database": "unreachable"}, 503)
        return {"status": "ready", "database": "ok"}

    @app.get("/", include_in_schema=False)
    def dashboard():
        return FileResponse(STATIC / "dashboard.html")

    if settings.enable_admin:

        @app.post("/v1/admin/reset", tags=["ops"], status_code=204)
        def reset_data(session: Annotated[Session, Depends(get_session)]):
            """Clear all data and restore default hosts and routes. For test environments."""
            reset(session)

    @app.middleware("http")
    async def no_cache(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    # Added last, so it wraps everything else.
    app.add_middleware(
        Deadline,
        seconds=settings.request_timeout if request_timeout is None else request_timeout,
    )
    return app
