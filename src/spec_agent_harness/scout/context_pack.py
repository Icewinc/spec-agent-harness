"""AST-based context pack builder and public signature comparator."""

from __future__ import annotations

import ast
from collections.abc import Mapping, Sequence
from pathlib import Path

_SKIP_DIRS = frozenset({"__pycache__", ".venv", ".git", ".harness"})
_DOCSTRING_MAX_CHARS = 160
_CONSTANT_MAX_CHARS = 100


class ContextPackError(RuntimeError):
    """Raised when context pack generation or signature parsing fails."""


def _is_public_top_level_name(name: str) -> bool:
    return not name.startswith("_")


def _is_public_method_name(name: str) -> bool:
    return name == "__init__" or not name.startswith("_")


def _format_type_params(node: ast.AST) -> str:
    raw = getattr(node, "type_params", None)
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return ""
    parts = [ast.unparse(item) for item in raw if isinstance(item, ast.AST)]
    return f"[{', '.join(parts)}]" if parts else ""


def _format_function_signature(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> str:
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    type_params = _format_type_params(node)
    args = ast.unparse(node.args)
    returns = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    return f"{prefix} {node.name}{type_params}({args}){returns}"


def _format_class_header(node: ast.ClassDef) -> str:
    type_params = _format_type_params(node)
    bases = [ast.unparse(base) for base in node.bases]
    keywords = [
        f"{kw.arg}={ast.unparse(kw.value)}"
        if kw.arg is not None
        else f"**{ast.unparse(kw.value)}"
        for kw in node.keywords
    ]
    inheritance = bases + keywords
    bases_str = f"({', '.join(inheritance)})" if inheritance else ""
    return f"class {node.name}{type_params}{bases_str}"


def _parse_module(source: str) -> ast.Module:
    try:
        return ast.parse(source)
    except SyntaxError as exc:
        raise ContextPackError(f"syntax error at line {exc.lineno}: {exc.msg}") from exc


def public_signatures(source: str) -> dict[str, str]:
    """Extract normalized signatures for public functions and class methods."""
    tree = _parse_module(source)
    signatures: dict[str, str] = {}

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _is_public_top_level_name(node.name):
                signatures[node.name] = _format_function_signature(node)
        elif isinstance(node, ast.ClassDef) and _is_public_top_level_name(node.name):
            for item in node.body:
                if isinstance(
                    item, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and _is_public_method_name(item.name):
                    key = f"{node.name}.{item.name}"
                    signatures[key] = _format_function_signature(item)

    return signatures


def compare_public_signatures(
    before: Mapping[str, str],
    after: Mapping[str, str],
) -> tuple[str, ...]:
    """Return sorted names of added, removed, or changed public signatures."""
    all_names = sorted(set(before) | set(after))
    return tuple(name for name in all_names if before.get(name) != after.get(name))


def compare_sources(before_source: str, after_source: str) -> tuple[str, ...]:
    """Compare public signatures extracted from two Python source strings."""
    return compare_public_signatures(
        public_signatures(before_source),
        public_signatures(after_source),
    )


def _truncate_inline(text: str, limit: int) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return f"{collapsed[: limit - 3]}..."


def _is_public_constant_name(name: str) -> bool:
    return not name.startswith("_") and name.isupper()


def _extract_public_constants(tree: ast.Module) -> list[str]:
    constants: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            value_repr = _truncate_inline(ast.unparse(node.value), _CONSTANT_MAX_CHARS)
            for target in node.targets:
                if isinstance(target, ast.Name) and _is_public_constant_name(target.id):
                    constants.append(f"{target.id} = {value_repr}")
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and _is_public_constant_name(node.target.id)
        ):
            annotation = ast.unparse(node.annotation)
            if node.value is not None:
                value_repr = _truncate_inline(
                    ast.unparse(node.value), _CONSTANT_MAX_CHARS
                )
                constants.append(f"{node.target.id}: {annotation} = {value_repr}")
            else:
                constants.append(f"{node.target.id}: {annotation}")
    return constants


def _extract_declarations(tree: ast.Module) -> list[str]:
    lines: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _is_public_top_level_name(node.name):
                lines.append(_format_function_signature(node))
        elif isinstance(node, ast.ClassDef) and _is_public_top_level_name(node.name):
            lines.append(_format_class_header(node))
            for item in node.body:
                if isinstance(
                    item, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and _is_public_method_name(item.name):
                    lines.append(f"    {_format_function_signature(item)}")
    return lines


def _resolve_input_path(raw_path: Path, resolved_root: Path) -> Path:
    candidate = raw_path if raw_path.is_absolute() else resolved_root / raw_path
    resolved = candidate.resolve()
    if not resolved.exists():
        raise ContextPackError(f"path does not exist: {raw_path}")
    if not resolved.is_relative_to(resolved_root):
        raise ContextPackError(f"path is outside repo_root: {raw_path}")
    return resolved


def _is_skipped_rel_path(rel_path: Path) -> bool:
    return any(part in _SKIP_DIRS for part in rel_path.parts)


def _collect_python_files(
    paths: Sequence[Path],
    resolved_root: Path,
) -> list[tuple[Path, Path]]:
    if not paths:
        raise ContextPackError("at least one path is required")

    collected: dict[str, tuple[Path, Path]] = {}
    for raw_path in paths:
        resolved = _resolve_input_path(raw_path, resolved_root)
        if resolved.is_file():
            rel = resolved.relative_to(resolved_root)
            if resolved.suffix == ".py" and not _is_skipped_rel_path(rel):
                collected[rel.as_posix()] = (resolved, rel)
            continue

        for file_path in sorted(resolved.rglob("*.py")):
            if not file_path.is_file():
                continue
            resolved_file = file_path.resolve()
            if not resolved_file.is_relative_to(resolved_root):
                continue
            rel = resolved_file.relative_to(resolved_root)
            if _is_skipped_rel_path(rel):
                continue
            collected[rel.as_posix()] = (resolved_file, rel)

    return [collected[key] for key in sorted(collected)]


def _render_directory_tree(rel_paths: Sequence[Path]) -> list[str]:
    if not rel_paths:
        return ["(empty)"]

    tree: dict[str, object] = {}
    for rel_path in rel_paths:
        cursor = tree
        parts = rel_path.parts
        for part in parts[:-1]:
            child = cursor.setdefault(part, {})
            if isinstance(child, dict):
                cursor = child
        cursor[parts[-1]] = None

    lines: list[str] = []

    def _walk(node: dict[str, object], depth: int) -> None:
        indent = "  " * depth
        dirs = sorted(key for key, val in node.items() if isinstance(val, dict))
        files = sorted(key for key, val in node.items() if val is None)
        for directory in dirs:
            lines.append(f"{indent}{directory}/")
            child = node[directory]
            if isinstance(child, dict):
                _walk(child, depth + 1)
        for filename in files:
            lines.append(f"{indent}{filename}")

    _walk(tree, 0)
    return lines


def _matching_tests(file_path: Path, resolved_root: Path) -> list[str]:
    pattern = f"tests/**/test_{file_path.stem}.py"
    matches: list[str] = []
    for candidate in sorted(resolved_root.glob(pattern)):
        resolved_candidate = candidate.resolve()
        if resolved_candidate.is_file() and resolved_candidate.is_relative_to(
            resolved_root
        ):
            matches.append(resolved_candidate.relative_to(resolved_root).as_posix())
    return matches


def _fence(text: str, language: str = "") -> str:
    fence = "```"
    while fence in text:
        fence += "`"
    return f"{fence}{language}\n{text.rstrip()}\n{fence}"


def _render_file_section(
    file_path: Path,
    rel_path: Path,
    resolved_root: Path,
) -> str:
    rel_posix = rel_path.as_posix()
    lines: list[str] = [f"### `{rel_posix}`"]

    tests = _matching_tests(file_path, resolved_root)
    if tests:
        lines.append(f"- Tests: {', '.join(f'`{path}`' for path in tests)}")
    else:
        lines.append("- Tests: (none)")

    try:
        source = file_path.read_text(encoding="utf-8")
        tree = _parse_module(source)
    except (OSError, UnicodeDecodeError, ContextPackError) as exc:
        lines.append(f"- Parse error: {exc}")
        return "\n".join(lines)

    docstring = ast.get_docstring(tree, clean=True)
    if docstring:
        lines.append(
            f"- Docstring: {_truncate_inline(docstring, _DOCSTRING_MAX_CHARS)}"
        )

    constants = _extract_public_constants(tree)
    declarations = _extract_declarations(tree)
    code_lines = [*constants, *declarations]
    if code_lines:
        lines.append("")
        lines.append(_fence("\n".join(code_lines), "python"))

    return "\n".join(lines)


def _truncation_notice(omitted: int, max_chars: int) -> str:
    return (
        f"\n... truncated: {omitted} file(s) omitted (max_chars={max_chars} limit).\n"
    )


def _trim_tree_to_budget(tree_lines: Sequence[str], budget: int) -> str:
    if budget <= 0 or not tree_lines:
        return ""
    kept: list[str] = []
    for idx, line in enumerate(tree_lines):
        remaining = len(tree_lines) - idx - 1
        suffix = f"\n... ({remaining + 1} more)" if remaining >= 0 else ""
        candidate = "\n".join([*kept, line]) if kept else line
        if len(_fence(candidate + suffix, "text")) <= budget:
            kept.append(line)
        else:
            omitted_lines = len(tree_lines) - len(kept)
            if kept:
                body = "\n".join(kept) + f"\n... ({omitted_lines} more)"
                rendered = _fence(body, "text")
                if len(rendered) <= budget:
                    return rendered
            break
    if not kept:
        fallback = _fence(f"... ({len(tree_lines)} entries)", "text")
        return fallback if len(fallback) <= budget else ""
    return _fence("\n".join(kept), "text")


def build_context_pack(
    paths: Sequence[Path],
    *,
    repo_root: Path,
    max_chars: int = 12_000,
) -> str:
    """Build a compact AST-level Markdown context pack bounded by ``max_chars``."""
    if max_chars <= 0:
        raise ContextPackError("max_chars must be positive")

    resolved_root = repo_root.resolve()
    if not resolved_root.exists() or not resolved_root.is_dir():
        raise ContextPackError(f"repo_root must be an existing directory: {repo_root}")

    files = _collect_python_files(paths, resolved_root)
    rel_paths = [rel for _, rel in files]
    tree_lines = _render_directory_tree(rel_paths)

    header_prefix = "# Context Pack\n\n## Directory Tree\n\n"
    files_heading = "\n\n## Files\n"
    full_tree = _fence("\n".join(tree_lines), "text")
    full_header = f"{header_prefix}{full_tree}{files_heading}"

    sections = [
        _render_file_section(file_path, rel_path, resolved_root)
        for file_path, rel_path in files
    ]

    if not sections:
        full_empty = f"{full_header}\n(no Python files)\n"
        if len(full_empty) <= max_chars:
            return full_empty
        return full_empty[:max_chars]

    full_body = "\n\n".join(sections)
    full_pack = f"{full_header}\n{full_body}\n"
    if len(full_pack) <= max_chars:
        return full_pack

    # Truncate strictly at file section boundaries so signatures are never dropped.
    max_notice = _truncation_notice(len(sections), max_chars)
    if len(full_header) + len(max_notice) > max_chars:
        tree_budget = (
            max_chars - len(header_prefix) - len(files_heading) - len(max_notice)
        )
        trimmed_tree = _trim_tree_to_budget(tree_lines, tree_budget)
        header = (
            f"{header_prefix}{trimmed_tree}{files_heading}"
            if trimmed_tree
            else f"{header_prefix.rstrip()}\n\n## Files\n"
        )
    else:
        header = full_header

    included: list[str] = []
    for idx, section in enumerate(sections):
        candidate_sections = [*included, section]
        omitted_after = len(sections) - (idx + 1)
        candidate_body = "\n\n".join(candidate_sections)
        candidate_notice = (
            _truncation_notice(omitted_after, max_chars) if omitted_after > 0 else ""
        )
        candidate = f"{header}\n{candidate_body}\n{candidate_notice}"
        if len(candidate) <= max_chars:
            included.append(section)
        else:
            break

    omitted = len(sections) - len(included)
    notice = _truncation_notice(omitted, max_chars)
    body = "\n" + "\n\n".join(included) + "\n" if included else ""
    result = f"{header}{body}{notice}"
    if len(result) > max_chars:
        return result[:max_chars]
    return result


__all__ = [
    "ContextPackError",
    "build_context_pack",
    "compare_public_signatures",
    "compare_sources",
    "public_signatures",
]
