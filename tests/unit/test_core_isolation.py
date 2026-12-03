"""Mechanical guard for the Core/Platform architecture boundary.

The Core layer (``src/spec_agent_harness``) must stay a zero-database,
zero-web-framework library. The Platform layer lives in ``services/`` and may
import Core, never the other way around.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

CORE_ROOT = Path(__file__).resolve().parents[2] / "src" / "spec_agent_harness"

FORBIDDEN_CORE_IMPORTS = frozenset(
    {
        "services",
        "fastapi",
        "uvicorn",
        "psycopg",
        "psycopg_pool",
        "pgvector",
    }
)


def _core_modules() -> Iterator[Path]:
    yield from sorted(CORE_ROOT.rglob("*.py"))


def _imported_roots(module_path: Path) -> Iterator[tuple[int, str]]:
    tree = ast.parse(module_path.read_text(encoding="utf-8"), filename=str(module_path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.lineno, node.module.split(".")[0]


def test_core_does_not_import_platform_layer() -> None:
    offenders = [
        f"{module.relative_to(CORE_ROOT)}:{lineno} imports {root!r}"
        for module in _core_modules()
        for lineno, root in _imported_roots(module)
        if root in FORBIDDEN_CORE_IMPORTS
    ]

    assert offenders == [], (
        "Core layer must not import Platform dependencies: " + "; ".join(offenders)
    )
