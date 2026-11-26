"""Opt-in live evaluation for the investment chat path.

Design boundaries:

* Only a repository-versioned whitelist of synthetic A-share questions may run.
  The whitelist rejects URLs, arbitrary symbol lists, provider executables and
  unknown fields, so the command line cannot inject queries or targets.
* Every physical provider request is reserved against a shared budget ledger
  *before* it is sent, so timeouts, retries and tool calls cannot escape the
  ceiling. Exhausting a ceiling raises a fixed category and stops the case.
* Chat store, task store, search usage and cache all live under one temporary
  workspace; nothing reads or writes the workspace ``data/`` directory.
* Reports carry fixture IDs, terminal statuses, call counts, usage totals and
  date labels only - never the question, the answer, source snippets or keys.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import threading
from types import SimpleNamespace
from typing import Any, Callable, Iterable, Mapping, Sequence

MAX_SOURCE_ATTEMPTS = 20
MAX_ANSWER_MODEL_ATTEMPTS = 10
MAX_LIVE_CASES = 5

ALLOWED_ENV_NAMES = (
    "AI_API_KEY",
    "AI_BASE_URL",
    "AI_MODEL",
    "DEEPSEEK_API_KEY",
    "TAVILY_API_KEY",
    "STOCK_DATA_MCP_CMD",
)

_A_SHARE_CODE = re.compile(r"^(?:SH|SZ|BJ)?\d{6}$")
_SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Synthetic questions may only use this closed character set, so shell/path/URL
# syntax cannot enter the live run through the whitelist.
_SAFE_QUESTION = re.compile(r"^[\u4e00-\u9fff0-9A-Za-z：:，,。.\-—%（）()\s]+$")
_SUITE_KEYS = {"schema_version", "suite_id", "cases"}
_CASE_KEYS = {
    "id",
    "turns",
    "companies",
    "market_window",
    "expected_intent",
    "allowed_sources",
}
_SOURCES = {"market", "web", "mcp"}
_INTENTS = {"market_quote", "market_trend", "market_recap"}
_FORBIDDEN_TURN_MARKERS = ("http://", "https://", "www.", "file://", ";", "&&", "|", "`", "$(")


class LiveEvalRefused(RuntimeError):
    """Fixed-category refusal or stop; the message never carries payload text."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class LiveCase:
    id: str
    turns: tuple[str, ...]
    companies: tuple[str, ...]
    market_window: str
    expected_intent: str
    allowed_sources: tuple[str, ...]


@dataclass(frozen=True)
class LiveSuite:
    suite_id: str
    cases: tuple[LiveCase, ...]

    def case(self, case_id: str) -> LiveCase:
        for case in self.cases:
            if case.id == case_id:
                return case
        raise LiveEvalRefused("live_unknown_case")


