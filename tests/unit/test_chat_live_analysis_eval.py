import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from webapp import chat_live_analysis_eval as live


FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "chat_live_analysis_cases.json"


def _write(tmp_path: Path, payload) -> Path:
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _minimal_case(**overrides):
    case = {
        "id": "live-market-quote",
        "turns": ["合成评测：600519 2026-10-08 最新股价是多少"],
        "companies": ["600519"],
        "market_window": "2026-10-08",
        "expected_intent": "market_quote",
        "allowed_sources": ["market"],
    }
    case.update(overrides)
    return case


def _suite(*, case=None):
    return {"schema_version": 1, "suite_id": "chat-live-analysis-v2", "cases": [case or _minimal_case()]}


class _Recorder:
    def __init__(self, ledger, kind, name="call", *, fail=None):
        self.ledger = ledger
        self.kind = kind
        self.name = name
        self.calls = 0
        self.fail = fail

    def _record(self):
        self.calls += 1
        if self.fail is not None:
            raise self.fail

    def chat(self, *_args, **_kwargs):
        self._record()
        return "answer"

    def search(self, *_args, **_kwargs):
        self._record()
        return "results"

    def call_tool(self, *_args, **_kwargs):
        self._record()
        return "tool"

    def realtime(self, *_args, **_kwargs):
        self._record()
        return []


def test_repository_live_suite_is_versioned_and_market_only():
    suite = live.load_live_suite(FIXTURE)

    assert suite.suite_id == "chat-live-analysis-v2"
    assert [case.id for case in suite.cases] == [
        "live-market-quote",
        "live-market-trend",
        "live-recap-market",
        "live-recap-mcp",
    ]
    for case in suite.cases:
        assert case.turns and len(case.turns) == 1
        assert case.allowed_sources
        assert set(case.allowed_sources) <= {"market", "web", "mcp"}
        assert "http://" not in case.turns[0] and "https://" not in case.turns[0]


@pytest.mark.parametrize(
    "case,expected",
    [
        (_minimal_case(extra="x"), "live_case_invalid"),
        (_minimal_case(turns=["调用 https://example.com 抓取"]), "live_case_question_rejected"),
        (_minimal_case(turns=["合成评测：执行 rm -rf /tmp/x"]), "live_case_question_rejected"),
        (_minimal_case(companies=["NOTACODE"]), "live_case_invalid"),
        (_minimal_case(companies=["600519", "000001", "000002"]), "live_case_invalid"),
        (_minimal_case(market_window="2026/10/08"), "live_case_invalid"),
        (_minimal_case(expected_intent="general_knowledge"), "live_case_invalid"),
        (_minimal_case(allowed_sources=["shell"]), "live_case_invalid"),
        (_minimal_case(turns=["a", "b"]), "live_case_invalid"),
    ],
)
def test_live_suite_rejects_anything_outside_the_whitelist(tmp_path, case, expected):
    with pytest.raises(live.LiveEvalRefused) as excinfo:
        live.load_live_suite(_write(tmp_path, _suite(case=case)))

    assert excinfo.value.code == expected


def test_live_suite_rejects_unknown_suite_fields_and_duplicate_cases(tmp_path):
    payload = _suite()
    payload["note"] = "extra"
    with pytest.raises(live.LiveEvalRefused):
        live.load_live_suite(_write(tmp_path, payload))

    duplicate = _suite()
    duplicate["cases"] = [_minimal_case(), _minimal_case()]
    with pytest.raises(live.LiveEvalRefused):
        live.load_live_suite(_write(tmp_path, duplicate))


def test_preflight_without_allow_live_touches_no_provider(tmp_path):
    suite = live.load_live_suite(FIXTURE)
    ledger = live.LiveBudgetLedger()

    preflight = live.build_preflight(
        suite=suite,
        ledger=ledger,
        account_profile="non-production",
        allow_live=False,
        environ={"AI_API_KEY": "secret-value"},
    )

    assert preflight["executed"] is False
    assert preflight["account_profile"] == "non-production"
    assert preflight["provider_environment"]["AI_API_KEY"] is True
    assert preflight["provider_environment"]["TAVILY_API_KEY"] is False
    assert ledger.snapshot() == {
        "source": {"limit": 20, "used": 0, "remaining": 20},
        "answer_model": {"limit": 10, "used": 0, "remaining": 10},
    }
    serialized = json.dumps(preflight)
    assert "secret-value" not in serialized


def test_preflight_refuses_production_profile_and_ci():
    suite = live.load_live_suite(FIXTURE)
    ledger = live.LiveBudgetLedger()

    with pytest.raises(live.LiveEvalRefused) as excinfo:
        live.build_preflight(
            suite=suite, ledger=ledger, account_profile="production", allow_live=True, environ={}
        )
    assert excinfo.value.code == "live_profile_rejected"

    with pytest.raises(live.LiveEvalRefused) as excinfo:
        live.build_preflight(
            suite=suite,
            ledger=ledger,
            account_profile="non-production",
            allow_live=True,
            environ={"CI": "true"},
        )
    assert excinfo.value.code == "live_eval_disabled_in_ci"


