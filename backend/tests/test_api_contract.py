"""Static API contract: OpenAPI response models and sanitized validation errors."""

import json
from types import SimpleNamespace

import httpx
import pytest

from src.core.login_limiter import LoginLimiter
from src.main import app

FORBIDDEN_FIELDS = {"password_hash", "token_hash", "password", "jwt_secret_key", "dsn", "url"}


def _schema_properties(schema: dict, components: dict, seen: set[str]) -> set[str]:
    """Every property name reachable from a schema, following $ref."""
    names: set[str] = set()
    if "$ref" in schema:
        ref = schema["$ref"].rsplit("/", 1)[-1]
        if ref in seen:
            return names
        seen.add(ref)
        return _schema_properties(components[ref], components, seen)
    for key, value in schema.get("properties", {}).items():
        names.add(key)
        names |= _schema_properties(value, components, seen)
    for key in ("items", "additionalProperties"):
        if isinstance(schema.get(key), dict):
            names |= _schema_properties(schema[key], components, seen)
    for key in ("anyOf", "allOf", "oneOf"):
        for part in schema.get(key, []):
            names |= _schema_properties(part, components, seen)
    return names


def _response_fields() -> dict[tuple[str, str, str], set[str]]:
    spec = app.openapi()
    components = spec["components"]["schemas"]
    fields = {}
    for path, operations in spec["paths"].items():
        for method, operation in operations.items():
            for code, response in operation.get("responses", {}).items():
                for media in response.get("content", {}).values():
                    schema = media.get("schema", {})
                    fields[(path, method, code)] = _schema_properties(schema, components, set())
    return fields


def test_openapi_has_no_hash_or_secret_fields() -> None:
    text = json.dumps(app.openapi())
    assert "password_hash" not in text
    assert "token_hash" not in text
    for key, names in _response_fields().items():
        assert not names & FORBIDDEN_FIELDS, key


def test_only_token_creation_returns_a_token() -> None:
    holders = {
        key for key, names in _response_fields().items() if {"token", "access_token"} & names
    }
    assert holders == {
        ("/api/v1/auth/login", "post", "200"),
        ("/api/v1/auth/password", "post", "200"),
        ("/api/v1/auth/tokens", "post", "201"),
    }


def test_expected_routes_exist() -> None:
    paths = {
        (path, method)
        for path, operations in app.openapi()["paths"].items()
        for method in operations
    }
    assert paths >= {
        ("/api/v1/auth/login", "post"),
        ("/api/v1/auth/me", "get"),
        ("/api/v1/auth/me", "patch"),
        ("/api/v1/auth/password", "post"),
        ("/api/v1/auth/tokens", "get"),
        ("/api/v1/auth/tokens", "post"),
        ("/api/v1/auth/tokens/{token_id}", "delete"),
        ("/api/v1/admin/users", "get"),
        ("/api/v1/admin/users", "post"),
        ("/api/v1/admin/users/{user_id}", "patch"),
        ("/api/v1/admin/users/{user_id}/tokens", "get"),
        ("/api/v1/admin/users/{user_id}/tokens/{token_id}", "delete"),
        ("/api/v1/market/assets", "get"),
        ("/api/v1/market/assets/{symbol}", "get"),
        ("/api/v1/market/prices/{symbol}", "get"),
        ("/api/v1/market/summary", "get"),
    }


def test_credential_management_documents_login_session_403() -> None:
    paths = app.openapi()["paths"]
    for path, method in (
        ("/api/v1/auth/me", "patch"),
        ("/api/v1/auth/password", "post"),
        ("/api/v1/auth/tokens", "post"),
        ("/api/v1/auth/tokens/{token_id}", "delete"),
    ):
        assert "403" in paths[path][method]["responses"], (path, method)
    assert "403" not in paths["/api/v1/auth/tokens"]["get"]["responses"]
    assert "403" not in paths["/api/v1/auth/me"]["get"]["responses"]


def test_admin_writes_document_login_session_403() -> None:
    paths = app.openapi()["paths"]
    for path, method in (
        ("/api/v1/admin/users", "post"),
        ("/api/v1/admin/users/{user_id}", "patch"),
        ("/api/v1/admin/users/{user_id}/tokens/{token_id}", "delete"),
    ):
        description = paths[path][method]["responses"]["403"]["description"]
        assert "login session" in description, (path, method)
    # Admin reads accept PATs; no login-session 403 is documented for them.
    for path in ("/api/v1/admin/users", "/api/v1/admin/users/{user_id}/tokens"):
        assert "403" not in paths[path]["get"]["responses"], path


def test_token_expiry_may_be_null() -> None:
    """D22 as amended: ``expires_in_days`` takes null; listed ``expires_at`` may be null."""
    schemas = app.openapi()["components"]["schemas"]
    days = schemas["TokenCreateRequest"]["properties"]["expires_in_days"]
    assert {"type": "null"} in days["anyOf"]
    assert days["default"] == 90
    expires = schemas["TokenResponse"]["properties"]["expires_at"]
    assert {"type": "null"} in expires["anyOf"]
    assert "expires_at" in schemas["TokenResponse"]["required"]


def test_profile_update_takes_display_name_only() -> None:
    schema = app.openapi()["components"]["schemas"]["ProfileUpdateRequest"]
    assert set(schema["properties"]) == {"display_name"}


@pytest.fixture
async def client():
    app.state.databases = SimpleNamespace(app_writer=None)
    app.state.login_limiter = LoginLimiter()
    app.state.settings = None
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client
    del app.state.databases
    del app.state.login_limiter
    del app.state.settings


SECRET_INPUT = "test-secret-not-real-" + "x" * 120


async def test_validation_error_never_echoes_input(client) -> None:
    response = await client.post(
        "/api/v1/auth/login", json={"email": "a@example.test", "password": SECRET_INPUT}
    )
    assert response.status_code == 422
    assert "test-secret-not-real" not in response.text
    error = response.json()["detail"][0]
    assert set(error) == {"loc", "msg", "type"}
    assert error["loc"] == ["body", "password"]


async def test_malformed_json_error_never_echoes_input(client) -> None:
    response = await client.post(
        "/api/v1/auth/login",
        content='{"email": "a@example.test", "password": "' + SECRET_INPUT,
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 422
    assert "test-secret-not-real" not in response.text
