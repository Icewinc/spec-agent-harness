import tomllib
from importlib.metadata import version
from pathlib import Path

import typer

from spec_agent_harness import __version__
from spec_agent_harness.cli.main import app


def test_version_matches_package_metadata_and_pyproject() -> None:
    pyproject_path = Path(__file__).resolve().parents[2] / "pyproject.toml"
    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    expected = str(pyproject["project"]["version"])

    assert __version__ == expected
    assert __version__ == version("spec-agent-harness")


def test_cli_app_is_available() -> None:
    assert isinstance(app, typer.Typer)
