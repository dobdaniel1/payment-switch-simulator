"""Answer within a deadline even when a dependency stalls."""

import asyncio
import json
import logging

log = logging.getLogger(__name__)

BODY = json.dumps(
    {
        "detail": "The switch did not finish in time. Retry with the same terminal and STAN, "
        "or reverse by terminal and STAN."
    }
).encode()


class Deadline:
    """ASGI middleware: if the app has not started its response by the deadline, send 503.

    A sync endpoint blocked on the database cannot be interrupted, so it keeps running in the
    background and whatever it sends later is discarded. The result it commits, if any, is
    what a retry with the same terminal and STAN will find.
    """

    def __init__(self, app, seconds: float):
        self.app = app
        self.seconds = seconds

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = False
        abandoned = False

        async def guarded_send(message):
            nonlocal started
            if abandoned:
                return
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        task = asyncio.ensure_future(self.app(scope, receive, guarded_send))
        done, _ = await asyncio.wait({task}, timeout=self.seconds)
        if task in done or started:
            await task
            return

        abandoned = True
        task.add_done_callback(_log_late_failure)
        log.warning(
            "%s %s passed the %.1f s deadline", scope["method"], scope["path"], self.seconds
        )
        await send(
            {
                "type": "http.response.start",
                "status": 503,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(BODY)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": BODY})


def _log_late_failure(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception() is not None:
        log.warning("request abandoned at the deadline later failed: %r", task.exception())
