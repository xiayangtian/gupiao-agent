"""Per-answer source execution contract: authorization, budgets and deduplication."""

from __future__ import annotations

from contextlib import contextmanager

import copy
import json
import re
from dataclasses import dataclass, field, replace
from datetime import date
from threading import Lock
from types import MappingProxyType
from typing import Any, Callable, Mapping

from webapp.chat_models import EvidenceArtifact, Fact, Scope, ToolArtifact


_REQUEST_CONTEXT_FIELDS = frozenset({
    "symbol", "code", "trade_date", "start_date", "end_date", "period",
})
_REQUEST_CONTEXT_VALUE = re.compile(r"^[A-Za-z0-9._,-]{1,80}$")


def market_request_context(call: "SourceCall") -> dict[str, str]:
    """Expose only bounded server-request identity fields for market evidence checks."""
    if not isinstance(call, SourceCall) or call.category != "market":
        return {}
    context: dict[str, str] = {}
    for key in _REQUEST_CONTEXT_FIELDS:
        value = call.arguments.get(key)
        if not isinstance(value, str) or not _REQUEST_CONTEXT_VALUE.fullmatch(value):
            continue
        if key in {"trade_date", "start_date", "end_date"}:
            try:
                date.fromisoformat(value)
            except ValueError:
                continue
        context[key] = value
    return context


@dataclass(frozen=True)
class SourceCall:
    provider: str
    operation: str
    category: str  # market / web / local
    arguments: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.category not in {"market", "web", "local"}:
            raise ValueError("category must be market, web, or local")
        if not isinstance(self.provider, str) or not self.provider.strip():
            raise ValueError("provider must not be empty")
        if not isinstance(self.operation, str) or not self.operation.strip():
            raise ValueError("operation must not be empty")
        if not isinstance(self.arguments, Mapping):
            raise ValueError("arguments must be a mapping")
        object.__setattr__(self, "arguments", copy.deepcopy(dict(self.arguments)))


@dataclass(frozen=True)
class SourceCoverage:
    returned_rows: int | None = None
    limit: int | None = None
    total_rows: int | None = None
    query_window: str | None = None
    data_window: str | None = None

    def __post_init__(self) -> None:
        for name in ("returned_rows", "limit", "total_rows"):
            value = getattr(self, name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
                raise ValueError(f"{name} must be a non-negative integer or null")
        for name in ("query_window", "data_window"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or len(value) > 120):
                raise ValueError(f"{name} must be a bounded string or null")

    def summary(self) -> str:
        parts = []
        if self.returned_rows is not None:
            parts.append(f"返回 {self.returned_rows} 条")
        if self.limit is not None:
            parts.append(f"请求上限 {self.limit} 条")
        if self.total_rows is not None:
            parts.append(f"来源总量 {self.total_rows} 条")
        elif self.limit is not None:
            if self.returned_rows is not None and self.returned_rows >= self.limit:
                parts.append("已达到返回上限，总量未知")
            else:
                parts.append("来源总量未知")
        if self.query_window is not None:
            parts.append(f"来源查询期 {self.query_window}")
        if self.data_window is not None:
            parts.append(f"实际数据期 {self.data_window}")
        return "；".join(parts)[:500]


@dataclass(frozen=True)
class SourceResult:
    call_id: str
    provider: str
    operation: str
    category: str
    status: str
    content: str = ""
    as_of: str = ""
    fetched_at: str = ""
    error_code: str = ""
    payload: Mapping[str, Any] | tuple[Mapping[str, Any], ...] | None = None
    retrieval_hits: tuple[Mapping[str, Any], ...] = ()
    facts: tuple[Fact, ...] = ()
    artifacts: tuple[EvidenceArtifact, ...] = ()
    tool_artifacts: tuple[ToolArtifact, ...] = ()
    coverage: SourceCoverage = SourceCoverage()
    arguments_summary: str = ""
    request_context: Mapping[str, str] = field(default_factory=dict, compare=False, hash=False)

    def __post_init__(self) -> None:
        if self.status not in {"success", "partial", "failed", "unavailable"}:
            raise ValueError("unsupported source status")
        if self.category not in {"market", "web", "local"}:
            raise ValueError("unsupported source category")
        if not isinstance(self.coverage, SourceCoverage):
            raise ValueError("coverage must be SourceCoverage")
        if not all(isinstance(value, str) for value in (
            self.content, self.as_of, self.fetched_at, self.error_code, self.arguments_summary,
        )):
            raise ValueError("source text fields must be strings")
        if not isinstance(self.request_context, Mapping) or any(
            not isinstance(key, str) or key not in _REQUEST_CONTEXT_FIELDS
            or not isinstance(value, str) or not _REQUEST_CONTEXT_VALUE.fullmatch(value)
            for key, value in self.request_context.items()
        ):
            raise ValueError("request_context must contain only bounded market identity strings")
        object.__setattr__(self, "request_context", MappingProxyType(dict(self.request_context)))
        object.__setattr__(self, "payload", copy.deepcopy(self.payload))
        object.__setattr__(self, "retrieval_hits", tuple(copy.deepcopy(self.retrieval_hits)))
        object.__setattr__(self, "facts", tuple(self.facts))
        object.__setattr__(self, "artifacts", tuple(self.artifacts))
        object.__setattr__(self, "tool_artifacts", tuple(self.tool_artifacts))


@dataclass(frozen=True)
class AnswerContext:
    sources: tuple[SourceResult, ...] = ()
    retrieval_hits: tuple[Mapping[str, Any], ...] = ()
    required_missing: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "sources", tuple(self.sources))
        object.__setattr__(self, "retrieval_hits", tuple(copy.deepcopy(self.retrieval_hits)))


