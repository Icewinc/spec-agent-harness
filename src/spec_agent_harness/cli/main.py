"""Command-line entry point for the harness."""

import typer

app = typer.Typer(no_args_is_help=True)


@app.callback()
def main() -> None:
    """Spec-driven agent harness."""
