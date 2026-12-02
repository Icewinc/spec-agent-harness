import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from spec_agent_harness.cli.main import app


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.stdout


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Export Test")
    _git(repo, "config", "user.email", "export@example.invalid")
    (repo / "src").mkdir()
    (repo / "src" / "allowed.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".harness/\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "baseline")
    return repo


def _fixture(name: str) -> Path:
    return Path(__file__).resolve().parents[1] / "fixtures" / name


def _materialize_spec(repo: Path, tmp_path: Path, name: str) -> Path:
    base_sha = _git(repo, "rev-parse", "HEAD").strip()
    raw = _fixture(name).read_text(encoding="utf-8")
    path = tmp_path / name
    path.write_text(raw.replace("0" * 40, base_sha), encoding="utf-8")
    return path


def test_export_ui_bundles_green_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path)
    (repo / "src" / "allowed.py").write_text("VALUE = 2\n", encoding="utf-8")
    spec_path = _materialize_spec(repo, tmp_path, "valid_spec.md")
    monkeypatch.chdir(repo)

    check = CliRunner().invoke(app, ["check", str(spec_path)])
    assert check.exit_code == 0, check.output
    review = CliRunner().invoke(app, ["pack-review", str(spec_path)])
    assert review.exit_code == 0, review.output

    result = CliRunner().invoke(
        app,
        [
            "export-ui",
            "--output",
            "bundle.json",
            "--domain-tag",
            "stm32-smps-dvt",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "UI BUNDLE: bundle.json" in result.output
    bundle = json.loads((repo / "bundle.json").read_text(encoding="utf-8"))
    assert bundle["schema_version"] == "1.0"
    assert bundle["generated_at"]
    assert len(bundle["runs"]) == 1

    run = bundle["runs"][0]
    assert run["task_id"] == "TASK-VALID"
    assert run["domain_tag"] == "stm32-smps-dvt"
    assert run["scenario_title"] == "Valid fixture task"
    assert run["tier"] == 2
    assert run["final_state"] == "PHASE_4_REVIEW"
    assert run["last_attempt_passed"] is True
    assert run["allowed_files"] == ["src/allowed.py"]
    assert run["forbidden_actions"] == [
        "no_new_dependencies",
        "no_public_signature_change",
        "no_any_type_bypass",
    ]
    assert run["fuse_reason"] is None
    assert len(run["attempts"]) == 1
    assert run["attempts"][0]["status"] == "PASS"
    assert "TASK-VALID" in run["spec_raw"]
    assert "# Review Pack" in run["review_pack_md"]
    assert run["escalation_packet_md"] is None
    assert str(repo) not in json.dumps(bundle)


def test_export_ui_blocks_local_path_leak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path)
    base_sha = _git(repo, "rev-parse", "HEAD").strip()
    spec_path = tmp_path / "leak_spec.md"
    spec_path.write_text(
        "---\n"
        'task_id: "TASK-LEAK"\n'
        'title: "Leak /Users/stranger/private"\n'
        "tier: 1\n"
        f'base_commit: "{base_sha}"\n'
        "allowed_files:\n"
        '  - "src/allowed.py"\n'
        "gate_commands:\n"
        '  - "true"\n'
        "---\n"
        "\n"
        "# TASK-SPEC: Leak\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(repo)

    check = CliRunner().invoke(app, ["check", str(spec_path)])
    assert check.exit_code == 0, check.output

    result = CliRunner().invoke(app, ["export-ui", "--output", "bundle.json"])

    assert result.exit_code == 2, result.output
    assert "EXPORT ERROR" in result.output
    assert "local path" in result.output
    assert not (repo / "bundle.json").exists()