class CallBudget:
    """Thread-safe application-call counter. Local retrieval is not an external call."""

    def __init__(self, total: int, market: int, web: int, *,
                 initial_usage: Mapping[str, int] | None = None) -> None:
        for name, value in (("total", total), ("market", market), ("web", web)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} budget must be a non-negative integer")
        self._limits = {"total": total, "market": market, "web": web}
        usage = dict(initial_usage or {})
        if set(usage) - {"total", "market", "web"}:
            raise ValueError("initial_usage contains an unknown counter")
        for name in ("total", "market", "web"):
            value = usage.get(name, 0)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"initial {name} usage must be a non-negative integer")
        if usage.get("market", 0) + usage.get("web", 0) > usage.get("total", 0):
            raise ValueError("initial category usage cannot exceed total")
        # Values above today's configured limits mean the original run has already
        # exhausted its allowance; preserve them so resume cannot reopen capacity.
        self._used = {name: usage.get(name, 0) for name in ("total", "market", "web")}
        self._lock = Lock()

    def reserve(self, category: str) -> bool:
        if category == "local":
            return True
        if category not in {"market", "web"}:
            raise ValueError("unknown budget category")
        with self._lock:
            if (self._used["total"] >= self._limits["total"] or
                    self._used[category] >= self._limits[category]):
                return False
            self._used["total"] += 1
            self._used[category] += 1
            return True

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return dict(self._used)

    def limits(self) -> dict[str, int]:
        return dict(self._limits)

    def sync_usage(self, usage: Mapping[str, int]) -> None:
        """Restore durable source attempts without reopening already spent budget."""
        if set(usage) - {"total", "market", "web"}:
            raise ValueError("usage contains an unknown counter")
        with self._lock:
            for name in ("total", "market", "web"):
                value = usage.get(name, 0)
                if type(value) is not int or value < 0:
                    raise ValueError("usage counters must be non-negative integers")
                self._used[name] = max(self._used[name], value)


