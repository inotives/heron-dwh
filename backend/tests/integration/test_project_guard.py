"""Offline unit test (no integration marker): the fixture refuses the dev project."""

import pytest

from tests.integration.conftest import DEFAULT_PROJECT, project_name


@pytest.mark.parametrize("name", ["heron", "", "heron_test", "other", "heron-testing"])
def test_project_name_refuses_non_test_projects(monkeypatch, name: str) -> None:
    monkeypatch.setenv("HERON_TEST_PROJECT", name)
    with pytest.raises(pytest.UsageError):
        project_name()


@pytest.mark.parametrize("name", [DEFAULT_PROJECT, f"{DEFAULT_PROJECT}-2"])
def test_project_name_accepts_test_projects(monkeypatch, name: str) -> None:
    monkeypatch.setenv("HERON_TEST_PROJECT", name)
    assert project_name() == name


def test_project_name_defaults_to_heron_test(monkeypatch) -> None:
    monkeypatch.delenv("HERON_TEST_PROJECT", raising=False)
    assert project_name() == DEFAULT_PROJECT
