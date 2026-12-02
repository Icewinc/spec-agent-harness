# AGENTS.md

Instructions for any coding Agent working in `spec-agent-harness`.

## 1. Cold-Start Reading Order

Before editing any file, read in this order:
1. `docs/specs/00-constitution.md` — frozen architecture rules, purity boundaries, and hard red lines.
2. Active slice roadmap:
   - `docs/specs/02-roadmap-and-tasks.md` (Phase 1–3, Slice 01–08)
   - `docs/specs/03-v04-console-and-stm32-demo.md` (v0.4 Console & STM32 SMPS DVT Demo, Slice 09–12)
3. `.harness/NOTES.md` (if present locally; gitignored) — current handoff status, confirmed rulings, and local environment notes.
4. `git log -n 5 --oneline` and `git status` — verify exact repo state before starting.

## 2. Hard Red Lines

- **One slice at a time**: Execute strictly within the current slice's allowed file list. Do not refactor unrelated files or sneak in out-of-scope features.
- **Domain purity**: `src/spec_agent_harness/domain/` must stay zero-IO (no file I/O, subprocess, env, or network calls).
- **Open-source & privacy hygiene**: Never commit `.harness/` or `.venv/`, never hardcode local absolute paths (`/Users/`, `/home/`, `C:\Users\`), credentials, or personal data in code, tests, fixtures, or demo bundles.
- **Git hygiene**: Never modify global Git config. Integration tests using temporary Git repos must set repo-level `user.name` and `user.email` only.
- **No guessing on spec gaps**: If a requirement or interface is ambiguous, stop and append the question to `.harness/NOTES.md` instead of silently changing contracts.

## 3. Mandatory Verification Gates

Run and pass all applicable gates before committing a slice:

```bash
# Python core (Slices 01–10)
uv run ruff check .
uv run ruff format --check .
uv run mypy --strict src
uv run pytest

# Static console (once web/ exists, Slices 11–12)
cd web && npx tsc --noEmit && npm run build
```

Finish each slice with one focused commit and confirm `git status` is clean with `.harness/` ignored.
