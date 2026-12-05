"""Run the live LLM 3D adversarial evaluation against an OpenAI-compatible gateway.

Manual script only — never invoked by default ``pytest`` runs so CI remains
zero-network. Requires ``RD_GATE_LLM_MODE=openai_compatible`` along with
``RD_GATE_LLM_BASE_URL``, ``RD_GATE_LLM_API_KEY``, ``RD_GATE_MODEL_FAST``, and
``RD_GATE_MODEL_STRONG`` in the environment.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from services.rd_gate.evals.live import run_live_evaluation
from services.rd_gate.llm.router import (
    OPENAI_MODE,
    ModelRouter,
    load_settings,
)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run live LLM 3D evaluation (Guardrail vs bare Baseline).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional cap on cases per suite (e.g. --limit 2 for smoke).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional output path for the full JSON evaluation report.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Validate live router settings, execute 3D eval, and print summary."""
    args = _parse_args(argv)
    if args.limit is not None and args.limit <= 0:
        print("Error: --limit must be a positive integer.", file=sys.stderr)
        return 2

    settings = load_settings()
    if settings.mode != OPENAI_MODE:
        print(
            "Error: RD_GATE_LLM_MODE must be set to 'openai_compatible' "
            f"(got {settings.mode!r}).",
            file=sys.stderr,
        )
        return 2

    try:
        router = ModelRouter(settings)
    except ValueError as exc:
        print(f"Error: invalid router configuration ({exc}).", file=sys.stderr)
        return 2

    report = run_live_evaluation(
        router,
        run_date=date.today().isoformat(),
        limit=args.limit,
    )

    print(report.to_markdown())
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            report.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
        print(f"\nJSON report saved to: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
