import json
from pathlib import Path

import pytest

from spec_agent_harness.domain.state_machine import TaskStateMachine
from spec_agent_harness.review.escalation import (
    AttemptRecord,
    RunState,
    sanitize_text,
    save_run_state,
)
from spec_agent_harness.review.ui_export import (
    ExportError,
    _infer_repo_root,
    build_runs_bundle,
    write_runs_bundle,
)

SHA = "a" * 40


def _spec_markdown(
    task_id: str,
    title: str,
    allowed: list[str],
    forbidden: list[str] | None = None,
) -> str:
    lines = [
        "---",
        f'task_id: "{task_id}"',
        f'title: "{title}"',
        "tier: 2",
        f'base_commit: "{SHA}"',
        "allowed_files:",
        *[f'  - "{path}"' for path in allowed],
        "gate_commands:",
        '  - "true"',
    ]
    if forbidden:
        lines.append("forbidden_actions:")
        lines.extend(f'  - "{item}"' for item in forbidden)
    lines.extend(["---", "", f"# TASK-SPEC: {task_id}", ""])
    return "\n".join(lines)


def _save_state(run_dir: Path, task_id: str, *, passed: bool = True) -> None:
    machine = TaskStateMachine(tier=2)
    machine.start_scout()
    machine.scout_succeeded()
    machine.freeze_spec(approved=True)
    machine.start_execution()
    if passed:
        machine.execution_succeeded()
    attempt = AttemptRecord(
        number=1,
        status="PASS" if passed else "FAIL",
        changed_files=("rules/example.yaml",),
        scope_violations=(),
        scope_error=None,
        failure_signature=None,
        gates=(),
    )
    state = RunState(
        task_id=task_id,
        tier=2,
        base_commit=SHA,
        machine=machine,
        attempts=[attempt],
        last_attempt_passed=passed,
    )
    save_run_state(run_dir, state)


def _make_run(
    runs_root: Path,
    task_id: str,
    *,
    spec_raw: str | None = None,
    meta: dict[str, str] | None = None,
    review_pack: str | None = None,
    escalation_packet: str | None = None,
    include_state: bool = True,
) -> Path:
    run_dir = runs_root / task_id
    run_dir.mkdir(parents=True)
    if include_state:
        _save_state(run_dir, task_id)
    if spec_raw is not None:
        (run_dir / "spec.md").write_text(spec_raw, encoding="utf-8")
    if meta is not None:
        (run_dir / "meta.json").write_text(
            json.dumps(meta),
            encoding="utf-8",
        )
    if review_pack is not None:
        (run_dir / "review_pack.md").write_text(review_pack, encoding="utf-8")
    if escalation_packet is not None:
        (run_dir / "escalation_packet.md").write_text(
            escalation_packet,
            encoding="utf-8",
        )
    return run_dir


def test_build_bundle_exports_sorted_runs_with_packs(tmp_path: Path) -> None:
    runs_root = tmp_path / "repo" / ".harness" / "runs"
    _make_run(
        runs_root,
        "TASK-B",
        spec_raw=_spec_markdown(
            "TASK-B",
            "Beta task",
            ["rules/b.yaml"],
            ["no_new_dependencies"],
        ),
        meta={
            "domain_tag": "stm32-smps-dvt",
            "scenario_title": "STM32 电源 DVT",
        },
        review_pack="# Review Pack\n",
    )
    _make_run(
        runs_root,
        "TASK-A",
        spec_raw=_spec_markdown("TASK-A", "Alpha task", ["rules/a.yaml"]),
        escalation_packet="# Escalation\n",
    )

    bundle = build_runs_bundle(
        runs_root,
        generated_at="2026-12-02T00:00:00+00:00",
    )

    assert bundle["schema_version"] == "1.0"
    assert bundle["generated_at"] == "2026-12-02T00:00:00+00:00"
    runs = bundle["runs"]
    assert isinstance(runs, list)
    assert [run["task_id"] for run in runs] == ["TASK-A", "TASK-B"]

    alpha, beta = runs
    assert alpha["domain_tag"] == "software-engineering"
    assert alpha["scenario_title"] == "Alpha task"
    assert alpha["allowed_files"] == ["rules/a.yaml"]
    assert alpha["forbidden_actions"] == []
    assert alpha["final_state"] == "PHASE_4_REVIEW"
    assert alpha["last_attempt_passed"] is True
    assert alpha["fuse_reason"] is None
    assert alpha["review_pack_md"] is None
    assert alpha["escalation_packet_md"] == "# Escalation\n"

    assert beta["domain_tag"] == "stm32-smps-dvt"
    assert beta["scenario_title"] == "STM32 电源 DVT"
    assert beta["allowed_files"] == ["rules/b.yaml"]
    assert beta["forbidden_actions"] == ["no_new_dependencies"]
    assert beta["review_pack_md"] == "# Review Pack\n"
    assert beta["escalation_packet_md"] is None
    assert len(beta["attempts"]) == 1