def _nonempty_str(value: Any, code: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise LiveEvalRefused(code)
    return value.strip()


def load_live_suite(path: Path | str) -> LiveSuite:
    """Load the strict live whitelist; anything unexpected is refused."""
    target = Path(path)
    if not target.is_file():
        raise LiveEvalRefused("live_suite_missing")
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LiveEvalRefused("live_suite_invalid") from exc
    if not isinstance(data, Mapping) or set(data) != _SUITE_KEYS:
        raise LiveEvalRefused("live_suite_invalid")
    if data.get("schema_version") != 1:
        raise LiveEvalRefused("live_suite_invalid")
    suite_id = _nonempty_str(data.get("suite_id"), "live_suite_invalid")
    if not _SAFE_ID.fullmatch(suite_id):
        raise LiveEvalRefused("live_suite_invalid")
    raw_cases = data.get("cases")
    if not isinstance(raw_cases, list) or not 1 <= len(raw_cases) <= MAX_LIVE_CASES:
        raise LiveEvalRefused("live_suite_invalid")

    cases: list[LiveCase] = []
    seen: set[str] = set()
    for raw in raw_cases:
        if not isinstance(raw, Mapping) or set(raw) != _CASE_KEYS:
            raise LiveEvalRefused("live_case_invalid")
        case_id = _nonempty_str(raw.get("id"), "live_case_invalid")
        if not _SAFE_ID.fullmatch(case_id) or case_id in seen:
            raise LiveEvalRefused("live_case_invalid")
        seen.add(case_id)

        turns = raw.get("turns")
        if not isinstance(turns, list) or len(turns) != 1:
            raise LiveEvalRefused("live_case_invalid")
        question = _nonempty_str(turns[0], "live_case_invalid")
        if (
            len(question) > 200
            or not _SAFE_QUESTION.fullmatch(question)
            or any(marker in question.lower() for marker in _FORBIDDEN_TURN_MARKERS)
        ):
            raise LiveEvalRefused("live_case_question_rejected")

        companies = raw.get("companies")
        if not isinstance(companies, list) or not 1 <= len(companies) <= 2:
            raise LiveEvalRefused("live_case_invalid")
        normalized = tuple(_nonempty_str(code, "live_case_invalid") for code in companies)
        if any(not _A_SHARE_CODE.fullmatch(code) for code in normalized):
            raise LiveEvalRefused("live_case_invalid")

        window = _nonempty_str(raw.get("market_window"), "live_case_invalid")
        if not _DATE.fullmatch(window):
            raise LiveEvalRefused("live_case_invalid")

        intent = _nonempty_str(raw.get("expected_intent"), "live_case_invalid")
        if intent not in _INTENTS:
            raise LiveEvalRefused("live_case_invalid")

        sources = raw.get("allowed_sources")
        if not isinstance(sources, list) or not sources:
            raise LiveEvalRefused("live_case_invalid")
        allowed = tuple(_nonempty_str(item, "live_case_invalid") for item in sources)
        if set(allowed) - _SOURCES:
            raise LiveEvalRefused("live_case_invalid")

        cases.append(
            LiveCase(
                id=case_id,
                turns=(question,),
                companies=normalized,
                market_window=window,
                expected_intent=intent,
                allowed_sources=allowed,
            )
        )
    return LiveSuite(suite_id=suite_id, cases=tuple(cases))


class LiveBudgetLedger:
    """Reserve each physical attempt before it is sent; never overspend."""

    KINDS = ("source", "answer_model")

    def __init__(
        self,
        *,
        max_source_attempts: int = MAX_SOURCE_ATTEMPTS,
        max_answer_model_attempts: int = MAX_ANSWER_MODEL_ATTEMPTS,
    ) -> None:
        for name, value in (
            ("max_source_attempts", max_source_attempts),
            ("max_answer_model_attempts", max_answer_model_attempts),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise LiveEvalRefused("live_budget_invalid")
        self._limits = {"source": max_source_attempts, "answer_model": max_answer_model_attempts}
        self._used = {kind: 0 for kind in self.KINDS}
        self._lock = threading.Lock()

    def reserve(self, kind: str) -> None:
        if kind not in self.KINDS:
            raise LiveEvalRefused("live_unknown_budget_kind")
        with self._lock:
            if self._used[kind] + 1 > self._limits[kind]:
                raise LiveEvalRefused("live_budget_exhausted")
            self._used[kind] += 1

    def used(self, kind: str) -> int:
        with self._lock:
            return self._used[kind]

    def snapshot(self) -> dict[str, dict[str, int]]:
        with self._lock:
            return {
                kind: {
                    "limit": self._limits[kind],
                    "used": self._used[kind],
                    "remaining": self._limits[kind] - self._used[kind],
                }
                for kind in self.KINDS
            }


_ATTRIBUTION = threading.local()


def _current_kind() -> str:
    return getattr(_ATTRIBUTION, "kind", "source") or "source"


def _set_kind(kind: str | None) -> Any:
    previous = getattr(_ATTRIBUTION, "kind", None)
    _ATTRIBUTION.kind = kind
    return previous


class BudgetedProxy:
    """Attribute the wrapped logical calls to a budget kind.

    HTTP providers are actually reserved per physical send by
    :class:`PhysicalRequestGuard`, so retries and fallbacks inside one logical
    call cannot escape the ceiling. Non-HTTP providers (the MCP stdio client)
    never reach that guard, so they reserve once per call here instead.
    """

    def __init__(
        self,
        target: Any,
        ledger: LiveBudgetLedger,
        kind: str,
        methods: Iterable[str],
        *,
        reserve_per_call: bool = False,
    ) -> None:
        self._target = target
        self._ledger = ledger
        self._kind = kind
        self._methods = frozenset(methods)
        self._reserve_per_call = reserve_per_call

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._target, name)
        if name not in self._methods or not callable(attribute):
            return attribute

        def budgeted(*args: Any, **kwargs: Any) -> Any:
            if self._reserve_per_call:
                self._ledger.reserve(self._kind)
                return attribute(*args, **kwargs)
            previous = _set_kind(self._kind)
            try:
                result = attribute(*args, **kwargs)
                if name == "chat_stream":
                    def attributed_stream():
                        iterator = iter(result)
                        while True:
                            outer = _set_kind(self._kind)
                            try:
                                item = next(iterator)
                            except StopIteration:
                                return
                            finally:
                                _set_kind(outer)
                            yield item
                    return attributed_stream()
                return result
            finally:
                _set_kind(previous)

        return budgeted


class BudgetedWebSearch:
    """Wrap a web-search class so each ``search`` call reserves before sending."""

    def __init__(self, target_class: Any, ledger: LiveBudgetLedger) -> None:
        self._target_class = target_class
        self._ledger = ledger

    @property
    def available(self) -> bool:
        return bool(getattr(self._target_class, "available", False))

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        inner = self._target_class(*args, **kwargs)
        return BudgetedProxy(inner, self._ledger, "source", {"search"})


def wrap_live_providers(
    *,
    ledger: LiveBudgetLedger,
    ai_client: Any,
    tencent_quote: Any,
    market_data_mcp: Any,
    web_search_classes: Sequence[Any] = (),
) -> SimpleNamespace:
    """Bind the real provider objects to the shared ledger."""
    budgeted_web = tuple(BudgetedWebSearch(item, ledger) for item in web_search_classes)
    return SimpleNamespace(
        ai=BudgetedProxy(ai_client, ledger, "answer_model", {"chat", "chat_stream", "analyze_pdf"}),
        market=BudgetedProxy(tencent_quote, ledger, "source", {"realtime", "kline", "index"}),
        mcp=BudgetedProxy(
            market_data_mcp, ledger, "source", {"list_tools", "call_tool"}, reserve_per_call=True
        ),
        web_search_classes=budgeted_web,
    )


def provider_environment(environ: Mapping[str, str] | None = None) -> dict[str, bool]:
    """Report only whether each allowlisted credential is present."""
    source = os.environ if environ is None else environ
    return {name: bool(str(source.get(name) or "").strip()) for name in ALLOWED_ENV_NAMES}


def resolve_model_credentials(source: Mapping[str, str] | None = None) -> tuple[str, str, str]:
    """Resolve (base_url, api_key, model) from allowlisted environment only.

    ``AI_API_KEY`` is preferred; when the resolved endpoint is DeepSeek the
    explicit ``DEEPSEEK_API_KEY`` slot is accepted instead, because that value
    is the correct credential for that host. config.yaml is never consulted.
    """
    environ = os.environ if source is None else source
    base_url = str(environ.get("AI_BASE_URL") or "").strip() or "https://api.deepseek.com"
    model = str(environ.get("AI_MODEL") or "").strip() or "deepseek-v4-flash"
    api_key = str(environ.get("AI_API_KEY") or "").strip()
    if not api_key and "deepseek" in base_url.lower():
        api_key = str(environ.get("DEEPSEEK_API_KEY") or "").strip()
    return base_url, api_key, model


def build_preflight(
    *,
    suite: LiveSuite,
    ledger: LiveBudgetLedger,
    account_profile: str,
    allow_live: bool,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Validate configuration without touching the network or credentials."""
    source = os.environ if environ is None else environ
    if str(source.get("CI", "")).strip().lower() in {"1", "true", "yes", "on"}:
        raise LiveEvalRefused("live_eval_disabled_in_ci")
    if account_profile != "non-production":
        raise LiveEvalRefused("live_profile_rejected")
    if not suite.cases:
        raise LiveEvalRefused("live_suite_invalid")
    present = provider_environment(source)
    if allow_live and not resolve_model_credentials(source)[1]:
        # Credentials come only from the allowlisted environment, never from
        # config.yaml, so a missing key is a hard stop rather than a fallback.
        raise LiveEvalRefused("live_provider_missing")
    return {
        "suite_id": suite.suite_id,
        "case_ids": [case.id for case in suite.cases],
        "account_profile": "non-production",
        "executed": False,
        "allow_live": bool(allow_live),
        "provider_environment": present,
        "budget": ledger.snapshot(),
    }


_FAILURE_CATEGORIES = {
    "live_budget_exhausted",
    "live_profile_rejected",
    "live_eval_disabled_in_ci",
    "live_suite_invalid",
    "live_suite_missing",
    "live_case_invalid",
    "live_case_question_rejected",
    "live_unknown_case",
    "live_unknown_budget_kind",
    "live_budget_invalid",
    "live_provider_missing",
    "live_unaccounted_request",
    "live_run_failed",
    "live_run_blocked",
    "live_endpoint_error",
}


def failure_category(exc: BaseException | None) -> str:
    if exc is None:
        return ""
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code in _FAILURE_CATEGORIES:
        return code
    return "live_run_failed"


def build_report(
    *,
    suite: LiveSuite,
    ledger: LiveBudgetLedger,
    results: Sequence[Mapping[str, Any]],
    generated_at: str,
) -> dict[str, Any]:
    """Keep the report free of questions, answers, snippets and credentials."""
    rows = []
    for item in results:
        rows.append(
            {
                "id": str(item.get("id") or ""),
                "status": str(item.get("status") or "unknown"),
                "events": int(item.get("events") or 0),
                "answer_present": bool(item.get("answer_present")),
                "durable_run": bool(item.get("durable_run")),
                "source_calls": int(item.get("source_calls") or 0),
                "answer_model_calls": int(item.get("answer_model_calls") or 0),
                "usage_reported": bool(item.get("usage_reported")),
                "failure": str(item.get("failure") or ""),
            }
        )
    return {
        "schema_version": 1,
        "suite_id": suite.suite_id,
        "generated_at": generated_at,
        "account_profile": "non-production",
        "budget": ledger.snapshot(),
        "totals": {
            "cases": len(rows),
            "completed": sum(1 for row in rows if row["status"] == "completed"),
            "partial": sum(1 for row in rows if row["status"] == "partial"),
            "failed": sum(1 for row in rows if row["status"] in {"failed", "blocked", "unknown"}),
            "failures": sum(1 for row in rows if row["failure"]),
        },
        "results": rows,
    }


def render_markdown(report: Mapping[str, Any]) -> str:
    """Markdown summary with the same content restriction as the JSON report."""
    lines = [
        "# Live chat analysis evaluation",
        "",
        f"- Suite: `{report['suite_id']}`",
        f"- Generated: {report['generated_at']}",
        f"- Account profile: {report['account_profile']}",
        "",
        "## Budget",
        "",
        "| Kind | Limit | Used | Remaining |",
        "| --- | --- | --- | --- |",
    ]
    for kind, values in report["budget"].items():
        lines.append(f"| {kind} | {values['limit']} | {values['used']} | {values['remaining']} |")
    lines.extend(
        [
            "",
            "## Cases",
            "",
            "| Case | Status | Events | Source calls | Model calls | Usage | Failure |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for row in report["results"]:
        lines.append(
            f"| `{row['id']}` | {row['status']} | {row['events']} | {row['source_calls']} | "
            f"{row['answer_model_calls']} | {'reported' if row['usage_reported'] else 'unknown'} | "
            f"{row['failure'] or '-'} |"
        )
    totals = report["totals"]
    lines.extend(
        [
            "",
            f"Totals: {totals['cases']} cases, {totals['completed']} completed, "
            f"{totals['partial']} partial, {totals['failed']} failed/unknown.",
            "",
        ]
    )
    return "\n".join(lines)


def write_json(path: Path | str, payload: Mapping[str, Any]) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temporary, target)
    return target


LiveProviderFactory = Callable[[LiveBudgetLedger], SimpleNamespace]


def _read_durable_run(server: Any, session_id: str, run_id: Any) -> Mapping[str, Any] | None:
    """Re-read the terminal AnswerRun from the durable store, never from SSE alone."""
    if not session_id or not isinstance(run_id, str) or not run_id:
        return None
    try:
        saved = server.chat_store.get_session(session_id) or {}
    except Exception:  # noqa: BLE001 - a missing store is reported, not raised
        return None
    for message in reversed(saved.get("messages", ())):
        if not isinstance(message, Mapping):
            continue
        run = message.get("run")
        if isinstance(run, Mapping) and run.get("id") == run_id:
            return run
    return None


class PhysicalRequestGuard:
    """Count outbound HTTP sends so an accounting bypass cannot pass silently."""

    def __init__(self, ledger: LiveBudgetLedger) -> None:
        self._ledger = ledger
        self._count = 0
        self._hosts: set[str] = set()
        self._lock = threading.Lock()
        self._original: Any = None

    def _record(self, host: str) -> None:
        with self._lock:
            self._count += 1
            if host:
                self._hosts.add(host)

    @property
    def count(self) -> int:
        with self._lock:
            return self._count

    @property
    def hosts(self) -> tuple[str, ...]:
        """Hostnames only: no paths, queries or payload text."""
        with self._lock:
            return tuple(sorted(self._hosts))

    def unaccounted(self) -> int:
        accounted = self._ledger.used("source") + self._ledger.used("answer_model")
        return max(0, self.count - accounted)

    def __enter__(self) -> "PhysicalRequestGuard":
        from urllib.parse import urlsplit

        from requests.adapters import HTTPAdapter

        guard = self
        original = HTTPAdapter.send
        self._original = original

        def counted(session_adapter: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
            host = ""
            try:
                host = (urlsplit(str(getattr(request, "url", ""))).hostname or "").lower()
            except ValueError:
                host = ""
            guard._ledger.reserve(_current_kind())
            guard._record(host)
            return original(session_adapter, request, *args, **kwargs)

        import httpx

        self._original_httpx = httpx.HTTPTransport.handle_request
        original_httpx = self._original_httpx
        model_host = urlsplit(resolve_model_credentials()[0]).hostname

        def counted_httpx(transport, request):
            host = request.url.host
            guard._ledger.reserve("answer_model" if host == model_host else _current_kind())
            guard._record(host)
            return original_httpx(transport, request)

        httpx.HTTPTransport.handle_request = counted_httpx
        HTTPAdapter.send = counted  # type: ignore[method-assign]
        return self

    def __exit__(self, *_exc: Any) -> None:
        if self._original is not None:
            from requests.adapters import HTTPAdapter

            import httpx
            httpx.HTTPTransport.handle_request = self._original_httpx
            HTTPAdapter.send = self._original  # type: ignore[method-assign]
            self._original = None


class LiveChatHarness:
    """Drive the real chat endpoint with live providers bound to the ledger."""

    def __init__(
        self,
        case: LiveCase,
        *,
        workspace: Path,
        ledger: LiveBudgetLedger,
        providers: SimpleNamespace,
    ) -> None:
        self.case = case
        self.workspace = Path(workspace)
        self.ledger = ledger
        self.providers = providers

    def _install(self, stack: Any, server: Any) -> None:
        from webapp.chat_store import ChatStore
        from webapp.search_usage_store import SearchUsageStore

        patches: dict[str, Any] = {
            "DATA_DIR": self.workspace,
            "chat_store": ChatStore(str(self.workspace / "sessions.json")),
            "_search_usage_store": lambda: SearchUsageStore(str(self.workspace / "search-usage.sqlite3")),
            "ai_client": self.providers.ai,
            "tencent_quote": self.providers.market,
            "market_data_mcp": self.providers.mcp,
            "_mcp_tool_defs_cache": list(getattr(self.providers, "mcp_tool_defs", ())),
        }
        rag_qa = getattr(self.providers, "rag_qa", None)
        if rag_qa is not None:
            patches["rag_qa"] = rag_qa
        web_classes = tuple(getattr(self.providers, "web_search_classes", ()))
        if web_classes:
            patches["TavilyWebSearch"] = web_classes[0]
            if len(web_classes) > 1:
                patches["DeepSeekWebSearch"] = web_classes[1]
        for name, value in patches.items():
            stack.enter_context(patch_object(server, name, value))

    def install(self, app: Any) -> Any:
        """Context manager that binds the live providers to the server seams."""
        from contextlib import ExitStack
        from unittest.mock import patch as _patch

        from webapp import server

        self.workspace.mkdir(parents=True, exist_ok=True)
        stack = ExitStack()
        stack.enter_context(
            _patch.dict(os.environ, {"TASK_DB_PATH": str(self.workspace / "tasks.sqlite3")})
        )
        self._install(stack, server)
        return stack

    def run(self, app: Any, *, runner: Callable[..., Mapping[str, Any]] | None = None) -> dict[str, Any]:
        guard = PhysicalRequestGuard(self.ledger)
        with guard:
            if runner is not None:
                with self.install(app):
                    result = dict(runner(self.case, app, self.ledger, self.workspace))
            else:
                with self.install(app):
                    result = self._drive(app)
        if guard.unaccounted() > 0:
            raise LiveEvalRefused("live_unaccounted_request")
        return result

    def _drive(self, app: Any) -> dict[str, Any]:
        from fastapi.testclient import TestClient

        from webapp import server
        from webapp.chat_runtime_eval_runner import _parse_sse

        session_id = ""
        events: list[tuple[str, Mapping[str, Any]]] = []
        usage_reported = False
        with TestClient(app) as client:
            for turn in self.case.turns:
                response = client.post(
                    "/api/chat/stream",
                    json={
                        "question": turn,
                        "session_id": session_id or None,
                        "use_mcp": "mcp" in self.case.allowed_sources,
                        "scope_mode": "auto",
                    },
                )
                if response.status_code != 200:
                    raise LiveEvalRefused("live_endpoint_error")
                turn_events = _parse_sse(response.text)
                events.extend(turn_events)
                session_event = next(
                    (payload for name, payload in turn_events if name == "session"), None
                )
                if isinstance(session_event, Mapping) and isinstance(
                    session_event.get("session_id"), str
                ):
                    session_id = session_event["session_id"]
                usage_reported = usage_reported or any(
                    isinstance(payload.get("usage"), Mapping)
                    for name, payload in turn_events
                    if isinstance(payload, Mapping)
                )
        terminal = [
            (name, payload)
            for name, payload in events
            if name in {"done", "error", "stopped", "supplement_needed"}
        ]
        run_started = [payload for name, payload in events if name == "run_started"]
        final_run_id = run_started[-1].get("run_id") if run_started and isinstance(run_started[-1], Mapping) else None
        durable_run = _read_durable_run(server, session_id, final_run_id)
        status = "unknown"
        answer_present = False
        if terminal:
            name, payload = terminal[-1]
            run = payload.get("run") if isinstance(payload.get("run"), Mapping) else {}
            status = str(run.get("status") or ("failed" if name == "error" else name))
            answer_present = bool(run.get("content") or payload.get("answer"))
        return {
            "id": self.case.id,
            "status": status,
            "events": len(events),
            "answer_present": answer_present,
            "durable_run": isinstance(durable_run, Mapping),
            "source_calls": self.ledger.used("source"),
            "answer_model_calls": self.ledger.used("answer_model"),
            "usage_reported": usage_reported,
            "failure": "",
        }


class _Patch:
    def __init__(self, target: Any, name: str, value: Any) -> None:
        self._target = target
        self._name = name
        self._value = value
        self._missing = object()
        self._original: Any = self._missing

    def __enter__(self) -> None:
        self._original = getattr(self._target, self._name, self._missing)
        setattr(self._target, self._name, self._value)

    def __exit__(self, *_exc: Any) -> None:
        if self._original is self._missing:
            try:
                delattr(self._target, self._name)
            except AttributeError:
                pass
            return
        setattr(self._target, self._name, self._original)


def patch_object(target: Any, name: str, value: Any) -> _Patch:
    return _Patch(target, name, value)


def run_suite(
    *,
    suite: LiveSuite,
    workspace_root: Path,
    ledger: LiveBudgetLedger,
    provider_factory: LiveProviderFactory,
    generated_at: str,
    runner: Callable[..., Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run every whitelisted case, stopping a case on the first refusal."""
    from webapp import server

    results: list[dict[str, Any]] = []
    for case in suite.cases:
        providers = provider_factory(ledger)
        workspace = Path(workspace_root) / case.id
        harness = LiveChatHarness(case, workspace=workspace, ledger=ledger, providers=providers)
        try:
            results.append(harness.run(server.app, runner=runner))
        except BaseException as exc:  # noqa: BLE001 - categories are fixed and sanitized
            code = failure_category(exc)
            results.append(
                {
                    "id": case.id,
                    "status": "failed",
                    "events": 0,
                    "answer_present": False,
                    "durable_run": False,
                    "source_calls": ledger.used("source"),
                    "answer_model_calls": ledger.used("answer_model"),
                    "usage_reported": False,
                    "failure": code,
                }
            )
            if code in {"live_budget_exhausted", "live_profile_rejected"}:
                break
    return build_report(suite=suite, ledger=ledger, results=results, generated_at=generated_at)
