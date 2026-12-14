"""The FastMCP server served at ``/mcp`` (spec 3, 4.2, 4.3).

``mcp_route`` puts the shared Bearer verifier in front of FastMCP: every
request without a valid JWT or PAT gets ``401`` with ``WWW-Authenticate:
Bearer`` and never reaches FastMCP. The verified ``CurrentUser`` travels to
the tools in the request state. ``whoami`` reads no domain data.

The FastMCP lifespan must run inside the FastAPI lifespan (see
``src.main.lifespan``), because the streamable HTTP session manager starts
there.
"""

from fastapi import Request
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_request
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
        await self.app(scope, receive, send)


mcp_http_app = mcp.http_app(path=MCP_PATH)

# A Route, not a Mount: it serves exactly ``/mcp`` with no trailing-slash
# redirect. The inner app routes the unchanged path to its own ``/mcp``.
mcp_route = Route(MCP_PATH, endpoint=BearerGuard(mcp_http_app))
