"""Frontend auth shell (D20) over HTTP against the frontend container.

The module starts the real `backend` and `frontend` services in the
disposable test project and talks to Next.js on its published 127.0.0.1
port. It creates one user per role as `app_writer` with fake passwords and
removes them at the end. Python HTTP clients do not send `Secure` cookies
over plain HTTP, so every request sets the `Cookie` header explicitly.

A failing test must never print a JWT, cookie value or Set-Cookie header.
pytest prints the operands of a failing assertion and the arguments of every
function in the traceback. So session JWTs travel as `Token` (redacted
repr), and an assertion that touches a response body or headers obtained with
a session checks a boolean or count computed beforehand.
"""

import http.client
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass
from uuid import uuid4

import httpx
import pytest

from src.core.security import hash_password
from tests.integration.conftest import ComposeStack

pytestmark = pytest.mark.integration

COOKIE = "heron_session"
EMAIL_PATTERN = "it-frontend-%@example.com"
ROLES = ("data_analyst", "data_engineer", "super_admin")
JWT_TTL_SECONDS = 3600  # backend default JWT_TTL_MINUTES=60
JWT_SHAPE = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
ENGINEERS = {"data_engineer", "super_admin"}
# Page -> roles that reach it (IP-0006 D-ac, D-ad); everyone else is redirected
# to their landing page.
PAGE_ACCESS = {
    "/overview": ENGINEERS,
    "/lineage": ENGINEERS,
    "/markets": set(ROLES),
    "/jobs": ENGINEERS,
    "/custom-sources": ENGINEERS,
    "/parameters": ENGINEERS,
    "/users": {"super_admin"},
    "/audit": {"super_admin"},
    "/account": set(ROLES),
}
PAGES = tuple(PAGE_ACCESS)
NAV_LINKS = set(PAGE_ACCESS)
LANDING = {"data_analyst": "/markets", "data_engineer": "/overview", "super_admin": "/overview"}