class SourceRuntime:
    """One answer's frozen scope, authorization gate, attempt budget, and result cache."""

    def __init__(self, scope: Scope, budget: CallBudget, authorize: Callable[[SourceCall], bool], *, control: Any = None,
                 ledger: Any = None, run_id: str = "") -> None:
        if not isinstance(scope, Scope):
            raise ValueError("scope must be a Scope")
        if not isinstance(budget, CallBudget):
            raise ValueError("budget must be a CallBudget")
        if not callable(authorize):
            raise ValueError("authorize must be callable")
        self.scope = scope
        self.budget = budget
        self.authorize = authorize
        self.control = control
        self.ledger = ledger
        self.run_id = run_id
        if ledger is not None:
            if not all(callable(getattr(ledger, name, None)) for name in ("claim", "complete", "usage")):
                raise ValueError("ledger must implement claim, complete and usage")
            if not isinstance(run_id, str) or not run_id.strip() or len(run_id) > 128:
                raise ValueError("a bounded run_id is required with a source call ledger")
        self._guard = Lock()
        self._locks: dict[str, Lock] = {}
        self._cache: dict[str, SourceResult] = {}
        self._sequence = 0

    def _key(self, call: SourceCall) -> str:
        return json.dumps({
            "scope": self.scope.to_dict(),
            "provider": call.provider,
            "operation": call.operation,
            "category": call.category,
            "arguments": call.arguments,
        }, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)

    def _next_id(self) -> str:
        with self._guard:
            self._sequence += 1
            return f"source-{self._sequence}"

    def unavailable(self, call: SourceCall, code: str) -> SourceResult:
        return SourceResult(self._next_id(), call.provider, call.operation, call.category,
                            "unavailable", error_code=code,
                            request_context=market_request_context(call))

    @contextmanager
    def _acquire_key_lock(self, lock: Any):
        control = self.control
        if control is None:
            lock.acquire()
        else:
            while True:
                control.check_active()
                if lock.acquire(timeout=min(0.05, control.remaining_seconds())):
                    break
        try:
            if control is not None:
                control.check_active()
            yield
        finally:
            lock.release()

    def call(self, call: SourceCall, invoke: Callable[[], SourceResult]) -> SourceResult:
        if self.control is not None:
            self.control.check_active()
        if not isinstance(call, SourceCall) or not callable(invoke):
            raise ValueError("call must be SourceCall and invoke must be callable")
        try:
            permitted = bool(self.authorize(call))
        except Exception:
            permitted = False
        if not permitted:
            return self.unavailable(call, "not_authorized")
        key = self._key(call)
        with self._guard:
            lock = self._locks.setdefault(key, Lock())
        with self._acquire_key_lock(lock):
            cached = self._cache.get(key)
            if cached is not None:
                return cached
            ledger_claim = None
            if self.ledger is not None:
                self.budget.sync_usage(self.ledger.usage(self.run_id))
                ledger_claim = self.ledger.claim(
                    run_id=self.run_id, scope=self.scope.to_dict(), call=call,
                    limits=self.budget.limits(),
                )
                if ledger_claim.disposition == "cached":
                    self.budget.sync_usage(self.ledger.usage(self.run_id))
                    result = SourceResult(
                        ledger_claim.call_id, call.provider, call.operation, call.category,
                        ledger_claim.status, content=ledger_claim.content,
                        as_of=ledger_claim.as_of, error_code=ledger_claim.error_code,
                    )
                    if call.category == "market" and ledger_claim.content:
                        # The ledger intentionally stores bounded normalized JSON, not raw provider data.
                        # Rehydrate only when that projection is sufficient for the original adapter.
                        try:
                            from webapp.source_adapters import normalize_source
                            restored = normalize_source(call, ledger_claim.content)
                            if restored.payload is not None:
                                result = replace(
                                    restored, call_id=ledger_claim.call_id, status=ledger_claim.status,
                                    error_code=ledger_claim.error_code,
                                    as_of=ledger_claim.as_of or restored.as_of,
                                )
                        except (TypeError, ValueError):
                            pass
                    self._cache[key] = result
                    return result
                if ledger_claim.disposition == "unknown":
                    self.budget.sync_usage(self.ledger.usage(self.run_id))
                    result = SourceResult(
                        ledger_claim.call_id, call.provider, call.operation, call.category,
                        "unavailable", error_code="interrupted_unknown_outcome",
                    )
                    self._cache[key] = result
                    return result
                if ledger_claim.disposition == "budget_exhausted":
                    self.budget.sync_usage(self.ledger.usage(self.run_id))
                    return self.unavailable(call, "budget_exhausted")
            if not self.budget.reserve(call.category):
                result = (SourceResult(ledger_claim.call_id, call.provider, call.operation, call.category,
                                       "unavailable", error_code="budget_exhausted")
                          if ledger_claim is not None else self.unavailable(call, "budget_exhausted"))
                if self.ledger is not None and ledger_claim is not None:
                    self.ledger.complete(run_id=self.run_id, claim=ledger_claim, result=result)
                    self.budget.sync_usage(self.ledger.usage(self.run_id))
                return result
            from webapp.chat_evidence import safe_arguments_summary
            arguments_summary = safe_arguments_summary(call.arguments)
            try:
                result = invoke()
                if not isinstance(result, SourceResult):
                    raise TypeError("source invoker must return SourceResult")
                # Identity and the redacted argument summary always come from the server-created SourceCall.
                result = replace(result, call_id=ledger_claim.call_id if ledger_claim else self._next_id(),
                                 provider=call.provider, operation=call.operation, category=call.category,
                                 arguments_summary=arguments_summary,
                                 request_context=market_request_context(call))
            except Exception as exc:
                import logging
                logging.getLogger(__name__).warning(
                    "source_call_failed provider=%s operation=%s error_type=%s",
                    call.provider, call.operation, type(exc).__name__,
                )
                result = SourceResult(ledger_claim.call_id if ledger_claim else self._next_id(),
                                      call.provider, call.operation, call.category, "failed",
                                      error_code="source_failed", arguments_summary=arguments_summary,
                                      request_context=market_request_context(call))
            if self.ledger is not None and ledger_claim is not None:
                self.ledger.complete(run_id=self.run_id, claim=ledger_claim, result=result)
                self.budget.sync_usage(self.ledger.usage(self.run_id))
            self._cache[key] = result
            return result
