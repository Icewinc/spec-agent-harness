import typer

from spec_agent_harness import __version__
from spec_agent_harness.cli.main import app


def test_version_is_exposed() -> None:
    assert __version__ == "0.1.0"


def test_cli_app_is_available() -> None:
    assert isinstance(app, typer.Typer)