class Token(str):
    """A session JWT whose repr never shows the value."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "Token(<redacted>)"


@dataclass
class Account:
    email: str
    password: str
    role: str

    def __repr__(self) -> str:  # never show the password in pytest output
        return f"Account(role={self.role!r})"


@dataclass
class Frontend:
    stack: ComposeStack
    base_url: str
    host: str
    accounts: dict[str, Account]

    def __repr__(self) -> str:
        return f"Frontend(base_url={self.base_url!r})"

    @property
    def origin(self) -> str:
        return f"http://{self.host}"

    def client(self) -> httpx.Client:
        return httpx.Client(base_url=self.base_url, follow_redirects=False, timeout=30)

    def login(self, account: Account) -> httpx.Response:
        with self.client() as client:
            return client.post(
                "/api/session/login",
                data={"email": account.email, "password": account.password},
                headers={"Origin": self.origin},
            )

    def session(self, role: str) -> Token:
        return self.session_for(self.accounts[role])

    def session_for(self, account: Account) -> Token:
        response = self.login(account)
        assert response.status_code == 303
        return session_cookie(response)[0]

    def request(
        self,
        method: str,
        path: str,
        token: Token | None = None,
        *,
        bearer: Token | None = None,
        headers: dict[str, str] | None = None,
        **kwargs,
    ) -> httpx.Response:
        """Send with the session cookie and an optional browser Authorization header.

        Both are added to a new dict, so no traceback argument holds a JWT.
        """
        request_headers = dict(headers or {})
        if token is not None:
            request_headers["Cookie"] = f"{COOKIE}={token}"
        if bearer is not None:
            request_headers["Authorization"] = f"Bearer {bearer}"
        with self.client() as client:
            return client.request(method, path, headers=request_headers, **kwargs)

    def get(self, path: str, token: Token | None = None, **kwargs) -> httpx.Response:
        return self.request("GET", path, token, **kwargs)

    def post(self, path: str, token: Token | None = None, **kwargs) -> httpx.Response:
        return self.request("POST", path, token, **kwargs)


def set_cookie_count(response: httpx.Response) -> int:
    return len(response.headers.get_list("set-cookie"))


def session_cookie(response: httpx.Response) -> tuple[Token, dict[str, str]]:
    """The session cookie value and its attributes (lowercase names) from Set-Cookie."""
    headers = [h for h in response.headers.get_list("set-cookie") if h.startswith(f"{COOKIE}=")]
    count = len(headers)
    assert count == 1
    first, *rest = (part.strip() for part in headers[0].split(";"))
    value = Token(first.split("=", 1)[1])
    attributes = {}
    for part in rest:
        name, _, attr_value = part.partition("=")
        attributes[name.lower()] = attr_value
    return value, attributes


def leaks_token(text: str, *tokens: Token) -> bool:
    """True if the text holds one of the tokens or any JWT-shaped string.

    It returns instead of asserting: a failing assertion here would print
    `text` and `tokens` as traceback arguments.
    """
    return any(token in text for token in tokens) or JWT_SHAPE.search(text) is not None


def has_all(text: str, *needles: str) -> bool:
    return all(needle in text for needle in needles)


def _delete_users(stack: ComposeStack) -> None:
    with stack.connect("app_writer", autocommit=True) as conn:
        ids = [
            row[0]
            for row in conn.execute(
                "SELECT id FROM auth.users WHERE email LIKE %s", (EMAIL_PATTERN,)
            ).fetchall()
        ]
        conn.execute("DELETE FROM auth.personal_access_tokens WHERE user_id = ANY(%s)", (ids,))
        conn.execute("DELETE FROM auth.auth_accounts WHERE user_id = ANY(%s)", (ids,))
        conn.execute("DELETE FROM auth.users WHERE id = ANY(%s)", (ids,))


def _create_user(stack: ComposeStack, role: str) -> Account:
    account = Account(
        email=f"it-frontend-{role.replace('_', '-')}-{uuid4().hex[:8]}@example.com",
        password=f"test-secret-not-real-{uuid4().hex}",
        role=role,
    )
    with stack.connect("app_writer", autocommit=True) as conn:
        user_id = conn.execute(
            "INSERT INTO auth.users (email, role) VALUES (%s, CAST(%s AS auth.user_role)) "
            "RETURNING id",
            (account.email, role),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO auth.auth_accounts (user_id, provider, provider_subject, password_hash) "
            "VALUES (%s, 'local', %s, %s)",
            (user_id, account.email, hash_password(account.password)),
        )
    return account


def _published(stack: ComposeStack, service: str, port: int) -> str:
    published = stack.compose("port", service, str(port)).stdout.strip()
    host, _, number = published.rpartition(":")
    if host != "127.0.0.1" or not number.isdigit():
        raise RuntimeError(f"{service} is not published on 127.0.0.1 (got {published!r})")
    return published


def _wait_ready(base_url: str, timeout: float = 90) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            response = httpx.get(f"{base_url}/login", timeout=5)
            if response.status_code == 200 and "backend: ok" in response.text:
                return
        except httpx.HTTPError:
            pass
        if time.monotonic() > deadline:
            raise RuntimeError("frontend did not become ready with a healthy backend")
        time.sleep(1)


@pytest.fixture(scope="module")
def frontend(stack: ComposeStack) -> Iterator[Frontend]:
    _delete_users(stack)
    try:
        stack.compose("build", "frontend", timeout=900)
        stack.compose(
            "up", "--detach", "--wait", "--wait-timeout", "120", "backend", "frontend", timeout=300
        )
        host = _published(stack, "frontend", 3000)
        base_url = f"http://{host}"
        _wait_ready(base_url)
        accounts = {role: _create_user(stack, role) for role in ROLES}
        yield Frontend(stack=stack, base_url=base_url, host=host, accounts=accounts)
    finally:
        _delete_users(stack)
        # Later modules (test_user_seed) expect to start the backend themselves.
        stack.compose("rm", "--stop", "--force", "frontend", "backend", check=False, timeout=120)


# --- Login page and login handler -------------------------------------------------------


def test_login_page_is_public_and_keeps_the_status_line(frontend: Frontend) -> None:
    response = frontend.get("/login")
    assert response.status_code == 200
    assert 'action="/api/session/login"' in response.text
    assert 'data-testid="backend-status"' in response.text
    assert "backend: ok" in response.text
    leaked = leaks_token(response.text)
    assert not leaked


def test_login_sets_httponly_secure_lax_cookie_and_no_token_in_body(frontend: Frontend) -> None:
    response = frontend.login(frontend.accounts["data_analyst"])
    assert response.status_code == 303
    assert response.headers["location"] == "/"  # proxy.ts sends "/" to the landing page
    assert response.headers["cache-control"] == "no-store"
    token, attributes = session_cookie(response)
    is_jwt = JWT_SHAPE.fullmatch(token) is not None
    assert is_jwt
    assert "httponly" in attributes
    assert "secure" in attributes
    assert attributes["samesite"].lower() == "lax"
    assert attributes["path"] == "/"
    assert attributes["max-age"] == str(JWT_TTL_SECONDS)
    assert "domain" not in attributes
    body_length = len(response.content)
    assert body_length == 0
    leaked = leaks_token(str(response.headers.get("location")), token)
    assert not leaked


@pytest.mark.parametrize("which", ["wrong-password", "unknown-email"])
def test_login_failure_is_generic(frontend: Frontend, which: str) -> None:
    account = frontend.accounts["data_engineer"]
    if which == "wrong-password":
        attempt = Account(account.email, f"test-secret-not-real-{uuid4().hex}", account.role)
    else:
        attempt = Account(f"it-frontend-nobody-{uuid4().hex[:8]}@example.com", "x" * 16, "")
    response = frontend.login(attempt)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?error=invalid"
    assert set_cookie_count(response) == 0
    assert response.content == b""

    page = frontend.get(response.headers["location"])
    assert page.status_code == 200
    assert "Email or password is incorrect." in page.text
    assert attempt.email not in page.text


def test_login_lockout_shows_generic_message(frontend: Frontend) -> None:
    attempt = Account(f"it-frontend-locked-{uuid4().hex[:8]}@example.com", "x" * 16, "")
    locations = [frontend.login(attempt).headers["location"] for _ in range(11)]
    assert locations[:10] == ["/login?error=invalid"] * 10
    assert locations[10] == "/login?error=locked"
    page = frontend.get("/login?error=locked")
    assert "Too many failed attempts. Try again later." in page.text


def test_unknown_error_code_is_not_echoed(frontend: Frontend) -> None:
    page = frontend.get("/login?error=%3Cscript%3Eprobe-value")
    assert page.status_code == 200
    # Next.js serializes the URL into its escaped RSC payload; the page never renders it.
    assert "<script>probe-value" not in page.text
    assert 'data-testid="login-error"' not in page.text


# --- Logout -------------------------------------------------------------------------------


def test_logout_clears_the_cookie(frontend: Frontend) -> None:
    token = frontend.session("data_analyst")
    response = frontend.post("/api/session/logout", token, headers={"Origin": frontend.origin})
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    value, attributes = session_cookie(response)
    cleared = value == ""
    assert cleared
    assert attributes["max-age"] == "0"
    assert "httponly" in attributes
    assert "secure" in attributes
    assert attributes["path"] == "/"
    leaked = leaks_token(response.text, token)
    assert not leaked


# --- Origin check on every mutating route handler ----------------------------------------


def _bad_origins(frontend: Frontend) -> dict[str, dict[str, str]]:
    port = int(frontend.host.rpartition(":")[2])
    return {
        "missing": {},
        "foreign": {"Origin": "http://attacker.example"},
        "null": {"Origin": "null"},
        "other-port": {"Origin": f"http://127.0.0.1:{port + 1}"},
        "malformed": {"Origin": "not a url"},
    }


@pytest.mark.parametrize("origin", ["missing", "foreign", "null", "other-port", "malformed"])
def test_login_without_same_origin_gets_403(frontend: Frontend, origin: str) -> None:
    account = frontend.accounts["super_admin"]
    response = frontend.post(
        "/api/session/login",
        data={"email": account.email, "password": account.password},
        headers=_bad_origins(frontend)[origin],
    )
    assert response.status_code == 403
    assert set_cookie_count(response) == 0
    leaked = leaks_token(response.text)
    assert not leaked


@pytest.mark.parametrize("origin", ["missing", "foreign", "null", "other-port", "malformed"])
def test_logout_without_same_origin_gets_403(frontend: Frontend, origin: str) -> None:
    token = frontend.session("data_analyst")
    response = frontend.post("/api/session/logout", token, headers=_bad_origins(frontend)[origin])
    assert response.status_code == 403
    assert set_cookie_count(response) == 0


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize("origin", ["missing", "foreign", "null", "other-port", "malformed"])
def test_proxy_mutation_without_same_origin_gets_403(
    frontend: Frontend, origin: str, method: str
) -> None:
    token = frontend.session("super_admin")
    response = frontend.request(
        method,
        "/api/v1/auth/tokens",
        token,
        json={"name": "it-frontend"},
        headers=_bad_origins(frontend)[origin],
    )
    assert response.status_code == 403
    forbidden = response.json() == {"detail": "forbidden"}
    assert forbidden
    # Nothing reached the backend: the user has no PAT.
    with frontend.stack.connect("app_writer") as conn:
        count = conn.execute(
            "SELECT count(*) FROM auth.personal_access_tokens t JOIN auth.users u "
            "ON u.id = t.user_id WHERE u.email = %s",
            (frontend.accounts["super_admin"].email,),
        ).fetchone()[0]
    assert count == 0


# --- Route protection and role gating -----------------------------------------------------


@pytest.mark.parametrize("path", [*PAGES, "/jobs/anything", "/", "/mcp"])
def test_unauthenticated_page_redirects_to_login(frontend: Frontend, path: str) -> None:
    response = frontend.get(path)
    assert response.status_code == 307
    assert response.headers["location"] == "/login"


@pytest.mark.parametrize("role", ROLES)
def test_home_redirects_to_the_role_landing_page(frontend: Frontend, role: str) -> None:
    response = frontend.get("/", frontend.session(role))
    assert response.status_code == 307
    assert response.headers["location"] == LANDING[role]


@pytest.mark.parametrize("role", ROLES)
def test_login_then_home_lands_on_role_page(frontend: Frontend, role: str) -> None:
    token = frontend.session(role)
    landing = frontend.get("/", token).headers["location"]
    response = frontend.get(landing, token)
    assert response.status_code == 200
    shows_landing = f'data-testid="page-{landing.strip("/")}"' in response.text
    assert shows_landing


def test_invalid_session_clears_cookie_and_redirects(frontend: Frontend) -> None:
    response = frontend.get("/markets", Token("not-a-valid-jwt"))
    assert response.status_code == 307
    assert response.headers["location"] == "/login"
    value, attributes = session_cookie(response)
    cleared = value == ""
    assert cleared
    assert attributes["max-age"] == "0"


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("page", PAGES)
def test_role_gating(frontend: Frontend, role: str, page: str) -> None:
    token = frontend.session(role)
    response = frontend.get(page, token)
    testid = f'data-testid="page-{page.strip("/")}"'
    if role in PAGE_ACCESS[page]:
        assert response.status_code == 200
        email = frontend.accounts[role].email
        shows_page = has_all(response.text, testid, email, f'data-role="{role}"')
        assert shows_page
        shown = {href for href in NAV_LINKS if f'href="{href}"' in response.text}
        assert shown == {href for href, roles in PAGE_ACCESS.items() if role in roles}
        leaked = leaks_token(response.text, token)
        assert not leaked
    else:
        assert response.status_code == 307
        assert response.headers["location"] == LANDING[role]
        shows_page = testid in response.text
        assert not shows_page


def test_role_comes_from_me_not_from_the_jwt(frontend: Frontend) -> None:
    account = _create_user(frontend.stack, "super_admin")
    token = frontend.session_for(account)
    before = frontend.get("/users", token).status_code
    assert before == 200
    with frontend.stack.connect("app_writer", autocommit=True) as conn:
        conn.execute(
            "UPDATE auth.users SET role = CAST('data_analyst' AS auth.user_role) WHERE email = %s",
            (account.email,),
        )
    # Same cookie, same JWT: the new role from /api/v1/auth/me decides.
    response = frontend.get("/users", token)
    assert response.status_code == 307
    assert response.headers["location"] == "/markets"
    shows_page = 'data-testid="page-users"' in response.text
    assert not shows_page


def test_login_page_html_holds_no_token_when_signed_in(frontend: Frontend) -> None:
    token = frontend.session("super_admin")
    response = frontend.get("/login", token)
    assert response.status_code == 200
    leaked = leaks_token(response.text, token)
    assert not leaked


# --- Same-origin proxy --------------------------------------------------------------------


@pytest.mark.parametrize("role", ROLES)
def test_proxy_forwards_me_with_the_session(frontend: Frontend, role: str) -> None:
    token = frontend.session(role)
    response = frontend.get("/api/v1/auth/me", token)
    assert response.status_code == 200
    body = response.json()
    assert (body["email"], body["role"]) == (frontend.accounts[role].email, role)
    leaked = leaks_token(response.text, token)
    assert not leaked


@pytest.mark.parametrize("path", ["/api/v1/health", "/api/v1/auth/me"])
def test_proxy_head_has_no_body(frontend: Frontend, path: str) -> None:
    # Next.js serves HEAD with the GET handler; the proxy needs the session first.
    response = frontend.request("HEAD", path, frontend.session("data_analyst"))
    assert response.status_code == 200
    body_length = len(response.content)
    assert body_length == 0
    assert response.headers["content-type"].startswith("application/json")


def test_proxy_drops_browser_authorization_header(frontend: Frontend) -> None:
    analyst = frontend.session("data_analyst")
    admin = frontend.session("super_admin")
    # Only the cookie's session counts; a browser Authorization header is dropped.
    response = frontend.get("/api/v1/auth/me", analyst, bearer=admin)
    assert response.status_code == 200
    assert response.json()["role"] == "data_analyst"
    no_cookie = frontend.get("/api/v1/auth/me", bearer=admin)
    assert no_cookie.status_code == 401
    assert no_cookie.json() == {"detail": "not authenticated"}


@pytest.mark.parametrize(("role", "expected"), [("super_admin", 200), ("data_analyst", 403)])
def test_proxy_applies_backend_role_checks(frontend: Frontend, role: str, expected: int) -> None:
    response = frontend.get("/api/v1/health/details", frontend.session(role))
    assert response.status_code == expected


def test_proxy_backend_401_clears_cookie(frontend: Frontend) -> None:
    response = frontend.get("/api/v1/auth/me", Token("not-a-valid-jwt"))
    assert response.status_code == 401
    value, attributes = session_cookie(response)
    cleared = value == ""
    assert cleared
    assert attributes["max-age"] == "0"


def test_proxy_mutation_with_same_origin_reaches_backend(frontend: Frontend) -> None:
    token = frontend.session("data_engineer")
    response = frontend.post(
        "/api/v1/auth/tokens",
        token,
        json={"name": "it-frontend"},
        headers={"Origin": frontend.origin},
    )
    # The plaintext PAT is returned once by design (D12); never the session JWT.
    assert response.status_code == 201
    assert response.json()["name"] == "it-frontend"
    leaked = leaks_token(response.text, token)
    assert not leaked


def test_proxy_refuses_backend_login(frontend: Frontend) -> None:
    account = frontend.accounts["data_analyst"]
    response = frontend.post(
        "/api/v1/auth/login",
        json={"email": account.email, "password": account.password},
        headers={"Origin": frontend.origin},
    )
    assert response.status_code == 404
    leaked = leaks_token(response.text)
    assert not leaked


def test_proxy_password_change_moves_new_jwt_into_cookie(frontend: Frontend) -> None:
    account = _create_user(frontend.stack, "data_analyst")
    response = frontend.login(account)
    old_token = session_cookie(response)[0]
    new_password = f"test-secret-not-real-{uuid4().hex}"
    response = frontend.post(
        "/api/v1/auth/password",
        old_token,
        json={"current_password": account.password, "new_password": new_password},
        headers={"Origin": frontend.origin},
    )
    assert response.status_code == 200
    fixed_body = response.json() == {"detail": "password changed"}
    assert fixed_body
    new_token, attributes = session_cookie(response)
    leaked = leaks_token(response.text, old_token, new_token)
    assert not leaked
    assert "httponly" in attributes
    assert "secure" in attributes
    assert attributes["max-age"] == str(JWT_TTL_SECONDS)
    me_status = frontend.get("/api/v1/auth/me", new_token).status_code
    assert me_status == 200


@pytest.mark.parametrize(
    "path",
    [
        "/mcp",
        "/mcp/",
        "/api/mcp",
        "/api/v1/..%2F..%2Fmcp",
        "/api/v1/%2e%2e/%2e%2e/mcp",
        "/api/v1/.%2e/.%2e/mcp",
        "/api/v1/auth%2Fme",
        "/api/v1/%5C..%5C..%5Cmcp",
        "/api/v1/auth/..%2F..%2F..%2Fmcp",
    ],
)
def test_proxy_refuses_paths_outside_api_v1(frontend: Frontend, path: str) -> None:
    token = frontend.session("super_admin")
    for method in ("GET", "POST"):
        status, location, has_mcp_session, leaked = _raw_request(frontend, method, path, token)
        if status == 308:  # Next.js trailing-slash redirect, back to a refused path
            assert location == path.rstrip("/")
        else:
            assert status in (400, 404), (method, path, status)
        assert not has_mcp_session
        assert not leaked


@pytest.mark.parametrize("path", ["/api/v1/../../mcp", "/api/v1/auth/../../../mcp"])
def test_proxy_refuses_dot_segments(frontend: Frontend, path: str) -> None:
    token = frontend.session("super_admin")
    for method in ("GET", "POST"):
        status, _, has_mcp_session, leaked = _raw_request(frontend, method, path, token)
        assert status in (307, 400, 404), (method, path, status)
        assert not has_mcp_session
        assert not leaked


def _raw_request(
    frontend: Frontend, method: str, path: str, token: Token
) -> tuple[int, str | None, bool, bool]:
    """Send the path byte for byte: no client-side normalization or decoding.

    Returns the status, the Location header, whether an `mcp-session-id`
    header came back and whether the body leaks a token; never the raw headers.
    """
    host, _, port = frontend.host.rpartition(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=30)
    try:
        body = b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}' if method == "POST" else None
        conn.request(
            method,
            path,
            body=body,
            headers={
                "Cookie": f"{COOKIE}={token}",
                "Origin": frontend.origin,
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
        )
        response = conn.getresponse()
        text = response.read().decode(errors="replace")
        return (
            response.status,
            response.getheader("location"),
            response.getheader("mcp-session-id") is not None,
            leaks_token(text, token),
        )
    finally:
        conn.close()


# --- Phase 5a plumbing (IP-0006) ------------------------------------------------------------


def test_proxy_passes_correlation_id_and_no_store(frontend: Frontend) -> None:
    response = frontend.get("/api/v1/auth/me", frontend.session("data_analyst"))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert len(response.headers["x-request-id"]) == 32


def test_proxy_body_over_cap_gets_413(frontend: Frontend) -> None:
    token = frontend.session("data_analyst")
    oversized = b'{"name": "' + b"x" * (1024 * 1024 + 1) + b'"}'
    response = frontend.post(
        "/api/v1/auth/tokens",
        token,
        content=oversized,
        headers={"Origin": frontend.origin, "Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json() == {"detail": "request body too large"}


def test_proxy_body_over_cap_without_length_gets_413(frontend: Frontend) -> None:
    """A chunked body has no Content-Length; the stream read still stops at the cap."""
    token = frontend.session("data_analyst")

    def chunks():
        for _ in range(17):
            yield b"x" * (64 * 1024)

    response = frontend.post(
        "/api/v1/auth/tokens",
        token,
        content=chunks(),
        headers={"Origin": frontend.origin, "Content-Type": "application/json"},
    )
    assert response.status_code == 413


def test_login_body_over_cap_gets_413(frontend: Frontend) -> None:
    with frontend.client() as client:
        response = client.post(
            "/api/session/login",
            data={"email": "x@example.com", "password": "p" * (17 * 1024)},
            headers={"Origin": frontend.origin},
        )
    assert response.status_code == 413
    assert set_cookie_count(response) == 0


def test_proxy_profile_edit(frontend: Frontend) -> None:
    account = _create_user(frontend.stack, "data_analyst")
    token = frontend.session_for(account)
    response = frontend.request(
        "PATCH",
        "/api/v1/auth/me",
        token,
        json={"display_name": "Frontend Analyst"},
        headers={"Origin": frontend.origin},
    )
    assert response.status_code == 200
    assert response.json()["display_name"] == "Frontend Analyst"


def test_password_change_keeps_this_session_and_ends_others(frontend: Frontend) -> None:
    account = _create_user(frontend.stack, "data_analyst")
    this_browser = frontend.session_for(account)
    other_browser = frontend.session_for(account)
    time.sleep(1.1)  # the backend compares whole seconds of iat
    response = frontend.post(
        "/api/v1/auth/password",
        this_browser,
        json={
            "current_password": account.password,
            "new_password": f"test-secret-not-real-{uuid4().hex}",
        },
        headers={"Origin": frontend.origin},
    )
    assert response.status_code == 200
    fresh = session_cookie(response)[0]
    assert frontend.get("/api/v1/auth/me", fresh).status_code == 200
    assert frontend.get("/api/v1/auth/me", other_browser).status_code == 401


@pytest.mark.parametrize("path", ["/users/x", "/jobs/x", "/overview/deep/path"])
def test_nested_higher_role_paths_redirect(frontend: Frontend, path: str) -> None:
    response = frontend.get(path, frontend.session("data_analyst"))
    assert response.status_code == 307
    assert response.headers["location"] == "/markets"


@pytest.mark.parametrize("path", ["/users-x", "/accounts", "/marketsx"])
def test_lookalike_paths_are_not_pages(frontend: Frontend, path: str) -> None:
    response = frontend.get(path, frontend.session("data_analyst"))
    assert response.status_code == 404


def test_trailing_slash_is_normalized_then_gated(frontend: Frontend) -> None:
    token = frontend.session("data_analyst")
    first = frontend.get("/audit/", token)
    assert first.status_code == 308
    assert first.headers["location"] == "/audit"
    second = frontend.get("/audit", token)
    assert second.status_code == 307
    assert second.headers["location"] == "/markets"


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("path", ["/account/tokens", "/account/preferences"])
def test_account_tabs_open_for_every_role(frontend: Frontend, role: str, path: str) -> None:
    token = frontend.session(role)
    response = frontend.get(path, token)
    assert response.status_code == 200
    testid = f'data-testid="page-{path.strip("/").replace("/", "-")}"'
    shows_page = testid in response.text
    assert shows_page
    leaked = leaks_token(response.text, token)
    assert not leaked