def _dial(_url="https://127.0.0.1:9/never"):
    import requests

    try:
        requests.get(_url, timeout=0.001)
    except live.LiveEvalRefused:
        raise
    except Exception:  # noqa: BLE001 - the local dial is expected to fail
        return


def test_http_attempts_are_reserved_before_dialing_and_refused_at_the_cap():
    ledger = live.LiveBudgetLedger(max_source_attempts=2, max_answer_model_attempts=1)
    guard = live.PhysicalRequestGuard(ledger)

    with guard:
        _dial()
        _dial()
        with pytest.raises(live.LiveEvalRefused) as excinfo:
            _dial()
        assert excinfo.value.code == "live_budget_exhausted"

    assert ledger.used("source") == 2
    assert guard.count == 2, "a refused attempt must never reach the transport"
    assert guard.unaccounted() == 0


def test_one_logical_call_with_two_http_sends_consumes_two_attempts():
    """The live quote provider retries/falls back inside one call; both count."""
    ledger = live.LiveBudgetLedger(max_source_attempts=5, max_answer_model_attempts=2)

    class FallbackQuote:
        def realtime(self, _symbols):
            _dial()
            _dial()
            return []

    proxy = live.BudgetedProxy(FallbackQuote(), ledger, "source", {"realtime"})
    guard = live.PhysicalRequestGuard(ledger)
    with guard:
        assert proxy.realtime(["600519"]) == []

    assert ledger.used("source") == 2, "each physical send must consume budget"
    assert guard.unaccounted() == 0
    assert guard.hosts == ("127.0.0.1",)


def test_answer_model_attempts_are_attributed_separately_from_source_attempts():
    ledger = live.LiveBudgetLedger(max_source_attempts=1, max_answer_model_attempts=1)

    class Model:
        def chat(self, _messages):
            _dial()
            return "answer"

    proxy = live.BudgetedProxy(Model(), ledger, "answer_model", {"chat"})
    guard = live.PhysicalRequestGuard(ledger)
    with guard:
        assert proxy.chat([]) == "answer"
        with pytest.raises(live.LiveEvalRefused):
            proxy.chat([])

    assert ledger.used("answer_model") == 1
    assert ledger.used("source") == 0


def test_mcp_stdio_calls_reserve_per_call_because_no_http_send_is_visible():
    ledger = live.LiveBudgetLedger(max_source_attempts=1, max_answer_model_attempts=1)

    class Mcp:
        def call_tool(self, _name, _args):
            return "{}"

    proxy = live.BudgetedProxy(Mcp(), ledger, "source", {"call_tool"}, reserve_per_call=True)
    assert proxy.call_tool("x", {}) == "{}"
    with pytest.raises(live.LiveEvalRefused):
        proxy.call_tool("x", {})
    assert ledger.used("source") == 1


def test_unknown_budget_kind_and_invalid_limits_are_refused():
    ledger = live.LiveBudgetLedger()
    with pytest.raises(live.LiveEvalRefused) as excinfo:
        ledger.reserve("disk")
    assert excinfo.value.code == "live_unknown_budget_kind"

    for kwargs in ({"max_source_attempts": -1}, {"max_answer_model_attempts": True}):
        with pytest.raises(live.LiveEvalRefused):
            live.LiveBudgetLedger(**kwargs)


def test_web_search_wrapper_attributes_each_search_send_to_sources():
    ledger = live.LiveBudgetLedger(max_source_attempts=1)

    class FakeSearch:
        available = True

        def __init__(self, *_args, **_kwargs):
            pass

        def search(self, _query):
            _dial()
            return "ok"

    wrapped = live.BudgetedWebSearch(FakeSearch, ledger)
    assert wrapped.available is True
    guard = live.PhysicalRequestGuard(ledger)
    with guard:
        assert wrapped().search("合成查询") == "ok"
        with pytest.raises(live.LiveEvalRefused):
            wrapped().search("合成查询")
    assert ledger.used("source") == 1


