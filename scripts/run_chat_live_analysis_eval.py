#!/usr/bin/env python3
"""Run the opt-in live chat analysis evaluation under a hard request budget.

Without ``--allow-live`` this command performs a read-only preflight: it loads
the versioned case whitelist, validates the non-production profile, reports
whether allowlisted credentials are present, and exits without importing the
chat server, reading credentials or making any outbound request.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
from datetime import datetime, timezone

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from webapp.chat_live_analysis_eval import (  # noqa: E402
    LiveBudgetLedger,
    LiveEvalRefused,
    build_preflight,
    failure_category,
    load_live_suite,
    render_markdown,
    run_suite,
    write_json,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the whitelisted live chat analysis evaluation under a request budget.",
    )
    parser.add_argument("--cases", required=True, help="Repository versioned live case whitelist.")
    parser.add_argument("--account-profile", required=True, help="Must be exactly 'non-production'.")
    parser.add_argument("--allow-live", action="store_true", help="Acknowledge authorized provider spend.")
    parser.add_argument("--output", help="Destination JSON report path.")
    parser.add_argument("--markdown", help="Optional Markdown report path.")
    parser.add_argument("--max-source-attempts", type=int, default=20)
    parser.add_argument("--max-answer-model-attempts", type=int, default=10)
    return parser


def _live_provider_factory(ledger: LiveBudgetLedger):
    """Build real providers lazily, only inside an authorized live run.

    Credentials and endpoints come exclusively from the allowlisted environment;
    config.yaml is never consulted, so a missing key fails closed.
    """
    import os as _os

    from financial_report_fetcher import ai_client as ai_module
    from financial_report_fetcher.market import market_data_mcp, tencent_quote
    from financial_report_fetcher.rag.deepseek_search import DeepSeekWebSearch
    from financial_report_fetcher.rag.web_search import TavilyWebSearch
    from webapp.chat_live_analysis_eval import LiveEvalRefused, wrap_live_providers

    def factory(current: LiveBudgetLedger):
        api_key = str(_os.environ.get("AI_API_KEY") or "").strip()
        if not api_key:
            raise LiveEvalRefused("live_provider_missing")
        ai = ai_module.AIClient(
            base_url=str(_os.environ.get("AI_BASE_URL") or ai_module.DEFAULT_BASE_URL),
            api_key=api_key,
            default_model=str(_os.environ.get("AI_MODEL") or ai_module.DEFAULT_MODEL),
        )
        return wrap_live_providers(
            ledger=current,
            ai_client=ai,
            tencent_quote=tencent_quote,
            market_data_mcp=market_data_mcp,
            web_search_classes=(TavilyWebSearch, DeepSeekWebSearch),
        )

    return factory


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        suite = load_live_suite(args.cases)
        ledger = LiveBudgetLedger(
            max_source_attempts=args.max_source_attempts,
            max_answer_model_attempts=args.max_answer_model_attempts,
        )
        preflight = build_preflight(
            suite=suite,
            ledger=ledger,
            account_profile=args.account_profile,
            allow_live=args.allow_live,
        )
    except LiveEvalRefused as exc:
        print(json.dumps({"executed": False, "refused": exc.code}), file=sys.stderr)
        return 2

    if not args.allow_live:
        print(json.dumps({**preflight, "reason": "preflight_only"}, ensure_ascii=False, sort_keys=True))
        return 0

    generated_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    with tempfile.TemporaryDirectory(prefix="chat-live-eval-") as directory:
        report = run_suite(
            suite=suite,
            workspace_root=Path(directory),
            ledger=ledger,
            provider_factory=_live_provider_factory(ledger),
            generated_at=generated_at,
        )
    if args.markdown:
        Path(args.markdown).write_text(render_markdown(report), encoding="utf-8")
    if args.output:
        write_json(args.output, report)
    print(json.dumps(report["totals"], ensure_ascii=False, sort_keys=True))
    failures = [row["failure"] for row in report["results"] if row["failure"]]
    if failures:
        print(json.dumps({"failures": failures}, ensure_ascii=False, sort_keys=True), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - thin CLI wrapper
    raise SystemExit(main())
