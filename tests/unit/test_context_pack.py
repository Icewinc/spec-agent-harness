from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from spec_agent_harness.cli.main import app
from spec_agent_harness.scout.context_pack import (
    ContextPackError,
    build_context_pack,
    compare_public_signatures,
    compare_sources,
    public_signatures,
)


def test_build_context_pack_extracts_public_api_and_skips_ignored_dirs(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "tests" / "unit").mkdir(parents=True)
    (repo / "src" / "pkg" / "__pycache__").mkdir()
    (repo / ".venv" / "lib").mkdir(parents=True)
    (repo / ".git").mkdir()
    (repo / ".harness").mkdir()

    (repo / "src" / "pkg" / "alpha.py").write_text(
        '''"""Alpha module docstring for context pack testing."""

PUBLIC_LIMIT = 42
TYPED_FLAG: bool = True
_PRIVATE_CONST = "hidden"
lower_var = 1


class AlphaClient:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url

    async def fetch(self, item_id: int) -> dict[str, str]:
        return {}

    def _internal(self) -> None:
        return None


class _HiddenHelper:
    def expose(self) -> int:
        return 1


def run_task(name: str, retries: int = 2) -> bool:
    return True


def _secret_helper() -> None:
    return None
''',
        encoding="utf-8",
    )
    (repo / "tests" / "unit" / "test_alpha.py").write_text(
        "def test_ok() -> None:\n    assert True\n",
        encoding="utf-8",
    )
    (repo / "src" / "pkg" / "__pycache__" / "cached.py").write_text(
        "def cached_fn() -> None:\n    pass\n",
        encoding="utf-8",
    )
    (repo / ".venv" / "lib" / "dep.py").write_text(
        "def venv_fn() -> None:\n    pass\n",
        encoding="utf-8",
    )
    (repo / ".git" / "hook.py").write_text(
        "def git_fn() -> None:\n    pass\n",
        encoding="utf-8",
    )
    (repo / ".harness" / "scratch.py").write_text(
        "def harness_fn() -> None:\n    pass\n",
        encoding="utf-8",
    )

    pack = build_context_pack([Path("src"), repo / ".venv"], repo_root=repo)

    assert "# Context Pack" in pack
    assert "## Directory Tree" in pack
    assert "## Files" in pack
    assert "src/pkg/alpha.py" in pack
    assert "tests/unit/test_alpha.py" in pack
    assert "Alpha module docstring for context pack testing." in pack
    assert "PUBLIC_LIMIT = 42" in pack
    assert "TYPED_FLAG: bool = True" in pack
    assert "class AlphaClient" in pack
    assert "def __init__(self, base_url: str) -> None" in pack
    assert "async def fetch(self, item_id: int) -> dict[str, str]" in pack
    assert "def run_task(name: str, retries: int=2) -> bool" in pack

    assert "_PRIVATE_CONST" not in pack
    assert "lower_var" not in pack
    assert "_internal" not in pack
    assert "_HiddenHelper" not in pack
    assert "_secret_helper" not in pack
    assert "cached_fn" not in pack
    assert "venv_fn" not in pack
    assert "git_fn" not in pack
    assert "harness_fn" not in pack