def test_report_and_markdown_never_leak_questions_answers_or_secrets(tmp_path):
    suite = live.load_live_suite(FIXTURE)
    ledger = live.LiveBudgetLedger(max_source_attempts=2, max_answer_model_attempts=2)
    ledger.reserve("source")

    report = live.build_report(
        suite=suite,
        ledger=ledger,
        results=[
            {
                "id": "live-market-quote",
                "status": "completed",
                "events": 9,
                "answer_present": True,
                "durable_run": True,
                "source_calls": 1,
                "answer_model_calls": 2,
                "usage_reported": True,
                "failure": "",
                "answer": "敏感回答正文 sk-secret-key",
                "question": "合成评测：600519 最新股价",
            }
        ],
        generated_at="2026-10-27T00:00:00+00:00",
    )
    payload = json.dumps(report, ensure_ascii=False)
    assert "sk-secret-key" not in payload
    assert "600519" not in payload
    assert "敏感回答正文" not in payload
    assert report["totals"]["completed"] == 1

    markdown = live.render_markdown(report)
    assert "sk-secret-key" not in markdown
    assert "600519" not in markdown

    target = live.write_json(tmp_path / "report.json", report)
    assert json.loads(target.read_text(encoding="utf-8"))["suite_id"] == suite.suite_id


def test_failure_category_is_allowlisted():
    assert live.failure_category(live.LiveEvalRefused("live_budget_exhausted")) == "live_budget_exhausted"
    assert live.failure_category(RuntimeError("sk-secret-key in message")) == "live_run_failed"
    assert live.failure_category(None) == ""


def test_harness_binds_budgeted_providers_to_server_seams_and_restores_them(tmp_path):
    from webapp import server

    ledger = live.LiveBudgetLedger()
    ai = _Recorder(ledger, "answer_model")
    market = _Recorder(ledger, "source")
    mcp = _Recorder(ledger, "source")
    providers = live.wrap_live_providers(
        ledger=ledger, ai_client=ai, tencent_quote=market, market_data_mcp=mcp
    )
    suite = live.load_live_suite(FIXTURE)
    harness = live.LiveChatHarness(
        suite.cases[0], workspace=tmp_path / "ws", ledger=ledger, providers=providers
    )
    original = (
        server.DATA_DIR,
        server.ai_client,
        server.tencent_quote,
        server.market_data_mcp,
        server.chat_store,
    )

    with harness.install(server.app):
        assert server.DATA_DIR == tmp_path / "ws"
        assert server.ai_client is not ai
        assert server.ai_client.chat([]) == "answer"
        assert server.tencent_quote.realtime("600519") == []
        assert ledger.used("answer_model") == 0, "no HTTP send happened, so nothing was reserved"
        assert os.environ["TASK_DB_PATH"] == str(tmp_path / "ws" / "tasks.sqlite3")
        assert Path(str(server.chat_store.path)).parent == tmp_path / "ws"

    assert (
        server.DATA_DIR,
        server.ai_client,
        server.tencent_quote,
        server.market_data_mcp,
        server.chat_store,
    ) == original, "the harness must restore every patched server seam"
    assert "TASK_DB_PATH" not in os.environ, "the isolated task database path must be restored"


def test_run_suite_isolates_workspaces_and_stops_after_budget_exhaustion(tmp_path):
    suite = live.load_live_suite(FIXTURE)
    ledger = live.LiveBudgetLedger(max_source_attempts=1, max_answer_model_attempts=5)
    seen: list[Path] = []

    def runner(case, _app, current, workspace):
        seen.append(Path(workspace))
        current.reserve("source")
        if case.id == "live-market-trend":
            current.reserve("source")
        return {
            "id": case.id,
            "status": "completed",
            "events": 3,
            "answer_present": True,
            "durable_run": True,
            "source_calls": current.used("source"),
            "answer_model_calls": current.used("answer_model"),
            "usage_reported": False,
            "failure": "",
        }

    report = live.run_suite(
        suite=suite,
        workspace_root=tmp_path,
        ledger=ledger,
        provider_factory=lambda _ledger: SimpleNamespace(
            ai=None, market=None, mcp=None, web_search_classes=()
        ),
        generated_at="2026-10-27T00:00:00+00:00",
        runner=runner,
    )

    assert report["results"][0]["status"] == "completed"
    assert report["results"][1]["failure"] == "live_budget_exhausted"
    assert report["results"][1]["status"] == "failed"
    assert len(report["results"]) == 2, "budget exhaustion must stop further cases"
    assert seen[0].name == "live-market-quote"
    assert seen[0].is_relative_to(tmp_path)
    assert ledger.used("source") == 1


def test_cli_preflight_only_never_imports_the_chat_server(tmp_path, capsys):
    from scripts import run_chat_live_analysis_eval as cli

    sys.modules.pop("webapp.server", None)
    code = cli.main(
        [
            "--cases",
            str(FIXTURE),
            "--account-profile",
            "non-production",
        ]
    )
    payload = json.loads(capsys.readouterr().out)

    assert code == 0
    assert payload["executed"] is False
    assert payload["reason"] == "preflight_only"
    assert "webapp.server" not in sys.modules, "preflight must not import the chat server"


