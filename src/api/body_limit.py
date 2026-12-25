"""Rejects oversized request bodies before they are held in memory."""

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.models.schemas import MAX_DIFF_LENGTH

# JSON may spell one character as 12 bytes (an escaped surrogate pair), so the
# longest diff the schemas accept can take this much. The rest is room for the
# other fields.
MAX_BODY_BYTES = 12 * MAX_DIFF_LENGTH + 1_000_000


class BodyLimitMiddleware:
    """Answers 413 when a body is, or turns out to be, over the limit."""

    def __init__(self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        detail = f"Request body is over the limit of {self.max_bytes:,} bytes."
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > self.max_bytes:
            await JSONResponse({"detail": detail}, status_code=413)(scope, receive, send)
            return

        received = 0

        async def limited_receive() -> Message:
            # Chunked bodies declare no length, so what arrives is counted too
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > self.max_bytes:
                raise HTTPException(status_code=413, detail=detail)
            return message

        await self.app(scope, limited_receive, send)