def test_build_context_pack_respects_max_chars_at_file_boundaries(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    for idx in range(5):
        (repo / "src" / f"mod_{idx}.py").write_text(
            f'"""Module {idx} summary."""\n\n'
            f"def first_{idx}(value: int) -> int:\n    return value\n\n"
            f"def second_{idx}(label: str) -> str:\n    return label\n",
            encoding="utf-8",
        )

    full_pack = build_context_pack([Path("src")], repo_root=repo, max_chars=50_000)
    assert len(full_pack) > 550

    limit = 550
    truncated = build_context_pack([Path("src")], repo_root=repo, max_chars=limit)

    assert len(truncated) <= limit
    assert "truncated:" in truncated
    assert "omitted" in truncated

    # No partially cut file sections: every included module keeps both signatures.
    for idx in range(5):
        if f"src/mod_{idx}.py" in truncated and f"def first_{idx}(" in truncated:
            assert f"def second_{idx}(" in truncated


def test_build_context_pack_handles_syntax_error_file_without_crashing(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    (repo / "src" / "ok.py").write_text(
        "def healthy() -> str:\n    return 'ok'\n",
        encoding="utf-8",
    )

    pack = build_context_pack([Path("src")], repo_root=repo)

    assert "src/broken.py" in pack
    assert "Parse error" in pack
    assert "def healthy() -> str" in pack


def test_public_signatures_includes_init_and_excludes_private() -> None:
    source = """
class Service:
    def __init__(self, token: str) -> None:
        pass

    async def call(self, payload: bytes) -> int:
        return 0

    def _helper(self) -> None:
        pass

    def __mangled(self) -> None:
        pass


class _Internal:
    def run(self) -> None:
        pass


def top_fn(x: int) -> str:
    return str(x)


async def async_fn(items: list[str]) -> None:
    return None


def _private_fn() -> None:
    pass
"""

    sigs = public_signatures(source)

    assert sigs == {
        "Service.__init__": "def __init__(self, token: str) -> None",
        "Service.call": "async def call(self, payload: bytes) -> int",
        "top_fn": "def top_fn(x: int) -> str",
        "async_fn": "async def async_fn(items: list[str]) -> None",
    }


def test_compare_sources_detects_public_changes_and_ignores_private() -> None:
    before = """
class Worker:
    def __init__(self, count: int) -> None:
        pass

    def run(self, item: str) -> bool:
        return True

    def _step(self) -> int:
        return 1


def removed_fn(x: int) -> int:
    return x


def unchanged_fn(x: int) -> int:
    return x + 1


def _private_fn(a: int) -> int:
    return a
"""
    after = """
class Worker:
    def __init__(self, count: int) -> None:
        pass

    def run(self, item: str, dry_run: bool = False) -> str:
        return "ok"

    def _step(self, extra: str) -> str:
        return extra


def added_fn() -> None:
    pass


def unchanged_fn(x: int) -> int:
    # Implementation change only; signature stays identical.
    return x + 2


def _private_fn(a: str, b: str) -> str:
    return a + b
"""

    changed = compare_sources(before, after)

    assert changed == ("Worker.run", "added_fn", "removed_fn")
    assert compare_public_signatures({"a": "def a()"}, {"a": "def a()"}) == ()


def test_errors_raise_context_pack_error(tmp_path: Path) -> None:
    with pytest.raises(ContextPackError):
        public_signatures("def bad(:\n")

    with pytest.raises(ContextPackError):
        compare_sources("def ok(): pass", "def bad(:")

    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("X = 1\n", encoding="utf-8")

    with pytest.raises(ContextPackError):
        build_context_pack([Path("missing.py")], repo_root=repo)

    with pytest.raises(ContextPackError):
        build_context_pack([outside], repo_root=repo)

    with pytest.raises(ContextPackError):
        build_context_pack([Path(".")], repo_root=repo, max_chars=0)


def test_build_context_pack_on_self_repo_contains_parse_task_spec() -> None:
    repo_root = Path(__file__).resolve().parents[2]

    pack = build_context_pack([Path("src")], repo_root=repo_root, max_chars=200_000)

    assert "src/spec_agent_harness/domain/spec.py" in pack
    assert "tests/unit/test_spec.py" in pack
    assert "def parse_task_spec(raw_markdown: str) -> TaskSpec" in pack


def test_cli_scout_writes_pack_and_reports_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "sample.py").write_text(
        "def greet(name: str) -> str:\n    return name\n",
        encoding="utf-8",
    )
    outside = tmp_path / "outside.py"
    outside.write_text("X = 1\n", encoding="utf-8")
    monkeypatch.chdir(repo)

    output_file = repo / ".harness" / "out.md"
    result = CliRunner().invoke(
        app,
        ["scout", "src", "--output", str(output_file)],
    )

    assert result.exit_code == 0, result.output
    assert "CONTEXT PACK:" in result.output
    assert "chars)" in result.output
    assert output_file.exists()
    assert "def greet(name: str) -> str" in output_file.read_text(encoding="utf-8")

    bad_max = CliRunner().invoke(app, ["scout", "src", "--max-chars", "0"])
    assert bad_max.exit_code == 2

    bad_outside = CliRunner().invoke(app, ["scout", str(outside)])
    assert bad_outside.exit_code == 2