def test_cli_refuses_production_profile(capsys):
    from scripts import run_chat_live_analysis_eval as cli

    code = cli.main(["--cases", str(FIXTURE), "--account-profile", "production", "--allow-live"])
    captured = capsys.readouterr()

    assert code == 2
    assert json.loads(captured.err)["refused"] == "live_profile_rejected"


def _stream_app(body: str, *, status_code: int = 200):
    from fastapi import FastAPI
    from fastapi.responses import StreamingResponse

    app = FastAPI()

    @app.post("/api/chat/stream")
    def stream():  # noqa: ANN202 - test double
        if status_code != 200:
            from fastapi.responses import PlainTextResponse

            return PlainTextResponse("boom", status_code=status_code)
        return StreamingResponse(iter([body]), media_type="text/event-stream")

    return app


def test_drive_parses_terminal_status_and_usage_and_requires_a_durable_run(tmp_path):
    suite = live.load_live_suite(FIXTURE)
    ledger = live.LiveBudgetLedger()
    providers = SimpleNamespace(ai=None, market=None, mcp=None, web_search_classes=())
    harness = live.LiveChatHarness(
        suite.cases[0], workspace=tmp_path / "ws", ledger=ledger, providers=providers
    )
    body = (
        'event: session\ndata: {"session_id": "s1"}\n\n'
        'event: run_started\ndata: {"run_id": "r1"}\n\n'
        'event: done\ndata: {"run": {"id": "r1", "status": "partial", "content": "answer text"},'
        ' "usage": {"total_tokens": 12}}\n\n'
    )

    result = harness.run(_stream_app(body))

    assert result["id"] == "live-market-quote"
    assert result["status"] == "partial"
    assert result["answer_present"] is True
    assert result["usage_reported"] is True
    assert result["durable_run"] is False, "SSE alone must not satisfy the durable-run check"


def test_drive_reports_endpoint_errors_with_a_fixed_category(tmp_path):
    suite = live.load_live_suite(FIXTURE)
    ledger = live.LiveBudgetLedger()
    providers = SimpleNamespace(ai=None, market=None, mcp=None, web_search_classes=())
    harness = live.LiveChatHarness(
        suite.cases[0], workspace=tmp_path / "ws", ledger=ledger, providers=providers
    )

    with pytest.raises(live.LiveEvalRefused) as excinfo:
        harness.run(_stream_app("", status_code=500))

    assert excinfo.value.code == "live_endpoint_error"


def test_read_durable_run_returns_the_persisted_answer_run():
    class Store:
        def get_session(self, _session_id):
            return {"messages": [{"run": {"id": "other"}}, {"run": {"id": "r1", "status": "completed"}}]}

    server = SimpleNamespace(chat_store=Store())

    assert live._read_durable_run(server, "s1", "r1") == {"id": "r1", "status": "completed"}
    assert live._read_durable_run(server, "s1", "missing") is None
    assert live._read_durable_run(server, "", "r1") is None


def test_read_durable_run_survives_a_broken_store():
    class Store:
        def get_session(self, _session_id):
            raise RuntimeError("boom")

    assert live._read_durable_run(SimpleNamespace(chat_store=Store()), "s1", "r1") is None


def test_physical_request_guard_records_hostnames_only_for_the_audit():
    ledger = live.LiveBudgetLedger(max_source_attempts=2, max_answer_model_attempts=1)
    guard = live.PhysicalRequestGuard(ledger)

    with guard:
        _dial("https://127.0.0.1:9/never?secret=value")

    assert guard.count == 1
    assert guard.hosts == ("127.0.0.1",), "the audit keeps hostnames, never paths or queries"
    assert guard.unaccounted() == 0
    assert ledger.used("source") == 1


def test_preflight_with_allow_live_requires_an_environment_api_key():
    suite = live.load_live_suite(FIXTURE)
    ledger = live.LiveBudgetLedger()

    with pytest.raises(live.LiveEvalRefused) as excinfo:
        live.build_preflight(
            suite=suite,
            ledger=ledger,
            account_profile="non-production",
            allow_live=True,
            environ={"DEEPSEEK_API_KEY": "only-for-another-host", "AI_BASE_URL": "https://example.invalid"},
        )
    assert excinfo.value.code == "live_provider_missing"

    base_url, api_key, model = live.resolve_model_credentials(
        {"DEEPSEEK_API_KEY": "deepseek-key", "AI_BASE_URL": "https://api.deepseek.com"}
    )
    assert (base_url, api_key, model) == ("https://api.deepseek.com", "deepseek-key", "deepseek-v4-flash")
    assert live.resolve_model_credentials({"AI_API_KEY": "primary"})[1] == "primary"

    preflight = live.build_preflight(
        suite=suite,
        ledger=ledger,
        account_profile="non-production",
        allow_live=True,
        environ={"AI_API_KEY": "present"},
    )
    assert preflight["provider_environment"]["AI_API_KEY"] is True
    assert "present" not in json.dumps(preflight)