def test_build_bundle_tolerates_missing_optional_artifacts(tmp_path: Path) -> None:
    runs_root = tmp_path / "repo" / ".harness" / "runs"
    _make_run(runs_root, "TASK-MIN")

    bundle = build_runs_bundle(runs_root)
    runs = bundle["runs"]

    assert isinstance(runs, list)
    assert len(runs) == 1
    run = runs[0]
    assert run["task_id"] == "TASK-MIN"
    assert run["scenario_title"] == "TASK-MIN"
    assert run["spec_raw"] == ""
    assert run["allowed_files"] == []
    assert run["forbidden_actions"] == []
    assert run["review_pack_md"] is None
    assert run["escalation_packet_md"] is None


def test_build_bundle_skips_directories_without_state(tmp_path: Path) -> None:
    runs_root = tmp_path / "repo" / ".harness" / "runs"
    _make_run(runs_root, "TASK-OK", spec_raw=_spec_markdown("TASK-OK", "Ok", ["a.py"]))
    _make_run(runs_root, "TASK-EMPTY", include_state=False)

    bundle = build_runs_bundle(runs_root)
    runs = bundle["runs"]

    assert isinstance(runs, list)
    assert [run["task_id"] for run in runs] == ["TASK-OK"]


def test_build_bundle_returns_empty_for_missing_runs_dir(tmp_path: Path) -> None:
    bundle = build_runs_bundle(tmp_path / "missing")

    assert bundle["runs"] == []


def test_infer_repo_root_for_canonical_layout(tmp_path: Path) -> None:
    runs_root = tmp_path / ".harness" / "runs"
    runs_root.mkdir(parents=True)

    assert _infer_repo_root(runs_root) == tmp_path.resolve()


def test_infer_repo_root_falls_back_to_cwd_for_custom_layout(
    tmp_path: Path,
) -> None:
    runs_root = tmp_path / "plain" / "runs"
    runs_root.mkdir(parents=True)

    assert _infer_repo_root(runs_root) == Path.cwd()


def test_infer_repo_root_never_returns_filesystem_root() -> None:
    assert _infer_repo_root(Path("/.harness/runs")) == Path.cwd()


def test_sanitize_text_ignores_filesystem_root() -> None:
    assert sanitize_text("/a/b", Path("/")) == "/a/b"


def test_build_bundle_rejects_private_var_folders(tmp_path: Path) -> None:
    runs_root = tmp_path / "repo" / ".harness" / "runs"
    _make_run(
        runs_root,
        "TASK-PRIVATE",
        spec_raw=_spec_markdown(
            "TASK-PRIVATE",
            "Leak /private/var/folders/evil/secret",
            ["a.py"],
        ),
    )

    with pytest.raises(ExportError, match="local path"):
        build_runs_bundle(runs_root)


def test_build_bundle_rejects_corrupt_state(tmp_path: Path) -> None:
    runs_root = tmp_path / "repo" / ".harness" / "runs"
    run_dir = runs_root / "TASK-BAD"
    run_dir.mkdir(parents=True)
    (run_dir / "state.json").write_text("{not json", encoding="utf-8")

    with pytest.raises(ExportError, match="cannot load run state"):
        build_runs_bundle(runs_root)


def test_build_bundle_rejects_local_paths(tmp_path: Path) -> None:
    runs_root = tmp_path / "repo" / ".harness" / "runs"
    _make_run(
        runs_root,
        "TASK-LEAK",
        spec_raw=_spec_markdown(
            "TASK-LEAK",
            "Leak /Users/stranger/secret into the bundle",
            ["a.py"],
        ),
    )

    with pytest.raises(ExportError, match="local path"):
        build_runs_bundle(runs_root)


def test_write_runs_bundle_sanitizes_repo_paths(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    runs_root = repo / ".harness" / "runs"
    spec_raw = _spec_markdown("TASK-SAN", "Sanitized", ["a.py"])
    spec_raw += f"\n参考路径：{repo}/rules/a.py\n"
    _make_run(runs_root, "TASK-SAN", spec_raw=spec_raw)
    output = tmp_path / "out" / "runs_bundle.json"

    written = write_runs_bundle(runs_root, output)

    assert written == output
    serialized = output.read_text(encoding="utf-8")
    assert str(repo) not in serialized
    assert "<REPO>" in serialized
    assert "rules/a.py" in serialized
    data = json.loads(serialized)
    assert data["schema_version"] == "1.0"
    assert data["runs"][0]["task_id"] == "TASK-SAN"
