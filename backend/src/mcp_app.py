"""The FastMCP server served at ``/mcp`` (spec 3, 4.2, 4.3).

``mcp_route`` puts the shared Bearer verifier in front of FastMCP: every
request without a valid JWT or PAT gets ``401`` with ``WWW-Authenticate:
Bearer`` and never reaches FastMCP. The verified ``CurrentUser`` travels to
the tools in the request state. ``whoami`` reads no domain data.

The market tools (IP-0005) read ``mart.*`` through ``MarketService`` on the
``mcp_reader`` engine only (D8), so no tool can write. Their output schemas
are the REST response models (D-k). A rule broken by the input, or an unknown
symbol, is a ``ToolError`` with a fixed message; any other error reaches the
client only as FastMCP's generic masked message.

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
from collections.abc import Awaitable
from datetime import date

from fastapi import Request
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError, ValidationError
from fastmcp.server.dependencies import get_http_request
from fastmcp.server.middleware import Middleware, MiddlewareContext
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError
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
from src.core.http_context import CORRELATION_STATE, redacted_traceback
from src.core.redaction import Redactor, settings_secret_values
from src.domains.market_service import InvalidInputError, MarketService, UnknownSymbolError
from src.domains.models import (
    AssetClass,
    AssetList,
    Comparison,
    MarketSummaryList,
    PriceHistory,
)

logger = logging.getLogger(__name__)

MCP_PATH = "/mcp"
CURRENT_USER_STATE = "current_user"
READER_ENGINE_STATE = "mcp_reader_engine"
REDACTOR_STATE = "heron_redactor"

# Tool errors reach the client only as a generic message.
mcp = FastMCP("heron-dwh", mask_error_details=True)


_UNKNOWN_ARGUMENT = frozenset({"unexpected_keyword_argument", "extra_forbidden"})


class ArgumentErrors(Middleware):
    """Answer a bad tool argument with fixed text that names only the fields.

    FastMCP's own message for an argument that fails validation quotes the
    value (pydantic's ``input_value``); REST 422s never echo input (D52).
    """

    async def on_call_tool(self, context: MiddlewareContext, call_next):
        try:
            return await call_next(context)
        except ValidationError as exc:
            cause = exc.__cause__
            fields: list[str] = []
            if isinstance(cause, PydanticValidationError):
                for error in cause.errors():
                    # A key the tool does not declare is the caller's input too.
                    if error["type"] in _UNKNOWN_ARGUMENT or not error["loc"]:
                        name = "unknown argument"
                    else:
                        name = str(error["loc"][0])
                    if name not in fields:
                        fields.append(name)
            detail = f": {', '.join(sorted(fields))}" if fields else ""
            raise ToolError(f"invalid arguments{detail}") from None


mcp.add_middleware(ArgumentErrors())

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


def market_service() -> MarketService:
    """The market service on the ``mcp_reader`` engine of the serving app.

    Inside ``/mcp`` the request's ``app`` is FastMCP's own Starlette app, not
    the FastAPI app that holds the engines, so ``BearerGuard`` hands the
    ``mcp_reader`` engine over in the request state, as it does the user.
    Tool bodies reach the warehouse only through this accessor; unit tests
    replace it with a service on fake repositories.
    """
    engine = getattr(get_http_request().state, READER_ENGINE_STATE, None)
    if engine is None:
        raise RuntimeError("no mcp_reader engine on the request")
    return MarketService.for_engine(engine)


def internal_error(exc: Exception) -> ToolError:
    """Log an unexpected tool error once, redacted, and return the client's fixed error.

    FastMCP would log the traceback unredacted (BL-0015). The client gets
    ``internal error (correlation id ...)``, the ID of the HTTP request.
    """
    try:
        state = get_http_request().state
    except RuntimeError:  # no HTTP request: the in-memory test client
        state = None
    cid = getattr(state, CORRELATION_STATE, None) or "unknown"
    redactor = getattr(state, REDACTOR_STATE, None) or Redactor(())
    logger.error("unhandled tool error [%s]\n%s", cid, redacted_traceback(exc, redactor))
    return ToolError(f"internal error (correlation id {cid})")


async def _tool_call[T](result: Awaitable[T]) -> T:
    try:
        return await result
    except (InvalidInputError, UnknownSymbolError) as exc:
        # Fixed text; an unknown symbol is echoed only after normalization.
        raise ToolError(str(exc)) from None
    except ToolError:
        raise
    except Exception as exc:
        raise internal_error(exc) from None


_DATA_NOTE = (
    " Prices are daily, for completed UTC days only (today appears after the next"
    " warehouse build), in the asset's base currency. Each day's price comes from the"
    " highest-priority source that has it. Returns are fractions (0.05 = +5%) on the"
    " split- and dividend-adjusted close; right after a split or dividend, older days"
    " may keep the previous basis until history is reloaded."
)


@mcp.tool
async def list_tracked_assets(
    asset_class: AssetClass | None = None, include_inactive: bool = False
) -> AssetList:
    """List the tracked assets in the warehouse: symbol, name, asset class
    (crypto, equity, etf, commodity), base currency, whether it is active, and
    its Yahoo Finance ticker and CoinGecko coin id. Only active assets unless
    include_inactive is true. Use the symbols with the other tools."""
    return await _tool_call(market_service().list_assets(asset_class, include_inactive))


@mcp.tool(
    description=(
        "Daily price history of one active asset: open, high, low, raw close, adjusted"
        " close and volume per day, with the source of each day. start_date and end_date"
        " (YYYY-MM-DD, both included) are optional; the default is the last 90 days up to"
        " the latest price, and a request covers at most 1,830 days. An unknown or"
        " inactive symbol is an error; an active asset without prices returns an empty"
        " list." + _DATA_NOTE
    )
)
async def get_price_history(
    symbol: str, start_date: date | None = None, end_date: date | None = None
) -> PriceHistory:
    return await _tool_call(market_service().price_history(symbol, start_date, end_date))


@mcp.tool(
    description=(
        "Market summary per active asset: last price date, raw and adjusted last close,"
        " its source, days since the last price (a freshness signal), returns over 1, 7,"
        " 30 and 90 days and year to date, 30-day annualized volatility (365 days for"
        " crypto, 252 otherwise; null with under 10 returns), 52-week high and low of the"
        " adjusted close, and 30-day average volume. Pass up to 50 symbols, an"
        " asset_class, or nothing for every active asset. Values are null when the"
        " history is too short." + _DATA_NOTE
    )
)
async def get_market_summary(
    symbols: list[str] | None = None, asset_class: AssetClass | None = None
) -> MarketSummaryList:
    return await _tool_call(market_service().market_summary(symbols, asset_class))


@mcp.tool(
    description=(
        "Compare 2 to 10 active assets over a date window (same date rules as"
        " get_price_history; the default window ends at the latest price of any of them)."
        " Per symbol: first and last adjusted close, total return, annualized volatility"
        " and max drawdown (<= 0) from its own days. Pairwise Pearson correlations of log"
        " returns use only dates every symbol shares, so crypto and equities compare on"
        " trading days; null with under 10 shared returns. The rebased series sets each"
        " symbol to 100 on the first shared date." + _DATA_NOTE
    )
)
async def compare_assets(
    symbols: list[str], start_date: date | None = None, end_date: date | None = None
) -> Comparison:
    return await _tool_call(market_service().compare(symbols, start_date, end_date))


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
        # The FastAPI app (scope["app"] here) holds the engines; FastMCP's
        # inner app replaces scope["app"] before the tools run.
        setattr(request.state, READER_ENGINE_STATE, request.app.state.databases.mcp_reader)
        setattr(request.state, REDACTOR_STATE, _redactor(request.app))
        scope["user"] = session_principal(user)
        await self.app(scope, receive, send)


def _redactor(app) -> Redactor:
    """The app's redactor, built on first use and kept on ``app.state``."""
    redactor = getattr(app.state, "mcp_redactor", None)
    if redactor is None:
        redactor = Redactor(settings_secret_values(app.state.settings))
        app.state.mcp_redactor = redactor
    return redactor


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
