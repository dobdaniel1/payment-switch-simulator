"""Refuse requests the database or the parser should never see."""

import json


def _reply(status: int, detail: str):
    body = json.dumps({"detail": detail}).encode()
    return [
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        },
        {"type": "http.response.body", "body": body},
    ]


class RequestGuard:
    """ASGI middleware: 400 for NUL characters in the path or query (PostgreSQL rejects them in
    text, which surfaced as 500s), and 413 for bodies over the limit, chunked or not."""

    def __init__(self, app, max_body_bytes: int):
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        query = scope.get("query_string", b"").lower()
        if "\x00" in scope["path"] or b"%00" in query or b"\x00" in query:
            for message in _reply(400, "Request contains a NUL character"):
                await send(message)
            return

        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > self.max_body_bytes:
            for message in _reply(413, f"Body larger than {self.max_body_bytes} bytes"):
                await send(message)
            return

        # Read the body up front so a chunked request cannot get past the limit either.
        chunks, size = [], 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            chunks.append(message.get("body", b""))
            size += len(chunks[-1])
            if size > self.max_body_bytes:
                for reply in _reply(413, f"Body larger than {self.max_body_bytes} bytes"):
                    await send(reply)
                return
            if not message.get("more_body", False):
                break

        body = b"".join(chunks)
        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)
