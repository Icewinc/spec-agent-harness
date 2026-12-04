"""Mechanical guard for the domain purity red line.

The constitution requires ``domain/`` — in both the Core library and the
Platform service — to stay free of any external IO: no file access, no
subprocess, no environment reads, no database and no network. This test
enforces that by AST inspection rather than by convention.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

DOMAIN_ROOTS = (
    REPO_ROOT / "src" / "spec_agent_harness" / "domain",
    REPO_ROOT / "services" / "rd_gate" / "domain",
)

FORBIDDEN_IMPORTS = frozenset(
    {
        "os",
        "pathlib",
        "subprocess",
        "socket",
        "shutil",
        "glob",
        "tempfile",
        "urllib",
        "http",
        "requests",
        "psycopg",
        "psycopg_pool",
        "sqlalchemy",
        "fastapi",
        "uvicorn",
        "importlib",
    }
)

FORBIDDEN_CALLS = frozenset({"open", "eval", "exec", "compile", "input", "__import__"})


def _domain_modules() -> Iterator[Path]:
    for root in DOMAIN_ROOTS:
        if root.is_dir():
            yield from sorted(root.rglob("*.py"))


def test_domain_roots_exist() -> None:
    missing = [str(root) for root in DOMAIN_ROOTS if not root.is_dir()]

    assert missing == [], f"domain roots must exist: {missing}"


def test_domain_modules_import_nothing_that_touches_io() -> None:
    offenders: list[str] = []
    for module in _domain_modules():
        tree = ast.parse(module.read_text(encoding="utf-8"), filename=str(module))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root in FORBIDDEN_IMPORTS:
                        offenders.append(
                            f"{module.name}:{node.lineno} imports {root!r}"
                        )
            elif (
                isinstance(node, ast.ImportFrom)
                and node.level == 0
                and node.module is not None
            ):
                root = node.module.split(".")[0]
                if root in FORBIDDEN_IMPORTS:
                    offenders.append(f"{module.name}:{node.lineno} imports {root!r}")

    assert offenders == [], "domain must stay zero-IO: " + "; ".join(offenders)


def test_domain_modules_call_no_io_builtins() -> None:
    offenders: list[str] = []
    for module in _domain_modules():
        tree = ast.parse(module.read_text(encoding="utf-8"), filename=str(module))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in FORBIDDEN_CALLS
            ):
                offenders.append(f"{module.name}:{node.lineno} calls {node.func.id}()")

    assert offenders == [], "domain must stay zero-IO: " + "; ".join(offenders)


def test_domain_modules_read_no_environment() -> None:
    offenders: list[str] = []
    for module in _domain_modules():
        tree = ast.parse(module.read_text(encoding="utf-8"), filename=str(module))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in {"environ", "getenv"}:
                offenders.append(f"{module.name}:{node.lineno} touches {node.attr}")

    assert offenders == [], "domain must not read the environment: " + "; ".join(
        offenders
    )


def test_domain_modules_do_not_import_the_database_layer() -> None:
    offenders: list[str] = []
    for module in _domain_modules():
        tree = ast.parse(module.read_text(encoding="utf-8"), filename=str(module))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or node.module is None:
                continue
            parts = node.module.split(".")
            if "db" in parts or "retrieval" in parts:
                offenders.append(f"{module.name}:{node.lineno} imports {node.module}")

    assert offenders == [], (
        "domain must not depend on persistence or retrieval: " + "; ".join(offenders)
    )
