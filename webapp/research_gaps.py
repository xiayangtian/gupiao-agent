"""Deterministic translation of verified evidence gaps into bounded repair candidates."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from financial_report_fetcher.rag.mcp_tools import (
    DISABLED_MCP_TOOL_NAMES,
    FALLBACK_MCP_TOOLS,
    is_realtime_quote_tool,
    is_web_search_tool,
)
from financial_report_fetcher.rag.web_search import normalize_search_query
from webapp.chat_models import VerificationReport
from webapp.research_models import ResearchGap, ResearchRun


# Only explicit, machine-stable evidence failures may trigger retrieval. Wording and
# presentation issues (e.g. undisclosed_conflict) are not evidence gaps by themselves.
_GAP_REASON_BY_ISSUE = {
    "unsupported_numeric_claim": (
        "unsupported_fact_claim", "取得可核验事实支持相关数值主张",
    ),
    "missing_period_evidence": (
        "missing_period_evidence", "取得期间与口径匹配的范围内证据",
    ),
    "missing_required_evidence": (
        "missing_required_evidence", "取得范围内必要证据",
    ),
}
_GAP_REASON_CODES = frozenset(value[0] for value in _GAP_REASON_BY_ISSUE.values())
_SOURCE_ORDER = ("local_pdf", "market_data", "web")
_MCP_TOOL_NAMES = frozenset(
    item["name"] for item in FALLBACK_MCP_TOOLS
    if isinstance(item, Mapping) and isinstance(item.get("name"), str)
) - DISABLED_MCP_TOOL_NAMES


def _authorized_source_kinds(run: ResearchRun) -> tuple[str, ...]:
    """Infer only source families already present in the validated frozen plan.

    ResearchPlanner validates every planned tool against the original ToolPolicy
    before persisting ResearchRun. Unknown or disabled tool names intentionally do
    not grant a source family here; the runtime handler rechecks ToolPolicy again.
    """
    scope = run.plan.scope
    allowed: set[str] = set()
    if scope.source_policy.local_pdf and (scope.report_ids or scope.mode == "whole_corpus"):
        allowed.add("local_pdf")
    for step in run.plan.steps:
        if step.kind not in {"retrieve", "tool"}:
            continue
        for tool in step.tools:
            if is_web_search_tool(tool) and scope.source_policy.web:
                allowed.add("web")
            elif ((is_realtime_quote_tool(tool) or tool in _MCP_TOOL_NAMES)
                  and scope.source_policy.market_data):
                allowed.add("market_data")
    return tuple(kind for kind in _SOURCE_ORDER if kind in allowed)


def _claim_ids_for_issue(run: ResearchRun, issue: Any) -> tuple[str, ...]:
    fact_ids = set(issue.fact_ids)
    artifact_ids = set(issue.artifact_ids)
    if not fact_ids and not artifact_ids:
        return ()
    claim_ids: list[str] = []
    for step_run in run.step_runs:
        analysis = step_run.analysis
        if analysis is None:
            continue
        for claim in analysis.claims:
            if fact_ids.intersection(claim.fact_ids) or artifact_ids.intersection(claim.artifact_ids):
                claim_ids.append(claim.id)
    return tuple(dict.fromkeys(claim_ids))


def _gap_id(reason_code: str, claim_ids: tuple[str, ...], references: tuple[str, ...], step_id: str = "") -> str:
    payload = json.dumps(
        [reason_code, claim_ids, references, step_id], ensure_ascii=False, separators=(",", ":"),
    )
    return "gap_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _make_gap(
    *, reason_code: str, acceptance: str, source_kinds: tuple[str, ...],
    claim_ids: tuple[str, ...] = (), references: tuple[str, ...] = (), step_id: str = "",
) -> ResearchGap | None:
    if not source_kinds:
        return None
    return ResearchGap(
        id=_gap_id(reason_code, claim_ids, references, step_id),
        claim_ids=claim_ids,
        reason_code=reason_code,
        required=True,
        allowed_source_kinds=source_kinds,
        acceptance=(acceptance,),
        status="open",
    )


def _acceptance_gaps(run: ResearchRun, source_kinds: tuple[str, ...]) -> tuple[ResearchGap, ...]:
    gaps: list[ResearchGap] = []
    for step_run in run.step_runs:
        if step_run.status != "completed" or not isinstance(step_run.verification, Mapping):
            continue
        step = next((item for item in run.plan.steps if item.id == step_run.step_id), None)
        if step is None:
            continue
        unmet = step_run.verification.get("unsatisfied_acceptance", ())
        if not isinstance(unmet, (tuple, list)):
            continue
        for item in unmet:
            # This extension is written by server-side deterministic verifiers only.
            # Exact plan criterion matching prevents free-form summaries becoming authority.
            if not isinstance(item, Mapping) or set(item) != {"criterion", "reason_code"}:
                continue
            criterion, reason_code = item.get("criterion"), item.get("reason_code")
            if (not isinstance(criterion, str) or criterion not in step.acceptance
                    or not isinstance(reason_code, str) or reason_code not in _GAP_REASON_CODES):
                continue
            gap = _make_gap(
                reason_code=reason_code,
                acceptance=criterion,
                source_kinds=source_kinds,
                step_id=step.id,
            )
            if gap is not None:
                gaps.append(gap)
    return tuple(gaps)


def build_gap_request(run: ResearchRun, gap: ResearchGap, source_kind: str) -> str:
    """Build the same bounded, normalized retrieval query used by the resolver."""
    if not isinstance(run, ResearchRun) or not isinstance(gap, ResearchGap):
        raise ValueError("run and gap must be typed research records")
    if source_kind not in gap.allowed_source_kinds:
        raise ValueError("source kind is not authorized for this gap")
    identities = "、".join(
        part for company in run.plan.scope.companies for part in (company.name, company.code)
    )
    return normalize_search_query(" ".join((identities, run.plan.objective, *gap.acceptance)))


def identify_research_gaps(run: ResearchRun, verification: VerificationReport) -> tuple[ResearchGap, ...]:
    """Build repair candidates only from explicit known verification codes.

    Conflicts, scope violations, presentation warnings and unknown codes do not
    trigger another source call. They require disclosure, stop, or manual review.
    """
    if not isinstance(run, ResearchRun):
        raise ValueError("run must be a ResearchRun")
    if not isinstance(verification, VerificationReport):
        raise ValueError("verification must be a VerificationReport")
    if verification.status == "passed":
        return ()
    source_kinds = _authorized_source_kinds(run)
    if not source_kinds:
        return ()

    supported_ids = set(verification.supported_fact_ids)
    gaps: dict[str, ResearchGap] = {}
    for issue in verification.issues:
        mapped = _GAP_REASON_BY_ISSUE.get(issue.code)
        if mapped is None:
            continue
        if issue.fact_ids and set(issue.fact_ids).issubset(supported_ids):
            continue
        reason_code, acceptance = mapped
        claim_ids = _claim_ids_for_issue(run, issue)
        references = tuple(sorted(set(issue.fact_ids).union(issue.artifact_ids)))
        gap = _make_gap(
            reason_code=reason_code,
            acceptance=acceptance,
            source_kinds=source_kinds,
            claim_ids=claim_ids,
            references=references,
        )
        if gap is not None:
            gaps[gap.id] = gap

    for gap in _acceptance_gaps(run, source_kinds):
        gaps[gap.id] = gap
    return tuple(gaps[key] for key in sorted(gaps))
