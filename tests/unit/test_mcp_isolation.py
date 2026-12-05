"""Mechanical guard for the Core/Platform ↔ MCP adapter boundary.

Core (``src/spec_agent_harness``) and Platform (``services/rd_gate``) must stay
free of adapter and MCP SDK imports. Adapters may depend on Core/Platform, never
the reverse.

The scan covers static ``import``/``from ... import`` statements only. Dynamic
loads such as ``importlib.import_module("mcp")`` or ``__import__("mcp")`` are
not visible to an AST walk and remain a code-review concern.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
LAYER_ROOTS = (
    REPO_ROOT / "src" / "spec_agent_harness",
    REPO_ROOT / "services" / "rd_gate",
)
FORBIDDEN_ROOTS = frozenset({"adapters", "mcp"})


def find_forbidden_imports(source: str, *, filename: str) -> list[str]:
    """Return forbidden static imports in one source string, with line numbers."""
    tree = ast.parse(source, filename=filename)
    offenders: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in FORBIDDEN_ROOTS:
                    offenders.append(f"{filename}:{node.lineno} imports {root!r}")
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            root = node.module.split(".")[0]
            if root in FORBIDDEN_ROOTS:
                offenders.append(f"{filename}:{node.lineno} imports {root!r}")
    return offenders


def _modules() -> Iterator[Path]:
    for root in LAYER_ROOTS:
        if root.is_dir():
            yield from sorted(root.rglob("*.py"))


def test_core_and_platform_do_not_import_adapters_or_mcp() -> None:
    offenders = [
        offender
        for module in _modules()
        for offender in find_forbidden_imports(
            module.read_text(encoding="utf-8"),
            filename=str(module.relative_to(REPO_ROOT)),
        )
    ]

    assert offenders == [], (
        "Core/Platform must stay MCP-independent; adapters are the only layer "
        "allowed to import adapters/mcp: " + "; ".join(offenders)
    )


def test_guard_detects_static_mcp_import() -> None:
    assert find_forbidden_imports("import mcp\n", filename="synthetic.py") == [
        "synthetic.py:1 imports 'mcp'"
    ]


def test_guard_detects_static_adapters_import() -> None:
    assert find_forbidden_imports(
        "from adapters.mcp import build_server\n",
        filename="synthetic.py",
    ) == ["synthetic.py:1 imports 'adapters'"]
