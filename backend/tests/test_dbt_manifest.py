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
