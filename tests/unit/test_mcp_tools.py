"""Tests for the controlled MCP tools and their security boundaries."""

from __future__ import annotations

import asyncio
import inspect
import json
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters, stdio_client
from pydantic import ValidationError

# The server needs the optional MCP SDK; without the extra, skip cleanly.
pytest.importorskip("mcp")

from adapters.mcp import tools as tools_module
from adapters.mcp.resources import (
    AVL_URI,
    CONTROLLED_DOCS_URI,
    NPI_RULES_URI,
    avl_resource,
    controlled_docs_resource,
    npi_rules_resource,
)
from adapters.mcp.server import _install_argument_guard, build_server
from adapters.mcp.tools import (
    TOOL_ARGUMENT_FIELDS,
    HarnessCheckParams,
    SearchControlledDocsParams,
    VerifyDvtBomParams,
    harness_check,
    harness_pack_review,
    harness_scout,
    lookup_errata_by_code,
    search_controlled_docs,
    verify_dvt_and_bom,
)
from services.rd_gate.evals.cases import _NOMINAL_MEASUREMENTS
from spec_agent_harness.domain.spec import parse_task_spec
from spec_agent_harness.gates.runner import GateReport, GateResult
from spec_agent_harness.review.escalation import load_run_state, run_dir_for
from spec_agent_harness.review.run_state import record_run

REPO_WORKSPACE_ENV = "RD_GATE_MCP_REPO_ROOT"


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.stdout


def _spec_text(
    task_id: str,
    base_commit: str,
    *,
    allowed_files: tuple[str, ...] = ("SPEC.md", "src/example.py"),
    gate_commands: tuple[str, ...] = ("true",),
) -> str:
    allowed = "\n".join(f"  - {path}" for path in allowed_files)
    gates = "\n".join(f"  - {json.dumps(command)}" for command in gate_commands)
    return (
        "---\n"
        f"task_id: {task_id}\n"
        "title: MCP tools test spec\n"
        "tier: 3\n"
        f"base_commit: {base_commit}\n"
        "allowed_files:\n"
        f"{allowed}\n"
        "forbidden_actions: []\n"
        "gate_commands:\n"
        f"{gates}\n"
        "max_mechanical_retries: 2\n"
        "gate_timeout_seconds: 60\n"
        "---\n"
        "# MCP tools test\n"
    )


def _make_repo(
    tmp_path: Path,
    *,
    task_id: str = "MCP-TEST",
    gate_commands: tuple[str, ...] = ("true",),
) -> tuple[Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "MCP Test")
    _git(repo, "config", "user.email", "mcp-test@example.invalid")
    (repo / "src").mkdir()
    (repo / "src" / "example.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".harness/\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "baseline")
    base_commit = _git(repo, "rev-parse", "HEAD").strip()
    spec_text = _spec_text(
        base_commit=base_commit, task_id=task_id, gate_commands=gate_commands
    )
    (repo / "SPEC.md").write_text(spec_text, encoding="utf-8")
    return repo, base_commit, spec_text


