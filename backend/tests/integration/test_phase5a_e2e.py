"""Phase 5a browser tests (IP-0006): Playwright against the disposable stack.

The `frontend` fixture (shared with test_frontend_auth) builds and starts the
real backend and frontend in the heron-test project and creates one user per
role with a fake per-run password. This module runs `pnpm exec playwright
test` on the host with the frontend URL, the backend URL and those accounts
in E2E_* variables, and passes when every browser test passes.

The Playwright output is printed only on failure. It never holds a session
JWT; it may hold a freshly created test PAT, which belongs to a test user of
the disposable stack that is removed at module end.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.integration.test_frontend_auth import Frontend, _published, frontend  # noqa: F401

pytestmark = pytest.mark.integration

FRONTEND_DIR = Path(__file__).resolve().parents[3] / "frontend"
ENV_NAMES = {"data_analyst": "ANALYST", "data_engineer": "ENGINEER", "super_admin": "ADMIN"}
PLAYWRIGHT_TIMEOUT = 600


def test_playwright_suite(frontend: Frontend) -> None:  # noqa: F811
    pnpm = shutil.which("pnpm")
    if pnpm is None:
        pytest.fail("pnpm is required for the Playwright tests")
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "E2E_BASE_URL": frontend.base_url,
        "E2E_BACKEND_URL": f"http://{_published(frontend.stack, 'backend', 8000)}",
    }
    for role, name in ENV_NAMES.items():
        env[f"E2E_{name}_EMAIL"] = frontend.accounts[role].email
        env[f"E2E_{name}_PASSWORD"] = frontend.accounts[role].password
    result = subprocess.run(  # noqa: S603 - fixed command, no shell
        [pnpm, "exec", "playwright", "test"],
        cwd=FRONTEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=PLAYWRIGHT_TIMEOUT,
        check=False,
    )
    passed = result.returncode == 0
    if not passed:
        # Fake per-run passwords only; strip them anyway before printing.
        output = result.stdout + result.stderr
        for account in frontend.accounts.values():
            output = output.replace(account.password, "[REDACTED]")
        print(output[-20000:])
    assert passed
