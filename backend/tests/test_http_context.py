"""Request context middleware: correlation ID, no-store, redacted 500 (IP-0006, BL-0015/16)."""

import logging
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr
from starlette.applications import Starlette
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

from src.core.http_context import CORRELATION_HEADER, RequestContextMiddleware

FAKE_SECRET = "test-secret-not-real-signing-key"
SECRET_FIELDS = (
    "app_writer_password",
    "mcp_reader_password",
    "ingest_writer_password",
    "dbt_transformer_password",
    "jwt_secret_key",
    "coingecko_api_key",
    "seed_superadmin_password",
    "seed_data_engineer_password",
    "seed_data_analyst_password",
)


async def ok(request):
    return PlainTextResponse("ok")


async def cached(request):
    return PlainTextResponse("ok", headers={"Cache-Control": "max-age=60"})


async def boom(request):
    raise RuntimeError(f"connect failed: password={FAKE_SECRET} Bearer {FAKE_SECRET}")


async def correlation(request):
    return JSONResponse({"id": request.scope["state"]["correlation_id"]})


def _app() -> Starlette:
    app = Starlette(
        routes=[
            Route("/ok", ok),
            Route("/cached", cached),
            Route("/boom", boom),
            Route("/cid", correlation),
        ]
    )
    app.add_middleware(RequestContextMiddleware)
    app.state.settings = SimpleNamespace(
        **{
            name: SecretStr(FAKE_SECRET if name == "jwt_secret_key" else "")
            for name in SECRET_FIELDS
        }
    )
    return app


@pytest.fixture
async def client():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app(), raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        yield client


async def test_every_response_has_a_correlation_id(client) -> None:
    first = await client.get("/ok")
    second = await client.get("/ok")
    assert len(first.headers[CORRELATION_HEADER]) == 32
    assert first.headers[CORRELATION_HEADER] != second.headers[CORRELATION_HEADER]


async def test_a_well_formed_caller_id_is_kept(client) -> None:
    response = await client.get("/cid", headers={CORRELATION_HEADER: "abc-123-def-456"})
    assert response.headers[CORRELATION_HEADER] == "abc-123-def-456"
    assert response.json() == {"id": "abc-123-def-456"}


@pytest.mark.parametrize("bad", ["short", "has space here", "x" * 65, "semi;colon-1234"])
async def test_a_malformed_caller_id_is_replaced(client, bad: str) -> None:
    response = await client.get("/ok", headers={CORRELATION_HEADER: bad})
    assert response.headers[CORRELATION_HEADER] != bad
    assert len(response.headers[CORRELATION_HEADER]) == 32


async def test_authenticated_responses_are_no_store(client) -> None:
    response = await client.get("/ok", headers={"Authorization": "Bearer x"})
    assert response.headers["cache-control"] == "no-store"
    assert "cache-control" not in (await client.get("/ok")).headers


async def test_a_route_cache_header_is_kept(client) -> None:
    response = await client.get("/cached", headers={"Authorization": "Bearer x"})
    assert response.headers["cache-control"] == "max-age=60"


async def test_unhandled_error_is_generic_and_logged_redacted(client, caplog) -> None:
    caplog.set_level(logging.ERROR, logger="heron.errors")
    response = await client.get("/boom", headers={"Authorization": "Bearer x"})
    cid = response.headers[CORRELATION_HEADER]
    assert response.status_code == 500
    assert response.json() == {"detail": "internal error", "correlation_id": cid}
    assert response.headers["cache-control"] == "no-store"
    assert FAKE_SECRET not in response.text
    [record] = [r for r in caplog.records if r.name == "heron.errors"]
    message = record.getMessage()
    assert cid in message and "RuntimeError" in message and "/boom" in message
    assert FAKE_SECRET not in message
    assert record.exc_info is None  # no unredacted traceback attached


async def test_path_in_error_log_stays_on_one_line(client, caplog) -> None:
    caplog.set_level(logging.ERROR, logger="heron.errors")
    await client.get("/boom")
    [record] = [r for r in caplog.records if r.name == "heron.errors"]
    assert "'/boom'" in record.getMessage().splitlines()[0]


async def test_real_app_turns_unhandled_errors_into_generic_500(caplog) -> None:
    """Guards the middleware's placement in ``src.main``."""
    from src.main import app

    async def explode() -> None:
        raise RuntimeError(f"password={FAKE_SECRET}")

    app.add_api_route("/__it_boom", explode)
    caplog.set_level(logging.ERROR, logger="heron.errors")
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as real:
            response = await real.get("/__it_boom", headers={CORRELATION_HEADER: "abcdef12-3456"})
    finally:
        app.router.routes[:] = [
            r for r in app.router.routes if getattr(r, "path", "") != "/__it_boom"
        ]
    assert response.status_code == 500
    assert response.json() == {"detail": "internal error", "correlation_id": "abcdef12-3456"}
    assert "abcdef12-3456" in caplog.text
    assert FAKE_SECRET not in caplog.text
