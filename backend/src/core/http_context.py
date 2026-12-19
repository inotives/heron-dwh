"""Request context for every HTTP request: correlation ID, cache header, last-resort errors.

``RequestContextMiddleware`` is a pure ASGI middleware around the whole app,
``/mcp`` included (IP-0006, BL-0015, BL-0016):

- Each request gets a correlation ID. A well-formed ``X-Request-ID`` from the
  caller (the Next.js proxy) is kept, so both sides log the same ID;
  anything else is replaced with a new one. The ID is in
  ``scope["state"]["correlation_id"]`` and in the ``X-Request-ID`` response
  header.
- A request that carries an ``Authorization`` header gets
  ``Cache-Control: no-store`` unless the route set its own. ``/mcp`` always
  gets ``no-store``: the MCP SDK's ``no-cache, no-transform`` still allows
  storing.
- An exception no handler caught becomes ``500 {"detail": "internal error",
  "correlation_id": ...}``. The traceback is logged once, redacted, with the
  same ID, and is not re-raised, so the server never logs it unredacted. If
  the response had already started, the error is only logged.
"""

import logging
import re
import traceback
import uuid
from typing import Final

from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.core.redaction import Redactor, settings_secret_values

logger = logging.getLogger("heron.errors")

CORRELATION_HEADER: Final = "x-request-id"
CORRELATION_STATE: Final = "correlation_id"
_VALID_ID: Final = re.compile(r"[A-Za-z0-9-]{8,64}")


def correlation_id_from(header: str | None) -> str:
    """The caller's ID if it is well formed, else a new random one."""
    if header and _VALID_ID.fullmatch(header):
        return header
    return uuid.uuid4().hex


def redacted_traceback(exc: BaseException, redactor: Redactor) -> str:
    lines = traceback.format_exception(exc)
    return "".join(redactor.redact(line) for line in lines).rstrip()


def correlation_id(scope: Scope) -> str | None:
    state = scope.get("state")
    return state.get(CORRELATION_STATE) if isinstance(state, dict) else None


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._redactor: Redactor | None = None

    def redactor(self, scope: Scope) -> Redactor:
        if self._redactor is None:
            settings = getattr(getattr(scope.get("app"), "state", None), "settings", None)
            if settings is None:
                # Before startup finished: still mask the patterns.
                return Redactor(())
            self._redactor = Redactor(settings_secret_values(settings))
        return self._redactor

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        cid = correlation_id_from(headers.get(CORRELATION_HEADER))
        scope.setdefault("state", {})[CORRELATION_STATE] = cid
        authenticated = "authorization" in headers
        force_no_store = authenticated and scope.get("path") == "/mcp"
        started = False

        async def send_with_headers(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                out = MutableHeaders(scope=message)
                out[CORRELATION_HEADER] = cid
                if force_no_store or (authenticated and "cache-control" not in out):
                    out["Cache-Control"] = "no-store"
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception as exc:
            logger.error(
                "unhandled error [%s] %s %s\n%s",
                cid,
                scope.get("method", ""),
                repr(scope.get("path", "")),  # decoded: repr keeps a newline on one line
                redacted_traceback(exc, self.redactor(scope)),
            )
            if started:
                return
            response = JSONResponse(
                {"detail": "internal error", "correlation_id": cid}, status_code=500
            )
            await response(scope, receive, send_with_headers)
