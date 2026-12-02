from typing import Any

import pytest
import yaml

from spec_agent_harness.domain.spec import (
    SpecParseError,
    TaskSpec,
    normalize_repo_path,
    parse_task_spec,
)


def make_spec(
    *,
    drop: tuple[str, ...] = (),
    **overrides: Any,
) -> str:
    data: dict[str, Any] = {
        "task_id": "TASK-001",
        "title": "示例任务",
        "tier": 2,
        "base_commit": "a" * 40,
        "allowed_files": ["src/example/module.py", "tests/unit/test_module.py"],
        "forbidden_actions": ["no_new_dependencies"],
        "gate_commands": ["uv run ruff check ."],
        "max_mechanical_retries": 2,
        "gate_timeout_seconds": 300,
    }
    for key in drop:
        del data[key]
    data.update(overrides)
    frontmatter = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    return f"---\n{frontmatter}---\n\n# TASK-SPEC\n"


def test_valid_spec_parses_all_fields() -> None:
    spec = parse_task_spec(make_spec())

    assert isinstance(spec, TaskSpec)
    assert spec.task_id == "TASK-001"
    assert spec.title == "示例任务"
    assert spec.tier == 2
    assert spec.base_commit == "a" * 40
    assert spec.allowed_files == ["src/example/module.py", "tests/unit/test_module.py"]
    assert spec.forbidden_actions == ["no_new_dependencies"]
    assert spec.gate_commands == ["uv run ruff check ."]
    assert spec.max_mechanical_retries == 2
    assert spec.gate_timeout_seconds == 300


def test_defaults_are_applied() -> None:
    spec = parse_task_spec(
        make_spec(
            drop=(
                "forbidden_actions",
                "max_mechanical_retries",
                "gate_timeout_seconds",
            ),
        )
    )

    assert spec.forbidden_actions == []
    assert spec.max_mechanical_retries == 2
    assert spec.gate_timeout_seconds == 300


def test_missing_required_field_is_rejected() -> None:
    with pytest.raises(SpecParseError, match="task_id"):
        parse_task_spec(make_spec(drop=("task_id",)))


def test_invalid_tier_is_rejected() -> None:
    with pytest.raises(SpecParseError, match="tier"):
        parse_task_spec(make_spec(tier=4))


def test_empty_allowed_files_is_rejected() -> None:
    with pytest.raises(SpecParseError, match="allowed_files"):
        parse_task_spec(make_spec(allowed_files=[]))


def test_empty_gate_commands_is_rejected() -> None:
    with pytest.raises(SpecParseError, match="gate_commands"):
        parse_task_spec(make_spec(gate_commands=[]))


def test_blank_gate_command_is_rejected() -> None:
    with pytest.raises(SpecParseError, match="gate_commands"):
        parse_task_spec(make_spec(gate_commands=["   "]))


def test_malformed_yaml_is_rejected() -> None:
    raw = "---\ntask_id: [unclosed\n---\n"

    with pytest.raises(SpecParseError, match="YAML"):
        parse_task_spec(raw)


def test_missing_frontmatter_is_rejected() -> None:
    with pytest.raises(SpecParseError, match="frontmatter"):
        parse_task_spec("# just markdown\n")


def test_allowed_files_are_normalized() -> None:
    spec = parse_task_spec(
        make_spec(allowed_files=["./src/a.py", "src//b.py", "src\\c.py"])
    )

    assert spec.allowed_files == ["src/a.py", "src/b.py", "src/c.py"]


def test_absolute_path_is_rejected() -> None:
    with pytest.raises(SpecParseError, match="absolute"):
        parse_task_spec(make_spec(allowed_files=["/etc/passwd"]))


def test_parent_escape_is_rejected() -> None:
    with pytest.raises(SpecParseError, match="escapes"):
        parse_task_spec(make_spec(allowed_files=["../outside.py"]))


def test_normalize_repo_path_is_exposed_for_gate_reuse() -> None:
    assert normalize_repo_path("./src/../src/a.py") == "src/a.py"
