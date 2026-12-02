import json
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_DIR = REPO_ROOT / "examples" / "stm32-smps-dvt"
BUILD_SCRIPT = REPO_ROOT / "scripts" / "build_demo_bundle.py"


def test_stm32_example_regression_runs_independently() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/test_dvt_regression.py", "-q"],
        cwd=EXAMPLE_DIR,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )

    assert result.returncode == 0, result.stdout + result.stderr


def test_build_demo_bundle_is_reproducible_and_clean(tmp_path: Path) -> None:
    output = tmp_path / "demo_bundle.json"
    result = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--output", str(output)],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    serialized = output.read_text(encoding="utf-8")
    for pattern in (r"/Users/", r"/home/", r"[A-Za-z]:[\\/]Users[\\/]"):
        assert re.search(pattern, serialized) is None, pattern

    bundle = json.loads(serialized)
    assert bundle["schema_version"] == "1.0"
    runs = {run["task_id"]: run for run in bundle["runs"]}
    assert set(runs) == {"SMPS-DVT-FUSE", "SMPS-DVT-HEAL", "ENG-SLICE-PASS"}

    fuse = runs["SMPS-DVT-FUSE"]
    assert fuse["domain_tag"] == "stm32-smps-dvt"
    assert fuse["final_state"] == "FUSE_BLOWN"
    assert fuse["attempts"][0]["scope_violations"] == ["engine/dvt_evaluator.py"]
    assert fuse["escalation_packet_md"]
    assert fuse["review_pack_md"] is None

    heal = runs["SMPS-DVT-HEAL"]
    assert heal["final_state"] == "PHASE_4_REVIEW"
    assert [attempt["status"] for attempt in heal["attempts"]] == ["FAIL", "PASS"]
    assert heal["review_pack_md"]
    assert heal["escalation_packet_md"] is None

    eng = runs["ENG-SLICE-PASS"]
    assert eng["domain_tag"] == "software-engineering"
    assert eng["final_state"] == "PHASE_4_REVIEW"
    assert len(eng["attempts"]) == 1
    assert eng["review_pack_md"]
