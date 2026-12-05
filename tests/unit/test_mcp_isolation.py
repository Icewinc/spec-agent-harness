"""Mechanical guard for the Core/Platform ↔ MCP adapter boundary.

Core (``src/spec_agent_harness``) and Platform (``services/rd_gate``) must stay
free of adapter and MCP SDK imports. Adapters may depend on Core/Platform, never
the reverse.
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


def _modules() -> Iterator[Path]:
    for root in LAYER_ROOTS:
        if root.is_dir():
            yield from sorted(root.rglob("*.py"))


def _imported_roots(module_path: Path) -> Iterator[tuple[int, str]]:
    tree = ast.parse(module_path.read_text(encoding="utf-8"), filename=str(module_path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.lineno, node.module.split(".")[0]


def test_core_and_platform_do_not_import_adapters_or_mcp() -> None:
    offenders = [
        f"{module.relative_to(REPO_ROOT)}:{lineno} imports {root!r}"
        for module in _modules()
        for lineno, root in _imported_roots(module)
        if root in FORBIDDEN_ROOTS
    ]

    assert offenders == [], (
        "Core/Platform must stay MCP-independent; adapters are the only layer "
        "allowed to import adapters/mcp: " + "; ".join(offenders)
    )
