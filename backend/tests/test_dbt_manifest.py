"""Every dbt node builds in the schema its folder promises (BL-0003, IP-0004 T-0002).

dbt_project.yml maps layers by folder name, and a folder it does not list
falls back to `intermediate`. These tests run `dbt parse` (no database) and
check the manifest, so a model placed in the wrong folder, a new vendor or
domain folder missing from dbt_project.yml, or a legacy `target_schema` fails
here instead of landing in the wrong schema:

- models under src/sources build in staging, under src/domains in mart, under
  src/shared_dbt/intermediate in intermediate;
- snapshots build in mart, seeds in staging, data tests in intermediate;
- no node sets the legacy `target_schema` or `target_database`.

A copy of the project with deliberately misplaced models proves the check
fails when it should.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
DBT = Path(sys.executable).with_name("dbt")

MODEL_LAYERS = {
    "src/sources/": "staging",
    "src/domains/": "mart",
    "src/shared_dbt/intermediate/": "intermediate",
}
RESOURCE_LAYERS = {"snapshot": "mart", "seed": "staging", "test": "intermediate"}


def _parse(project: Path, tmp_path: Path) -> dict:
    target = tmp_path / "target"
    env = {
        # Fake connection values: dbt parse never connects.
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path),
        "DB_HOST": "localhost",
        "DB_PORT": "5432",
        "DB_NAME": "heron",
        "DBT_ENV_SECRET_TRANSFORMER_PASSWORD": "test-secret-not-real",
        "DBT_PROFILES_DIR": str(project),
        "DBT_TARGET_PATH": str(target),
        "DBT_LOG_PATH": str(tmp_path / "logs"),
        "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
    }
    result = subprocess.run(  # noqa: S603 - fixed argv, venv's own dbt
        [str(DBT), "parse", "--project-dir", str(project), "--no-partial-parse"],
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-2000:]
    return json.loads((target / "manifest.json").read_text())


def violations(manifest: dict) -> list[str]:
    found = []
    for unique_id, node in manifest["nodes"].items():
        kind = node["resource_type"]
        path = node["original_file_path"]
        if kind == "model":
            expected = next(
                (layer for prefix, layer in MODEL_LAYERS.items() if path.startswith(prefix)), None
            )
            if expected is None:
                found.append(f"{unique_id}: model outside a layer folder ({path})")
                continue
        elif kind in RESOURCE_LAYERS:
            expected = RESOURCE_LAYERS[kind]
        else:
            continue
        if node["schema"] != expected:
            found.append(f"{unique_id}: builds in {node['schema']}, expected {expected}")
        config = node.get("config") or {}
        for legacy in ("target_schema", "target_database"):
            if config.get(legacy):
                found.append(f"{unique_id}: sets legacy {legacy}")
    return found


def _copy_project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    for name in ("dbt_project.yml", "profiles.yml", ".dbtignore"):
        shutil.copy2(BACKEND / name, project / name)
    shutil.copytree(
        BACKEND / "src",
        project / "src",
        ignore=shutil.ignore_patterns("__pycache__", "*.py"),
    )
    return project


@pytest.mark.skipif(not DBT.exists(), reason="dbt is not installed in this environment")
def test_every_node_builds_in_its_layer(tmp_path: Path) -> None:
    manifest = _parse(BACKEND, tmp_path)
    assert violations(manifest) == []
    # The check must not pass on an empty project: every layer has a model.
    schemas = {
        node["schema"] for node in manifest["nodes"].values() if node["resource_type"] == "model"
    }
    assert schemas == {"staging", "intermediate", "mart"}


@pytest.mark.skipif(not DBT.exists(), reason="dbt is not installed in this environment")
def test_check_catches_misplaced_models(tmp_path: Path) -> None:
    project = _copy_project(tmp_path)
    # A vendor folder dbt_project.yml does not list falls back to intermediate.
    vendor = project / "src" / "sources" / "it_unlisted_vendor"
    vendor.mkdir()
    (vendor / "stg_it_unlisted_vendor__probe.sql").write_text("select 1 as probe\n")
    # A model in a listed domain folder that overrides its schema away from mart.
    domain = project / "src" / "domains" / "assets"
    domain.mkdir(parents=True, exist_ok=True)
    (domain / "it_domain_probe.sql").write_text(
        "{{ config(schema='intermediate') }}\nselect 1 as probe\n"
    )
    found = violations(_parse(project, tmp_path))
    assert any("stg_it_unlisted_vendor__probe" in item and "staging" in item for item in found)
    assert any("it_domain_probe" in item and "expected mart" in item for item in found)


def test_violations_flags_legacy_target_schema() -> None:
    manifest = {
        "nodes": {
            "snapshot.heron.snp_probe": {
                "resource_type": "snapshot",
                "original_file_path": "src/shared_dbt/snapshots/snp_probe.sql",
                "schema": "mart",
                "config": {"target_schema": "mart"},
            }
        }
    }
    assert violations(manifest) == ["snapshot.heron.snp_probe: sets legacy target_schema"]


MART_READER = "mcp_reader"
# Raw sources that ingestion writes today; each must declare warn-only freshness.
FRESH_RAW_SOURCES = {"coingecko_coins", "coingecko_asset_platforms", "yahoo_finance_ohlcv"}


def grant_violations(manifest: dict) -> list[str]:
    """Mart models and snapshots must grant SELECT to mcp_reader (D8, D41)."""
    found = []
    for unique_id, node in manifest["nodes"].items():
        if node["resource_type"] not in {"model", "snapshot"} or node["schema"] != "mart":
            continue
        grants = (node.get("config") or {}).get("grants") or {}
        if MART_READER not in (grants.get("select") or []):
            found.append(f"{unique_id}: no select grant to {MART_READER}")
    return found


def freshness_violations(manifest: dict) -> list[str]:
    """Written raw sources warn after 36 hours and never error (IP-0005 D-e)."""
    found = []
    seen = set()
    for unique_id, source in manifest["sources"].items():
        if source["source_name"] != "raw" or source["name"] not in FRESH_RAW_SOURCES:
            continue
        seen.add(source["name"])
        freshness = source.get("freshness") or {}
        warn = freshness.get("warn_after") or {}
        error = freshness.get("error_after") or {}
        if source.get("loaded_at_field") != "ingested_at":
            found.append(f"{unique_id}: loaded_at_field is not ingested_at")
        if (warn.get("count"), warn.get("period")) != (36, "hour"):
            found.append(f"{unique_id}: warn_after is not 36 hours")
        if error.get("count") is not None:
            found.append(f"{unique_id}: sets error_after")
    found.extend(f"source.heron.raw.{name}: missing" for name in FRESH_RAW_SOURCES - seen)
    return found


@pytest.mark.skipif(not DBT.exists(), reason="dbt is not installed in this environment")
def test_marts_grants_and_freshness(tmp_path: Path) -> None:
    manifest = _parse(BACKEND, tmp_path)
    assert grant_violations(manifest) == []
    assert freshness_violations(manifest) == []
    marts = {
        node["name"]
        for node in manifest["nodes"].values()
        if node["resource_type"] in {"model", "snapshot"} and node["schema"] == "mart"
    }
    assert {"dim_dates", "dim_sources", "snp_asset_metadata"} <= marts


def test_grant_check_flags_a_mart_without_the_reader_grant() -> None:
    manifest = {
        "nodes": {
            "model.heron.dim_probe": {
                "resource_type": "model",
                "schema": "mart",
                "config": {"grants": {"select": ["someone_else"]}},
            }
        }
    }
    assert grant_violations(manifest) == ["model.heron.dim_probe: no select grant to mcp_reader"]
