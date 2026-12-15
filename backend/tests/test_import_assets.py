"""Tracked-asset CSV parsing and checks (IP-0004 T-0003).

The database upsert is covered in tests/integration/test_import_assets.py.
"""

from pathlib import Path

import pytest

from src import import_assets
from src.import_assets import (
    ASSETS_FILE,
    PARAMS_FILE,
    ImportError_,
    ImportSettings,
    read_files,
)

ASSETS = """id,symbol,name,category
GOLD-commodity,GOLD,Gold Futures,commodity
BTC-crypto,BTC,Bitcoin,crypto
AAPL-stock,aapl, Apple Inc. ,stock
"""
PARAMS = """symbol,ticker,is_active
GOLD,GC=F,true
btc,BTC-USD,TRUE
AAPL,AAPL,false
"""


def _write(tmp_path: Path, assets: str | None = ASSETS, params: str | None = PARAMS) -> Path:
    if assets is not None:
        (tmp_path / ASSETS_FILE).write_text(assets, encoding="utf-8")
    if params is not None:
        (tmp_path / PARAMS_FILE).write_text(params, encoding="utf-8")
    return tmp_path


def _errors(tmp_path: Path) -> list[str]:
    with pytest.raises(ImportError_) as caught:
        read_files(tmp_path)
    return caught.value.errors


def test_parses_and_maps_categories(tmp_path: Path) -> None:
    assets, params = read_files(_write(tmp_path))
    assert [(a.csv_id, a.symbol, a.name, a.asset_class) for a in assets] == [
        ("GOLD-commodity", "GOLD", "Gold Futures", "commodity"),
        ("BTC-crypto", "BTC", "Bitcoin", "crypto"),
        ("AAPL-stock", "AAPL", "Apple Inc.", "equity"),
    ]
    assert [(p.symbol, p.ticker, p.is_active) for p in params] == [
        ("GOLD", "GC=F", True),
        ("BTC", "BTC-USD", True),
        ("AAPL", "AAPL", False),
    ]


def test_params_file_is_optional(tmp_path: Path) -> None:
    assets, params = read_files(_write(tmp_path, params=None))
    assert len(assets) == 3
    assert params is None


def test_byte_order_mark_and_blank_lines_are_accepted(tmp_path: Path) -> None:
    _write(tmp_path, assets="﻿" + ASSETS + "\n,,,\n")
    assets, _ = read_files(tmp_path)
    assert len(assets) == 3


def test_missing_assets_file(tmp_path: Path) -> None:
    assert _errors(_write(tmp_path, assets=None)) == [
        f"{ASSETS_FILE}: not found in the import folder"
    ]


@pytest.mark.parametrize(
    ("assets", "expected"),
    [
        ("symbol,id,name,category\n", f"{ASSETS_FILE}:1: header must be id,symbol,name,category"),
        ("", f"{ASSETS_FILE}:1: header must be id,symbol,name,category"),
        ("id,symbol,name,category\nX,X,X\n", f"{ASSETS_FILE}:2: expected 4 columns"),
        ("id,symbol,name,category\nX,BAD/SYM,X,crypto\n", f"{ASSETS_FILE}:2: invalid symbol"),
        ("id,symbol,name,category\nX,X, ,crypto\n", f"{ASSETS_FILE}:2: invalid name"),
        (
            "id,symbol,name,category\nX,X,X,bond\n",
            f"{ASSETS_FILE}:2: category must be one of stock, crypto, commodity",
        ),
        (
            "id,symbol,name,category\n" + "x" * 65 + ",X,X,crypto\n",
            f"{ASSETS_FILE}:2: invalid id",
        ),
        (
            "id,symbol,name,category\nA,BTC,X,crypto\nB,btc,Y,crypto\n",
            f"{ASSETS_FILE}:3: duplicate symbol (first on line 2)",
        ),
    ],
)
def test_asset_errors(tmp_path: Path, assets: str, expected: str) -> None:
    assert _errors(_write(tmp_path, assets=assets, params=None)) == [expected]


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        (
            "symbol,ticker\nBTC,BTC-USD\n",
            f"{PARAMS_FILE}:1: header must be symbol,ticker,is_active",
        ),
        ("symbol,ticker,is_active\nBTC,BTC USD,true\n", f"{PARAMS_FILE}:2: invalid ticker"),
        ("symbol,ticker,is_active\nBTC,BTC/USD,true\n", f"{PARAMS_FILE}:2: invalid ticker"),
        (
            "symbol,ticker,is_active\nBTC,BTC-USD,yes\n",
            f"{PARAMS_FILE}:2: is_active must be true or false",
        ),
        (
            "symbol,ticker,is_active\nBTC,BTC-USD,true\nBTC,XBT-USD,true\n",
            f"{PARAMS_FILE}:3: duplicate symbol (first on line 2)",
        ),
        (
            "symbol,ticker,is_active\nBTC,BTC-USD,true\nETH,BTC-USD,true\n",
            f"{PARAMS_FILE}:3: duplicate ticker (first on line 2)",
        ),
    ],
)
def test_param_errors(tmp_path: Path, params: str, expected: str) -> None:
    assert _errors(_write(tmp_path, params=params)) == [expected]


def test_reports_every_error_across_both_files(tmp_path: Path) -> None:
    _write(
        tmp_path,
        assets="id,symbol,name,category\nX,X,X,bond\nY,Y/,Y,crypto\n",
        params="symbol,ticker,is_active\nX,X X,maybe\n",
    )
    assert len(_errors(tmp_path)) == 4


def test_oversized_file_is_refused(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(import_assets, "MAX_FILE_BYTES", 10)
    assert _errors(_write(tmp_path, params=None)) == [
        f"{ASSETS_FILE}: file is larger than 10 bytes"
    ]


def test_settings_refuse_placeholder_and_hide_input(monkeypatch) -> None:
    for name, value in {"DB_HOST": "db", "DB_PORT": "5432", "DB_NAME": "heron"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("APP_WRITER_PASSWORD", "change-me")
    with pytest.raises(ValueError) as caught:
        ImportSettings()
    assert "change-me" not in str(caught.value).replace("the change-me placeholder", "")


def test_main_reports_missing_settings_by_name_only(monkeypatch, capsys) -> None:
    for name in ("DB_HOST", "DB_PORT", "DB_NAME", "APP_WRITER_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APP_WRITER_PASSWORD", "test-secret-not-real-import")
    assert import_assets.main(["--dir", "/nonexistent"]) == 2
    err = capsys.readouterr().err
    assert "DB_HOST" in err
    assert "test-secret-not-real-import" not in err


def test_main_reports_file_errors_and_writes_nothing(tmp_path: Path, monkeypatch, capsys) -> None:
    for name, value in {
        "DB_HOST": "db",
        "DB_PORT": "5432",
        "DB_NAME": "heron",
        "APP_WRITER_PASSWORD": "test-secret-not-real-import",
    }.items():
        monkeypatch.setenv(name, value)

    def _no_engine(settings):  # read errors must stop before any connection
        raise AssertionError("connected despite invalid files")

    monkeypatch.setattr(import_assets, "_engine", _no_engine)
    _write(tmp_path, assets="id,symbol,name,category\nX,X,X,bond\n", params=None)
    assert import_assets.main(["--dir", str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert "nothing was written" in err
    assert f"{ASSETS_FILE}:2: category must be one of" in err
