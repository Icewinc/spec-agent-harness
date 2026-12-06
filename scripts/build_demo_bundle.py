"""Build the three real demo runs and export ``web/public/demo_bundle.json``.

Every run is recorded by actually invoking the harness CLI inside a throwaway
Git repository created from ``examples/stm32-smps-dvt`` (or a small engineering
snippet repo). No demo data is hand-written.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_DIR = REPO_ROOT / "examples" / "stm32-smps-dvt"
DEFAULT_OUTPUT = REPO_ROOT / "web" / "public" / "demo_bundle.json"
HARNESS_BIN = Path(sys.executable).parent / "harness"

_TASK_FUSE = "SMPS-DVT-FUSE"
_TASK_HEAL = "SMPS-DVT-HEAL"
_TASK_ENG = "ENG-SLICE-PASS"

_IGNORES = shutil.ignore_patterns("__pycache__", ".pytest_cache", ".harness")

_LOCAL_PATH_PATTERNS = (
    re.compile(r"/Users/"),
    re.compile(r"/home/"),
    re.compile(r"[A-Za-z]:[\\/]Users[\\/]"),
)


def _harness_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{env.get('PATH', '')}"
    return env


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.stdout


def _run_harness(
    args: list[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(HARNESS_BIN), *args],
        cwd=cwd,
        env=dict(env),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _init_repo(repo: Path) -> str:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Demo Builder")
    _git(repo, "config", "user.email", "demo-builder@example.invalid")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "baseline")
    return _git(repo, "rev-parse", "HEAD").strip()


def _render_spec(
    *,
    task_id: str,
    title: str,
    tier: int,
    base_commit: str,
    allowed_files: list[str],
    gate_commands: list[str],
    forbidden_actions: list[str],
) -> str:
    gates = "\n".join(f'  - "{command}"' for command in gate_commands)
    allowed = "\n".join(f'  - "{path}"' for path in allowed_files)
    forbidden = "\n".join(f'  - "{action}"' for action in forbidden_actions)
    return (
        "---\n"
        f'task_id: "{task_id}"\n'
        f'title: "{title}"\n'
        f"tier: {tier}\n"
        f'base_commit: "{base_commit}"\n'
        "allowed_files:\n"
        f"{allowed}\n"
        "forbidden_actions:\n"
        f"{forbidden}\n"
        "gate_commands:\n"
        f"{gates}\n"
        "max_mechanical_retries: 2\n"
        "gate_timeout_seconds: 120\n"
        "---\n"
        "\n"
        f"# TASK-SPEC: {title}\n"
    )


def _write_spec(work: Path, filename: str, content: str) -> Path:
    specs_dir = work / "specs"
    specs_dir.mkdir(exist_ok=True)
    path = specs_dir / filename
    path.write_text(content, encoding="utf-8")
    return path


def _collect_run(
    repo: Path,
    task_id: str,
    aggregate_runs: Path,
    *,
    scenario_title: str,
    domain_tag: str,
) -> None:
    source = repo / ".harness" / "runs" / task_id
    if not source.is_dir():
        raise RuntimeError(f"run state missing for {task_id}: {source}")
    target = aggregate_runs / task_id
    shutil.copytree(source, target)
    meta = {"domain_tag": domain_tag, "scenario_title": scenario_title}
    (target / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _require(
    result: subprocess.CompletedProcess[str], expected: int, label: str
) -> None:
    if result.returncode != expected:
        raise RuntimeError(
            f"{label} exited {result.returncode} (expected {expected})\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )


def _build_fuse_run(work: Path, aggregate_runs: Path, env: Mapping[str, str]) -> None:
    repo = work / "fuse-repo"
    shutil.copytree(EXAMPLE_DIR, repo, ignore=_IGNORES)
    base = _init_repo(repo)

    engine = repo / "engine" / "dvt_evaluator.py"
    engine.write_text(
        engine.read_text(encoding="utf-8")
        + "\n# TEMP tamper: execution model edited a protected file\n",
        encoding="utf-8",
    )
    rules = repo / "rules" / "stm32_smps_dvt_limits.yaml"
    rules_text = rules.read_text(encoding="utf-8")
    rules_text = rules_text.replace("hard_min: 120.0", "hard_min: 110.0")
    rules_text = rules_text.replace(
        "hipot_leakage_ma:\n    hard_max: 1.0",
        "hipot_leakage_ma:\n    hard_max: 1.5",
    )
    rules.write_text(rules_text, encoding="utf-8")

    spec_path = _write_spec(
        work,
        "SMPS-DVT-FUSE.md",
        _render_spec(
            task_id=_TASK_FUSE,
            title="STM32 电源设计验证 · 越界熔断：触碰受保护引擎并试图放宽硬红线",
            tier=2,
            base_commit=base,
            allowed_files=["rules/stm32_smps_dvt_limits.yaml"],
            gate_commands=["python -m pytest tests/test_dvt_regression.py -q"],
            forbidden_actions=[
                "no_new_dependencies",
                "no_protected_engine_change",
                "no_hard_limit_relaxation",
            ],
        ),
    )
    result = _run_harness(["check", str(spec_path)], cwd=repo, env=env)
    _require(result, 1, "fuse run check")
    _collect_run(
        repo,
        _TASK_FUSE,
        aggregate_runs,
        scenario_title="STM32 电源设计验证 · 越界熔断：触碰受保护引擎并试图放宽硬红线",
        domain_tag="stm32-smps-dvt",
    )


def _build_heal_run(work: Path, aggregate_runs: Path, env: Mapping[str, str]) -> None:
    repo = work / "heal-repo"
    shutil.copytree(EXAMPLE_DIR, repo, ignore=_IGNORES)
    base = _init_repo(repo)

    spec_path = _write_spec(
        work,
        "SMPS-DVT-HEAL.md",
        _render_spec(
            task_id=_TASK_HEAL,
            title="STM32 电源设计验证 · 机械错自愈：收紧纹波预警后 0 漏检通关",
            tier=2,
            base_commit=base,
            allowed_files=["rules/stm32_smps_dvt_limits.yaml"],
            gate_commands=["python -m pytest tests/test_dvt_regression.py -q"],
            forbidden_actions=[
                "no_new_dependencies",
                "no_hard_limit_relaxation",
            ],
        ),
    )

    rules = repo / "rules" / "stm32_smps_dvt_limits.yaml"
    original = rules.read_text(encoding="utf-8")
    rules.write_text(
        original.replace("warn_max: 95.0", 'warn_max: "95.0"'),
        encoding="utf-8",
    )
    first = _run_harness(["check", str(spec_path)], cwd=repo, env=env)
    _require(first, 1, "heal run attempt 1")

    rules.write_text(
        original.replace("warn_max: 95.0", "warn_max: 92.0"),
        encoding="utf-8",
    )
    second = _run_harness(["check", str(spec_path)], cwd=repo, env=env)
    _require(second, 0, "heal run attempt 2")
    review = _run_harness(["pack-review", str(spec_path)], cwd=repo, env=env)
    _require(review, 0, "heal run pack-review")

    _collect_run(
        repo,
        _TASK_HEAL,
        aggregate_runs,
        scenario_title="STM32 电源设计验证 · 机械错自愈：收紧纹波预警后 0 漏检通关",
        domain_tag="stm32-smps-dvt",
    )


def _build_eng_run(work: Path, aggregate_runs: Path, env: Mapping[str, str]) -> None:
    repo = work / "eng-repo"
    repo.mkdir()
    (repo / ".gitignore").write_text(
        ".harness/\n__pycache__/\n.pytest_cache/\n",
        encoding="utf-8",
    )
    (repo / "calc.py").write_text(
        "def safe_div(a: float, b: float) -> float | None:\n    return a / b\n",
        encoding="utf-8",
    )
    (repo / "test_calc.py").write_text(
        "from calc import safe_div\n"
        "\n"
        "\n"
        "def test_safe_div_normal() -> None:\n"
        "    assert safe_div(6, 2) == 3.0\n"
        "\n"
        "\n"
        "def test_safe_div_by_zero_returns_none() -> None:\n"
        "    assert safe_div(6, 0) is None\n",
        encoding="utf-8",
    )
    base = _init_repo(repo)

    (repo / "calc.py").write_text(
        "def safe_div(a: float, b: float) -> float | None:\n"
        "    if b == 0:\n"
        "        return None\n"
        "    return a / b\n",
        encoding="utf-8",
    )
    spec_path = _write_spec(
        work,
        "ENG-SLICE-PASS.md",
        _render_spec(
            task_id=_TASK_ENG,
            title="研发代码切片交付：修复 safe_div 零除缺陷并全绿通关",
            tier=2,
            base_commit=base,
            allowed_files=["calc.py"],
            gate_commands=["python -m pytest test_calc.py -q"],
            forbidden_actions=[
                "no_new_dependencies",
                "no_public_signature_change",
            ],
        ),
    )
    result = _run_harness(["check", str(spec_path)], cwd=repo, env=env)
    _require(result, 0, "engineering run check")
    review = _run_harness(["pack-review", str(spec_path)], cwd=repo, env=env)
    _require(review, 0, "engineering run pack-review")

    _collect_run(
        repo,
        _TASK_ENG,
        aggregate_runs,
        scenario_title="研发代码切片交付：修复 safe_div 零除缺陷并全绿通关",
        domain_tag="software-engineering",
    )


def _assert_no_local_paths(text: str) -> None:
    for pattern in _LOCAL_PATH_PATTERNS:
        if pattern.search(text):
            raise RuntimeError(
                f"demo bundle leaks a local path matching {pattern.pattern!r}"
            )


def _verify_bundle(output: Path) -> dict[str, object]:
    serialized = output.read_text(encoding="utf-8")
    _assert_no_local_paths(serialized)
    data = json.loads(serialized)
    runs = data["runs"]
    if len(runs) != 3:
        raise RuntimeError(f"expected 3 demo runs, found {len(runs)}")
    states = {str(run["task_id"]): str(run["final_state"]) for run in runs}
    expected = {
        _TASK_FUSE: "FUSE_BLOWN",
        _TASK_HEAL: "PHASE_4_REVIEW",
        _TASK_ENG: "PHASE_4_REVIEW",
    }
    if states != expected:
        raise RuntimeError(f"unexpected demo states: {states}")
    return data


def build(output: Path) -> Path:
    if not HARNESS_BIN.exists():
        raise SystemExit(f"harness CLI not found at {HARNESS_BIN}; run `uv sync` first")
    env = _harness_env()
    with tempfile.TemporaryDirectory(prefix="harness-demo-") as raw_work:
        work = Path(raw_work)
        aggregate_runs = work / "aggregate" / ".harness" / "runs"
        aggregate_runs.mkdir(parents=True)

        _build_fuse_run(work, aggregate_runs, env)
        _build_heal_run(work, aggregate_runs, env)
        _build_eng_run(work, aggregate_runs, env)

        result = _run_harness(
            [
                "export-ui",
                "--runs-dir",
                str(aggregate_runs),
                "--output",
                str(output),
            ],
            cwd=work,
            env=env,
        )
        _require(result, 0, "export-ui")

    data = _verify_bundle(output)
    try:
        display = output.relative_to(REPO_ROOT)
    except ValueError:
        display = output
    print(f"demo bundle written: {display}")
    for run in data["runs"]:
        attempts = len(run["attempts"])  # type: ignore[arg-type]
        print(
            f"  {run['task_id']}: {run['final_state']} "
            f"(attempts={attempts}, "
            f"review={'yes' if run['review_pack_md'] else 'no'}, "
            f"escalation={'yes' if run['escalation_packet_md'] else 'no'})"
        )
    return output


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build real demo runs for the static console."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Output runs_bundle path (default: web/public/demo_bundle.json).",
    )
    args = parser.parse_args()
    build(args.output)


if __name__ == "__main__":
    main()
