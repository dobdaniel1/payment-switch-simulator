import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from .api import network, settlement, terminals, transactions
from .api.deps import get_session
from .config import settings
from .db import Base, Database
from .deadline import Deadline
from .errors import Conflict, InvalidInput, NotFound
from .guard import RequestGuard
from .security import require_operator
from .seed import reset, seed

STATIC = Path(__file__).parent / "static"
READY_TIMEOUT = 1.0

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
}
CSP = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
# Swagger UI and ReDoc load from a CDN and start with an inline script.
DOCS_CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
    "font-src https://fonts.gstatic.com; img-src 'self' data: https://fastapi.tiangolo.com "
    "https://cdn.redoc.ly; worker-src blob:; frame-ancestors 'none'; base-uri 'none'"
)
DOCS_PATHS = ("/docs", "/redoc")


def _without_input(errors) -> list[dict]:
    """Validation errors without the submitted value, which can be a card number."""
    return [{k: v for k, v in e.items() if k not in ("input", "url")} for e in errors]


def create_app(
    database_url: str | None = None,
    request_timeout: float | None = None,
    operator_key: str | None = None,
) -> FastAPI:
    app = FastAPI(
        title="Payment Switch Simulator",
        version="0.3.0",
        description="Routes card transactions to simulated issuer hosts, with failover, "
        "reversals, settlement and reconciliation. Send a terminal key or the operator key "
        "as a bearer token.",
    )
    db = Database(database_url or settings.database_url)
    Base.metadata.create_all(db.engine)
    with db.sessions() as session:
        seed(session)
    app.state.db = db
    app.state.operator_key = settings.operator_key if operator_key is None else operator_key
    # Readiness checks get their own threads, so busy request threads cannot delay them.
    ready_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ready")

    for exc_type, code in ((NotFound, 404), (Conflict, 409)):
        app.add_exception_handler(
            exc_type,
            lambda _req, exc, code=code: JSONResponse({"detail": str(exc)}, status_code=code),
        )

    @app.exception_handler(InvalidInput)
    async def invalid_input(_req, exc):
        # Same shape as a validation error, as the OpenAPI document promises for 422.
        detail = [{"type": "invalid_input", "loc": ["body"], "msg": str(exc)}]
        return JSONResponse({"detail": detail}, status_code=422)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_req, exc):
        return JSONResponse({"detail": jsonable_encoder(_without_input(exc.errors()))}, 422)

    operator_only = [Depends(require_operator)]
    app.include_router(transactions.router)
    app.include_router(terminals.router)
    app.include_router(network.router, dependencies=operator_only)
    app.include_router(settlement.router, dependencies=operator_only)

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

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    if settings.enable_admin:

        @app.post("/v1/admin/reset", tags=["ops"], status_code=204, dependencies=operator_only)
        def reset_data(session: Annotated[Session, Depends(get_session)]):
            """Clear transactions and batches and restore default hosts and routes. Terminals
            and their keys are kept. For test environments."""
            reset(session)

    # Inside the headers middleware, so its refusals carry the same headers.
    app.add_middleware(RequestGuard, max_body_bytes=settings.max_body_bytes)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        docs = request.url.path.startswith(DOCS_PATHS)
        response.headers["Content-Security-Policy"] = DOCS_CSP if docs else CSP
        return response

    # Added last, so it wraps everything else.
    app.add_middleware(
        Deadline,
        seconds=settings.request_timeout if request_timeout is None else request_timeout,
    )
    return app
