"""Tracked-asset import against the disposable stack (IP-0004 T-0003).

The import writes as app_writer into config.*. The stack is shared by the
whole session, so every test uses its own random symbols and tickers, and
deactivates the assets and mappings it created when it finishes, so later
ingestion runs never fetch them.
"""

import asyncio
import secrets
from collections.abc import Iterator
from pathlib import Path

import pytest

from src.import_assets import (
    ASSETS_FILE,
    PARAMS_FILE,
    ImportError_,
    ImportSettings,
    run_import,
)
from tests.integration.conftest import DB_NAME, ComposeStack

pytestmark = pytest.mark.integration


@pytest.fixture
def prefix(stack: ComposeStack) -> Iterator[str]:
    value = "IT" + secrets.token_hex(3).upper()
    yield value
    with stack.connect("app_writer") as conn:
        conn.execute(
            "UPDATE config.asset_source_mappings SET is_active = false WHERE asset_id IN "
            "(SELECT id FROM config.tracked_assets WHERE symbol LIKE %s)",
            (value + "%",),
        )
        conn.execute(
            "UPDATE config.tracked_assets SET is_active = false WHERE symbol LIKE %s",
            (value + "%",),
        )
        conn.commit()


@pytest.fixture
def settings(stack: ComposeStack) -> ImportSettings:
    return ImportSettings(
        db_host=stack.host,
        db_port=stack.port,
        db_name=DB_NAME,
        app_writer_password=stack.passwords["app_writer"],
    )


def _files(folder: Path, assets: list[str], params: list[str] | None) -> Path:
    folder.mkdir(exist_ok=True)
    folder.chmod(0o755)  # the tools container runs as another user
    (folder / ASSETS_FILE).write_text("id,symbol,name,category\n" + "".join(assets))
    (folder / ASSETS_FILE).chmod(0o644)
    if params is not None:
        (folder / PARAMS_FILE).write_text("symbol,ticker,is_active\n" + "".join(params))
        (folder / PARAMS_FILE).chmod(0o644)
    return folder


def _rows(stack: ComposeStack, prefix: str) -> list[tuple]:
    with stack.connect("app_writer") as conn:
        return conn.execute(
            "SELECT a.symbol, a.name, a.asset_class, a.metadata ->> 'csv_id', a.is_active, "
            "m.external_id, m.priority, m.is_active "
            "FROM config.tracked_assets a LEFT JOIN config.asset_source_mappings m "
            "ON m.asset_id = a.id AND m.source_name = 'yahoo_finance' "
            "WHERE a.symbol LIKE %s ORDER BY a.symbol",
            (prefix + "%",),
        ).fetchall()


def test_import_upserts_and_is_idempotent(tmp_path, stack, settings, prefix) -> None:
    p = prefix
    folder = _files(
        tmp_path / "data",
        [
            f"{p}G-commodity,{p}G,Gold probe,commodity\n",
            f"{p}C-crypto,{p}C,Coin probe,crypto\n",
            f"{p}S-stock,{p}S,Stock probe,stock\n",
        ],
        [f"{p}G,{p}G=F,true\n", f"{p}C,{p}C-USD,false\n"],
    )
    first = asyncio.run(run_import(folder, settings))
    assert (first.assets.inserted, first.mappings.inserted) == (3, 2)
    assert _rows(stack, p) == [
        (f"{p}C", "Coin probe", "crypto", f"{p}C-crypto", True, f"{p}C-USD", 1, False),
        (f"{p}G", "Gold probe", "commodity", f"{p}G-commodity", True, f"{p}G=F", 1, True),
        (f"{p}S", "Stock probe", "equity", f"{p}S-stock", True, None, None, None),
    ]
    second = asyncio.run(run_import(folder, settings))
    assert (second.assets.unchanged, second.mappings.unchanged) == (3, 2)
    assert (second.assets.inserted + second.assets.updated) == 0


def test_update_changes_only_listed_rows(tmp_path, stack, settings, prefix) -> None:
    p = prefix
    asyncio.run(
        run_import(
            _files(
                tmp_path / "one",
                [f"{p}A-crypto,{p}A,Alpha,crypto\n", f"{p}B-crypto,{p}B,Beta,crypto\n"],
                [f"{p}A,{p}A-USD,true\n"],
            ),
            settings,
        )
    )
    # A second file renames A, remaps its ticker, and leaves B out entirely.
    result = asyncio.run(
        run_import(
            _files(
                tmp_path / "two",
                [f"{p}A-crypto,{p}A,Alpha Renamed,crypto\n"],
                [f"{p}A,{p}A-EUR,false\n"],
            ),
            settings,
        )
    )
    assert (result.assets.updated, result.mappings.updated) == (1, 1)
    assert _rows(stack, p) == [
        (f"{p}A", "Alpha Renamed", "crypto", f"{p}A-crypto", True, f"{p}A-EUR", 1, False),
        (f"{p}B", "Beta", "crypto", f"{p}B-crypto", True, None, None, None),
    ]


def test_unknown_param_symbol_writes_nothing(tmp_path, stack, settings, prefix) -> None:
    p = prefix
    folder = _files(
        tmp_path / "data", [f"{p}N-crypto,{p}N,New,crypto\n"], [f"{p}X,{p}X-USD,true\n"]
    )
    with pytest.raises(ImportError_) as caught:
        asyncio.run(run_import(folder, settings))
    assert caught.value.errors == [f"{PARAMS_FILE}:2: symbol is not a tracked asset"]
    assert _rows(stack, p) == []


def test_ticker_of_another_asset_writes_nothing(tmp_path, stack, settings, prefix) -> None:
    p = prefix
    # BTC-USD already belongs to the seeded BTC asset.
    folder = _files(tmp_path / "data", [f"{p}D-crypto,{p}D,Dup,crypto\n"], [f"{p}D,BTC-USD,true\n"])
    with pytest.raises(ImportError_) as caught:
        asyncio.run(run_import(folder, settings))
    assert caught.value.errors == [f"{PARAMS_FILE}:2: ticker is already mapped to another asset"]
    assert _rows(stack, p) == []


def test_tools_service_imports_from_the_mounted_folder(tmp_path, stack, prefix) -> None:
    p = prefix
    folder = _files(tmp_path / "data", [f"{p}M-crypto,{p}M,Mounted,crypto\n"], None)
    result = stack.compose(
        "--profile",
        "tools",
        "run",
        "--rm",
        "--no-TTY",
        "import-assets",
        extra_env={"TRACKED_ASSETS_DIR": str(folder)},
        timeout=300,
    )
    assert "tracked assets: 1 inserted, 0 updated, 0 unchanged" in result.stdout
    assert f"skipped ({PARAMS_FILE} not found)" in result.stdout
    assert _rows(stack, p)[0][:5] == (f"{p}M", "Mounted", "crypto", f"{p}M-crypto", True)
    for secret in stack.secret_values:
        assert secret not in result.stdout + result.stderr


def test_tools_service_cannot_write_the_mounted_folder(tmp_path, stack) -> None:
    folder = _files(tmp_path / "data", [], None)
    result = stack.compose(
        "--profile",
        "tools",
        "run",
        "--rm",
        "--no-TTY",
        "--entrypoint",
        "sh",
        "import-assets",
        "-c",
        "touch /data/probe && echo writable || echo read-only",
        extra_env={"TRACKED_ASSETS_DIR": str(folder)},
        timeout=300,
    )
    assert result.stdout.strip().splitlines()[-1] == "read-only"
    assert not (folder / "probe").exists()
