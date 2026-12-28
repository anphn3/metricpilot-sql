"""The files around the code: they are written once and read by people and machines, so they go stale unnoticed."""

from __future__ import annotations

import re
import tomllib

import pytest
import yaml
from dotenv import dotenv_values
from packaging.requirements import Requirement

from metricpilot.settings import PROJECT_ROOT, Settings

# Read by the dashboard's build, not by the service.
DASHBOARD = {"NEXT_PUBLIC_API_URL"}


def test_the_environment_template_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Copying it to .env as it is gives the defaults, so every line in it is true and none has a stray comment."""
    template = dotenv_values(PROJECT_ROOT / ".env.example")
    known = {name.upper() for name in Settings.model_fields}
    assert set(template) - DASHBOARD <= known
    for name in known:
        monkeypatch.delenv(name, raising=False)
    assert Settings(_env_file=PROJECT_ROOT / ".env.example") == Settings(_env_file=None)


def test_compose_only_sets_what_the_service_reads() -> None:
    compose = yaml.safe_load((PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    known = {name.upper() for name in Settings.model_fields}
    assert set(compose["services"]["api"]["environment"]) <= known
    for service in ("api", "seed", "web"):
        build = compose["services"][service]["build"]
        assert (PROJECT_ROOT / build["context"] / build["dockerfile"]).is_file()
    assert set(compose["services"]["web"]["build"]["args"]) == DASHBOARD


def test_every_dependency_is_pinned_to_a_version_it_allows() -> None:
    project = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    wanted = [
        *project["dependencies"],
        *(line for extra in project["optional-dependencies"].values() for line in extra),
    ]
    lines = (PROJECT_ROOT / "constraints.txt").read_text(encoding="utf-8").splitlines()
    pinned = dict(line.split("==") for line in lines if line and not line.startswith("#"))
    versions = {name.lower().replace("_", "-"): version for name, version in pinned.items()}
    for requirement in map(Requirement, wanted):
        assert requirement.specifier.contains(versions[requirement.name.lower()]), requirement


def test_the_makefile_has_the_commands_the_project_promises() -> None:
    """`make` itself runs in CI; here only the names and the modules behind them are checked."""
    makefile = (PROJECT_ROOT / "Makefile").read_text(encoding="utf-8")
    targets = set(re.findall(r"^([a-z-]+):", makefile, re.MULTILINE))
    assert {"lint", "typecheck", "test", "seed", "eval-compare"} <= targets
    for module in re.findall(r"-m ((?:scripts|evals)\.[\w.]+)", makefile):
        assert (PROJECT_ROOT / f"{module.replace('.', '/')}.py").is_file()
