# AGENTS.md

Instructions for any coding Agent working in `spec-agent-harness`.

## 1. Cold-Start Reading Order

Before editing any file, read in this order:
1. `docs/specs/00-constitution.md` — frozen architecture rules (Core vs Platform isolation), purity boundaries, and hard red lines.
2. Active slice roadmap:
   - `docs/specs/02-roadmap-and-tasks.md` (Core Phase 1–3, Slice 01–08)
   - `docs/specs/03-v04-console-and-stm32-demo.md` (v0.4 Static Console & STM32 SMPS DVT Demo, Slice 09–12)
   - `docs/specs/04-v10-rd-gate-platform.md` (v1.0 Switching Power & ESP32 R&D Diagnosis & Release Gate Platform, Slice 13–17)
3. `.harness/NOTES.md` (if present locally; gitignored) — current handoff status, confirmed rulings, and local environment notes.
4. `git log -n 5 --oneline` and `git status` — verify exact repo state before starting.

## 2. Hard Red Lines

- **One slice at a time**: Execute strictly within the current slice's allowed file list. Do not refactor unrelated files or sneak in out-of-scope features.
- **Core vs Platform isolation**: `src/spec_agent_harness/` (Core) must remain zero-DB and zero-FastAPI; `services/rd_gate/` (Platform) may depend on Core, never the reverse.
- **Domain purity**: `src/spec_agent_harness/domain/` and `services/rd_gate/domain/` must stay zero-IO (no file I/O, subprocess, env, DB, or network calls).
- **Open-source & privacy hygiene**: Never commit `.harness/`, `.env`, or `.venv/`, never hardcode local absolute paths (`/Users/`, `/home/`, `C:\Users\`), credentials, or personal data in code, tests, fixtures, or demo bundles.
- **Git hygiene**: Never modify global Git config. Integration tests using temporary Git repos must set repo-level `user.name` and `user.email` only.
- **No guessing on spec gaps**: If a requirement or interface is ambiguous, stop and append the question to `.harness/NOTES.md` instead of silently changing contracts.

## 3. Mandatory Verification Gates

Run and pass all applicable gates before committing a slice:

```bash
# Python Core + Platform + MCP adapter
uv sync --extra platform --extra mcp
uv run ruff check .
uv run ruff format --check .
uv run mypy --strict src services adapters
uv run pytest

# Optional: real PostgreSQL smoke tests (skipped when unset)
RD_GATE_TEST_DATABASE_URL=postgresql://127.0.0.1:5432/rd_gate_test uv run pytest tests/unit/test_rd_gate_schema.py

# Static / dual-mode console (`web/`)
cd web && npx tsc --noEmit && npm run build
```

Local database setup: `bash scripts/dev_up.sh` (auto-detects Postgres.app/Homebrew or Docker Compose). Stop it with `bash scripts/dev_down.sh`.

Finish each slice with one focused commit and confirm `git status` is clean with `.harness/` and `.env` ignored.

## 4. Subagent Delegation

When delegating an atomic slice to a subagent (e.g., AntiGravity, Claude Code, Codex, or Cursor):
- Pass a self-contained slice brief (target slice spec, `allowed_files`, acceptance commands, and red lines) rather than dumping unrelated conversation history.
- Keep slices strictly serial (one active slice at a time) and run `harness check` plus `git status` / `git diff` verification before committing.
