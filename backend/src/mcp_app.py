"""The FastMCP server served at ``/mcp`` (spec 3, 4.2, 4.3).

``mcp_route`` puts the shared Bearer verifier in front of FastMCP: every
request without a valid JWT or PAT gets ``401`` with ``WWW-Authenticate:
Bearer`` and never reaches FastMCP. The verified ``CurrentUser`` travels to
the tools in the request state. ``whoami`` reads no domain data.

The guard also sets ``scope["user"]`` to the MCP SDK's ``AuthenticatedUser``
with the ``auth.users`` id as principal. The SDK's session manager binds each
MCP session to the principal that opened it and answers ``404 Session not
found`` to any other user, on every method. The principal does not depend on
the credential, so the same user may switch between a JWT and a PAT. The
SDK's session loggers print session ids at INFO and above; a filter redacts
them.

The FastMCP lifespan must run inside the FastAPI lifespan (see
``src.main.lifespan``), because the streamable HTTP session manager starts
there.
"""

import logging
import re

from fastapi import Request
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_request
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from pydantic import BaseModel
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from src.core.auth import (
    AuthenticationError,
    CurrentUser,
    authenticate,
    get_auth_store,
    get_settings,
)

MCP_PATH = "/mcp"
CURRENT_USER_STATE = "current_user"

# Tool errors reach the client only as a generic message.
mcp = FastMCP("heron-dwh", mask_error_details=True)

# SDK loggers that put MCP session ids into INFO, WARNING and ERROR records.
SESSION_ID_LOGGERS = ("mcp.server.streamable_http_manager", "mcp.server.streamable_http")
# Issued session ids are uuid4 hex; the rejection records echo the client's value
# (at the end of the line after "session ID: ", or as one word after "for session ").
_SESSION_ID = re.compile(r"(?i)(?<=session ID: ).+|(?<=for session )\S+|\b[0-9a-f]{32}\b")


class SessionIdRedactor(logging.Filter):
    """Replace MCP session ids in a record's message with ``[redacted]``."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            # A malformed record must not raise in the request path; the
            # handler reports it through ``handleError`` as usual.
            return True
        redacted = _SESSION_ID.sub("[redacted]", message)
        if redacted != message:
            record.msg, record.args = redacted, ()
        return True


for _name in SESSION_ID_LOGGERS:
    logging.getLogger(_name).addFilter(SessionIdRedactor())


class WhoAmI(BaseModel):
    id: str
    email: str
    role: str


@mcp.tool
async def whoami() -> WhoAmI:
    """Return the calling user's id, email and current role."""
    user = getattr(get_http_request().state, CURRENT_USER_STATE, None)
    if not isinstance(user, CurrentUser):
        raise RuntimeError("no verified user on the request")
    return WhoAmI(id=str(user.id), email=user.email, role=user.role.value)


class BearerGuard:
    """ASGI wrapper: verify the Bearer credential before FastMCP sees the request."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        try:
            user = await authenticate(
                request.headers.get("authorization"),
                get_auth_store(request),
                get_settings(request),
            )
        except AuthenticationError:
            # authenticate() already logged the fixed reason code.
            response = JSONResponse(
                {"detail": "invalid credentials"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return
        request.state.current_user = user  # stored in scope["state"]
        scope["user"] = session_principal(user)
        await self.app(scope, receive, send)


def session_principal(user: CurrentUser) -> AuthenticatedUser:
    """The SDK user that owns MCP sessions: the ``auth.users`` id, nothing secret.

    The SDK compares (client_id, issuer, subject) of the opener and of every
    later request. ``token`` is required by the SDK model and stays empty: the
    raw credential and its hash never enter the scope.
    """
    user_id = str(user.id)
    return AuthenticatedUser(AccessToken(token="", client_id=user_id, scopes=[], subject=user_id))


mcp_http_app = mcp.http_app(path=MCP_PATH)

# A Route, not a Mount: it serves exactly ``/mcp`` with no trailing-slash
# redirect. The inner app routes the unchanged path to its own ``/mcp``.
mcp_route = Route(MCP_PATH, endpoint=BearerGuard(mcp_http_app))