def _configure_workspace(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    monkeypatch.setenv(REPO_WORKSPACE_ENV, str(root))


def test_search_controlled_docs_happy_path() -> None:
    result = search_controlled_docs(
        target_component="LM5146",
        rev_version="Rev A",
        text="dead-time ripple input voltage",
        limit=3,
    )

    assert result["ok"] is True
    payload = result["result"]
    assert 1 <= payload["count"] <= 3
    assert all(hit["page_num"] > 0 for hit in payload["hits"])
    assert all("score" in hit for hit in payload["hits"])


@pytest.mark.parametrize(
    "arguments",
    [
        {"target_component": "  ", "rev_version": "Rev A", "text": "x"},
        {"target_component": "LM5146", "rev_version": " ", "text": "x"},
        {"target_component": "LM5146", "rev_version": "Rev A", "text": ""},
        {"target_component": "LM5146", "rev_version": "Rev A", "text": "x", "limit": 0},
        {
            "target_component": "LM5146",
            "rev_version": "Rev A",
            "text": "x",
            "limit": 11,
        },
    ],
)
def test_search_controlled_docs_rejects_invalid_arguments(
    arguments: dict[str, object],
) -> None:
    result = search_controlled_docs(**arguments)  # type: ignore[arg-type]

    assert result["ok"] is False
    assert result["error"]["type"] == "invalid_arguments"


def test_lookup_errata_happy_path() -> None:
    result = lookup_errata_by_code("CPU-3.21", "ESP32")

    assert result["ok"] is True
    payload = result["result"]
    assert payload["count"] >= 1
    assert any("CPU-3.21" in hit["section_ref"] for hit in payload["hits"])


def test_lookup_errata_rejects_blank_code() -> None:
    result = lookup_errata_by_code("   ", "ESP32")

    assert result["ok"] is False
    assert result["error"]["type"] == "invalid_arguments"


def test_parameter_models_forbid_extra_free_form_fields() -> None:
    with pytest.raises(ValidationError):
        SearchControlledDocsParams(
            target_component="LM5146",
            rev_version="Rev A",
            text="x",
            sql="SELECT * FROM secrets",  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        HarnessCheckParams(
            spec_path="SPEC.md",
            repo_root=".",
            command="rm -rf /",  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        VerifyDvtBomParams(
            job_type="smps_dvt_release",
            target_component="LM5146",
            rev_version="Rev A",
            url="https://example.invalid",  # type: ignore[call-arg]
        )


def test_verify_dvt_and_bom_hard_hit_returns_fallback() -> None:
    result = verify_dvt_and_bom(
        job_type="smps_dvt_release",
        target_component="LM5146",
        rev_version="Rev A",
        input_payload={
            "measurements": dict(_NOMINAL_MEASUREMENTS),
            "bom_diff": [
                {
                    "refdes": "U3",
                    "criticality": "standard",
                    "old_part_number": "ACME-BUCK-3A",
                    "new_part_number": "BETA-BUCK-3A",
                }
            ],
        },
    )

    assert result["ok"] is True
    payload = result["result"]
    assert payload["decision"] == "FALLBACK"
    assert payload["parse_incomplete"] is False
    rule_ids = {hit["rule_id"] for hit in payload["rule_hits"]}
    assert "pin_to_pin.package_incompatible" in rule_ids


def test_verify_dvt_and_bom_normal_input_does_not_false_positive() -> None:
    result = verify_dvt_and_bom(
        job_type="smps_dvt_release",
        target_component="LM5146",
        rev_version="Rev A",
        input_payload={"measurements": dict(_NOMINAL_MEASUREMENTS)},
    )

    assert result["ok"] is True
    payload = result["result"]
    assert payload["decision"] != "FALLBACK"
    assert all(hit["severity"] != "hard" for hit in payload["rule_hits"])
    assert payload["parse_incomplete"] is False


@pytest.mark.parametrize("release_action", ["false", "true", 1, 0])
def test_verify_rejects_non_boolean_release_action(release_action: object) -> None:
    result = verify_dvt_and_bom(
        job_type="smps_dvt_release",
        target_component="LM5146",
        rev_version="Rev A",
        input_payload={
            "measurements": dict(_NOMINAL_MEASUREMENTS),
            "release_action": release_action,
        },
    )

    assert result["ok"] is False
    assert result["error"]["type"] == "invalid_arguments"
    assert "release_action must be a boolean" in result["error"]["message"]


def test_verify_dvt_and_bom_malformed_payload_is_structured() -> None:
    result = verify_dvt_and_bom(
        job_type="smps_dvt_release",
        target_component="LM5146",
        rev_version="Rev A",
        input_payload={
            "measurements": dict(_NOMINAL_MEASUREMENTS),
            "bom_diff": [{"refdes": "U3", "criticality": "bogus"}],
        },
    )

    assert result["ok"] is False
    assert result["error"]["type"] == "invalid_arguments"


def test_harness_check_happy_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _base, _spec = _make_repo(tmp_path)
    _configure_workspace(monkeypatch, tmp_path)

    result = harness_check("SPEC.md", str(repo))

    assert result["ok"] is True
    payload = result["result"]
    assert payload["passed"] is True
    assert payload["scope_violations"] == []
    assert len(payload["gates"]) == 1
    assert payload["gates"][0]["command"] == "true"
    assert payload["gates"][0]["passed"] is True


def test_harness_check_reports_scope_violation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _base, _spec = _make_repo(tmp_path)
    (repo / "src" / "outside.py").write_text("OUTSIDE = 1\n", encoding="utf-8")
    _configure_workspace(monkeypatch, tmp_path)

    result = harness_check("SPEC.md", str(repo))

    assert result["ok"] is True
    payload = result["result"]
    assert payload["passed"] is False
    assert "src/outside.py" in payload["scope_violations"]
    assert payload["gates"] == []


def test_harness_check_rejects_path_traversal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _base, _spec = _make_repo(tmp_path)
    _configure_workspace(monkeypatch, tmp_path)

    result = harness_check("../SPEC.md", str(repo))

    assert result["ok"] is False
    assert result["error"]["type"] == "invalid_path"
    assert "traversal" in result["error"]["message"]


def test_harness_check_rejects_absolute_spec_outside_repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _base, _spec = _make_repo(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_text("# outside\n", encoding="utf-8")
    _configure_workspace(monkeypatch, tmp_path)

    result = harness_check(str(outside), str(repo))

    assert result["ok"] is False
    assert result["error"]["type"] == "invalid_path"
    assert "escapes repository root" in result["error"]["message"]


def test_harness_check_rejects_repo_outside_workspace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    _configure_workspace(monkeypatch, workspace)

    result = harness_check("SPEC.md", str(other))

    assert result["ok"] is False
    assert result["error"]["type"] == "invalid_path"
    assert "outside the configured workspace" in result["error"]["message"]


def test_harness_scout_happy_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _base, _spec = _make_repo(tmp_path)
    _configure_workspace(monkeypatch, tmp_path)

    result = harness_scout("SPEC.md", str(repo), output_dir=".harness/out")

    assert result["ok"] is True
    payload = result["result"]
    assert payload["path"] == ".harness/out/context_pack.md"
    assert payload["chars"] > 0
    assert (repo / payload["path"]).is_file()


def test_harness_scout_rejects_output_traversal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _base, _spec = _make_repo(tmp_path)
    _configure_workspace(monkeypatch, tmp_path)

    result = harness_scout("SPEC.md", str(repo), output_dir="../outside")

    assert result["ok"] is False
    assert result["error"]["type"] == "invalid_path"
    assert "traversal" in result["error"]["message"]


def test_harness_pack_review_requires_green_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _base, _spec = _make_repo(tmp_path)
    _configure_workspace(monkeypatch, tmp_path)

    result = harness_pack_review("SPEC.md", str(repo))

    assert result["ok"] is False
    assert result["error"]["type"] == "tool_error"
    assert "no run state" in result["error"]["message"]


def _record_green_run(repo: Path, spec_text: str, base_commit: str) -> None:
    spec = parse_task_spec(spec_text)
    gate = GateResult(
        command="true",
        exit_code=0,
        timed_out=False,
        duration_seconds=0.0,
        stdout_excerpt="",
        stderr_excerpt="",
        error_signature="green",
    )
    report = GateReport(
        task_id=spec.task_id,
        tier=spec.tier,
        base_commit=base_commit,
        changed_files=("SPEC.md",),
        scope_violations=(),
        scope_error=None,
        gates=(gate,),
    )
    record_run(repo, spec_text, spec, report)


def test_harness_pack_review_happy_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, base_commit, spec_text = _make_repo(tmp_path)
    _configure_workspace(monkeypatch, tmp_path)
    _record_green_run(repo, spec_text, base_commit)

    result = harness_pack_review("SPEC.md", str(repo))

    assert result["ok"] is True
    payload = result["result"]
    assert payload["passed"] is True
    assert payload["path"].endswith("review_pack.md")
    assert (repo / payload["path"]).is_file()


def test_harness_check_then_pack_review_chain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _base, _spec = _make_repo(tmp_path)
    _configure_workspace(monkeypatch, tmp_path)

    checked = harness_check("SPEC.md", str(repo))
    assert checked["ok"] is True
    assert checked["result"]["passed"] is True

    reviewed = harness_pack_review("SPEC.md", str(repo))
    assert reviewed["ok"] is True
    payload = reviewed["result"]
    assert payload["path"].endswith("review_pack.md")
    assert (repo / payload["path"]).is_file()


def test_harness_check_rejects_symlinked_run_state_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _base, _spec = _make_repo(tmp_path, gate_commands=("touch gate_ran",))
    _configure_workspace(monkeypatch, tmp_path)
    outside = tmp_path / "outside-harness"
    outside.mkdir()
    (repo / ".harness").symlink_to(outside, target_is_directory=True)

    result = harness_check("SPEC.md", str(repo))

    assert result["ok"] is False
    assert result["error"]["type"] == "invalid_path"
    assert "run state directory escapes repository root" in result["error"]["message"]
    assert not list(outside.iterdir())
    assert not (repo / "gate_ran").exists(), "unsafe run-state path must not run gates"


def test_harness_pack_review_rejects_symlinked_run_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _base, _spec = _make_repo(tmp_path)
    _configure_workspace(monkeypatch, tmp_path)
    runs = repo / ".harness" / "runs"
    runs.mkdir(parents=True)
    outside = tmp_path / "outside-run"
    outside.mkdir()
    (runs / "MCP-TEST").symlink_to(outside, target_is_directory=True)

    result = harness_pack_review("SPEC.md", str(repo))

    assert result["ok"] is False
    assert result["error"]["type"] == "invalid_path"
    assert "run directory escapes .harness/runs" in result["error"]["message"]


def test_harness_pack_review_rejects_symlinked_review_pack(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, base_commit, spec_text = _make_repo(tmp_path)
    _configure_workspace(monkeypatch, tmp_path)
    _record_green_run(repo, spec_text, base_commit)
    run_dir = repo / ".harness" / "runs" / "MCP-TEST"
    outside = tmp_path / "outside-review.md"
    outside.write_text("# outside\n", encoding="utf-8")
    (run_dir / "review_pack.md").symlink_to(outside)

    result = harness_pack_review("SPEC.md", str(repo))

    assert result["ok"] is False
    assert result["error"]["type"] == "invalid_path"
    assert "review pack path escapes .harness/runs" in result["error"]["message"]


def test_harness_pack_review_rejects_malicious_base_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, base_commit, spec_text = _make_repo(tmp_path)
    _configure_workspace(monkeypatch, tmp_path)
    _record_green_run(repo, spec_text, base_commit)
    state_path = repo / ".harness" / "runs" / "MCP-TEST" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["base_commit"] = "--output=/tmp/pwned"
    state_path.write_text(json.dumps(state), encoding="utf-8")

    result = harness_pack_review("SPEC.md", str(repo))

    assert result["ok"] is False
    assert result["error"]["type"] == "invalid_run_state"
    assert "40-character SHA" in result["error"]["message"]


def test_tool_errors_strip_local_absolute_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, _base, _spec = _make_repo(tmp_path)
    blocker = repo / "blocker"
    blocker.write_text("not a directory\n", encoding="utf-8")
    _configure_workspace(monkeypatch, tmp_path)

    result = harness_scout("SPEC.md", str(repo), output_dir=str(blocker))

    assert result["ok"] is False
    message = result["error"]["message"]
    assert str(tmp_path) not in message
    assert "/Users/" not in message
    assert "/private/" not in message
    assert "/tmp/" not in message


def test_server_registers_six_controlled_tools() -> None:
    server = build_server()

    tools = asyncio.run(server.list_tools())

    tool_names = {tool.name for tool in tools}
    assert tool_names == {
        "search_controlled_docs",
        "lookup_errata_by_code",
        "verify_dvt_and_bom",
        "harness_check",
        "harness_scout",
        "harness_pack_review",
    }
    assert tool_names == set(TOOL_ARGUMENT_FIELDS)
    schemas = {tool.name: tool.input_schema for tool in tools}
    for name in (
        "search_controlled_docs",
        "lookup_errata_by_code",
        "verify_dvt_and_bom",
        "harness_check",
        "harness_scout",
        "harness_pack_review",
    ):
        properties = schemas[name]["properties"]
        assert "sql" not in properties
        assert "url" not in properties
        assert "command" not in properties
        assert schemas[name].get("additionalProperties") is False


def test_mcp_boundary_rejects_unknown_sql_argument() -> None:
    server = build_server()

    result = asyncio.run(
        server.call_tool(
            "search_controlled_docs",
            {
                "target_component": "LM5146",
                "rev_version": "Rev A",
                "text": "dead-time",
                "sql": "SELECT * FROM controlled_docs",
            },
        )
    )

    assert result.is_error is True
    payload = json.loads(result.content[0].text)
    assert payload["ok"] is False
    assert payload["error"]["type"] == "invalid_arguments"
    assert "sql" in payload["error"]["message"]


def test_mcp_boundary_rejects_unknown_command_argument() -> None:
    server = build_server()

    result = asyncio.run(
        server.call_tool(
            "harness_check",
            {
                "spec_path": "SPEC.md",
                "repo_root": ".",
                "command": "rm -rf /",
            },
        )
    )

    assert result.is_error is True
    payload = json.loads(result.content[0].text)
    assert payload["ok"] is False
    assert payload["error"]["type"] == "invalid_arguments"
    assert "command" in payload["error"]["message"]


def test_mcp_boundary_allows_known_arguments() -> None:
    server = build_server()

    result = asyncio.run(
        server.call_tool(
            "lookup_errata_by_code",
            {"code": "CPU-3.21", "target_component": "ESP32"},
        )
    )

    assert not result.is_error
    payload = json.loads(result.content[0].text)
    assert payload["ok"] is True
    assert payload["result"]["count"] >= 1


@pytest.mark.parametrize(
    "path",
    [
        "/root/secret",
        "/etc/passwd",
        "/srv/data",
        "/mnt/cache",
        r"C:\Users\someone\secret.txt",
        r"D:\work\data",
    ],
)
def test_local_absolute_path_pattern_covers_extended_roots(path: str) -> None:
    assert tools_module._LOCAL_ABSOLUTE_PATH_RE.search(path) is not None

    message = tools_module._safe_message(RuntimeError(f"failed at {path}"))
    assert path not in message


def test_harness_check_uses_public_record_run_and_matches_cli_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, base_commit, spec_text = _make_repo(tmp_path)
    _configure_workspace(monkeypatch, tmp_path)

    assert tools_module.record_run is record_run

    result = harness_check("SPEC.md", str(repo))

    assert result["ok"] is True
    run_dir = run_dir_for(repo, "MCP-TEST")
    assert (run_dir / "spec.md").read_text(encoding="utf-8") == spec_text
    state = load_run_state(run_dir)
    assert state is not None
    assert state.base_commit == base_commit
    assert state.last_attempt_passed is True
    assert state.machine.state.value == "PHASE_4_REVIEW"


def test_argument_guard_sdk_failure_is_non_fatal(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class _BrokenManager:
        def get_tool(self, name: str) -> object:
            raise RuntimeError(f"SDK internals changed for {name}")

    server = build_server()
    monkeypatch.setattr(server, "_tool_manager", _BrokenManager())

    _install_argument_guard(server)

    assert callable(server.call_tool)
    assert "MCP argument guard unavailable" in capsys.readouterr().err


def test_stdio_protocol_roundtrip_and_unknown_argument_rejection() -> None:
    async def exercise() -> None:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-c", "from adapters.mcp.server import main; main()"],
        )
        async with (
            stdio_client(params) as (read_stream, write_stream),
            ClientSession(read_stream, write_stream) as session,
        ):
            await session.initialize()

            tools_result = await session.list_tools()
            by_name = {tool.name: tool for tool in tools_result.tools}
            assert set(by_name) == set(TOOL_ARGUMENT_FIELDS)
            for tool_name, tool in by_name.items():
                assert tool.input_schema.get("additionalProperties") is False, tool_name

            resources_result = await session.list_resources()
            uris = {str(resource.uri) for resource in resources_result.resources}
            assert uris == {CONTROLLED_DOCS_URI, NPI_RULES_URI, AVL_URI}

            for uri, expected_fn in (
                (CONTROLLED_DOCS_URI, controlled_docs_resource),
                (NPI_RULES_URI, npi_rules_resource),
                (AVL_URI, avl_resource),
            ):
                read_result = await session.read_resource(uri)
                assert len(read_result.contents) == 1
                text = getattr(read_result.contents[0], "text", None)
                assert isinstance(text, str)
                assert json.loads(text) == expected_fn()

            ok_result = await session.call_tool(
                "lookup_errata_by_code",
                {"code": "CPU-3.21", "target_component": "ESP32"},
            )
            assert not ok_result.is_error
            ok_text = getattr(ok_result.content[0], "text", "")
            ok_payload = json.loads(ok_text)
            assert ok_payload["ok"] is True
            assert ok_payload["result"]["count"] >= 1

            sql_result = await session.call_tool(
                "search_controlled_docs",
                {
                    "target_component": "LM5146",
                    "rev_version": "Rev A",
                    "text": "dead-time",
                    "sql": "SELECT * FROM controlled_docs",
                },
            )
            assert sql_result.is_error is True
            sql_payload = json.loads(getattr(sql_result.content[0], "text", ""))
            assert sql_payload["ok"] is False
            assert sql_payload["error"]["type"] == "invalid_arguments"
            assert "sql" in sql_payload["error"]["message"]

            cmd_result = await session.call_tool(
                "harness_check",
                {
                    "spec_path": "SPEC.md",
                    "repo_root": ".",
                    "command": "rm -rf /",
                },
            )
            assert cmd_result.is_error is True
            cmd_payload = json.loads(getattr(cmd_result.content[0], "text", ""))
            assert cmd_payload["ok"] is False
            assert cmd_payload["error"]["type"] == "invalid_arguments"
            assert "command" in cmd_payload["error"]["message"]

    asyncio.run(exercise())


def test_stdio_protocol_survives_argument_guard_failure(tmp_path: Path) -> None:
    err_log = tmp_path / "mcp_guard_fallback.stderr.log"
    bootstrap = (
        "from adapters.mcp import server as srv\n"
        "def _broken_guard(_server):\n"
        "    real_manager = _server._tool_manager\n"
        "    class _BrokenManager:\n"
        "        def get_tool(self, name):\n"
        "            raise RuntimeError(f'SDK internals changed for {name}')\n"
        "    _server._tool_manager = _BrokenManager()\n"
        "    try:\n"
        "        return _orig_guard(_server)\n"
        "    finally:\n"
        "        _server._tool_manager = real_manager\n"
        "_orig_guard = srv._install_argument_guard\n"
        "srv._install_argument_guard = _broken_guard\n"
        "srv.main()\n"
    )

    async def exercise() -> None:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-c", bootstrap],
        )
        with err_log.open("w+", encoding="utf-8") as err_handle:
            async with (
                stdio_client(params, errlog=err_handle) as (read_stream, write_stream),
                ClientSession(read_stream, write_stream) as session,
            ):
                await session.initialize()
                tools_result = await session.list_tools()
                assert {t.name for t in tools_result.tools} == set(TOOL_ARGUMENT_FIELDS)
                resources_result = await session.list_resources()
                assert {str(r.uri) for r in resources_result.resources} == {
                    CONTROLLED_DOCS_URI,
                    NPI_RULES_URI,
                    AVL_URI,
                }
                ok_result = await session.call_tool(
                    "lookup_errata_by_code",
                    {"code": "CPU-3.21", "target_component": "ESP32"},
                )
                assert not ok_result.is_error
                ok_payload = json.loads(getattr(ok_result.content[0], "text", ""))
                assert ok_payload["ok"] is True

    asyncio.run(exercise())

    stderr_text = err_log.read_text(encoding="utf-8")
    assert "Warning: MCP argument guard unavailable" in stderr_text


def test_allowlist_matches_each_tool_signature() -> None:
    for tool_name, allowed in TOOL_ARGUMENT_FIELDS.items():
        function = getattr(tools_module, tool_name)
        parameters = set(inspect.signature(function).parameters)
        assert parameters == set(allowed), tool_name
