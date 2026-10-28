import sqlite3
import threading
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor

from webapp.chat_models import Scope, SourcePolicy
from webapp.source_call_ledger import SQLiteSourceCallLedger
from webapp.source_runtime import CallBudget, SourceCall, SourceResult, SourceRuntime
from webapp.source_adapters import normalize_source


def _ledger(path):
    connection = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    connection.execute("PRAGMA busy_timeout=5000")
    ledger = SQLiteSourceCallLedger(connection, threading.RLock())
    ledger.setup()
    return connection, ledger


def _scope():
    return Scope.whole_corpus(source_policy=SourcePolicy(local_pdf=False, web=True))


def _call():
    return SourceCall("synthetic", "web_search", "web", {"query": "SYNTHETIC: latest filing news"})


def _runtime(ledger, *, run_id="run-synthetic-1"):
    return SourceRuntime(
        scope=_scope(), budget=CallBudget(total=1, market=0, web=1),
        authorize=lambda _call: True, ledger=ledger, run_id=run_id,
    )


def test_completed_source_result_reuses_persisted_content_after_runtime_restart(tmp_path):
    connection, ledger = _ledger(tmp_path / "ledger.sqlite3")
    calls = []
    first_runtime = _runtime(ledger)
    first = first_runtime.call(_call(), lambda: calls.append("called") or SourceResult(
        "temporary", "temporary", "temporary", "web", "success", content="SYNTHETIC: cached result",
    ))
    second_runtime = _runtime(ledger)
    second = second_runtime.call(_call(), lambda: calls.append("duplicated") or SourceResult(
        "x", "x", "x", "web", "success", content="SYNTHETIC: duplicate",
    ))

    assert first.content == second.content == "SYNTHETIC: cached result"
    assert first.call_id == second.call_id
    assert calls == ["called"]
    assert second_runtime.budget.snapshot() == {"total": 1, "market": 0, "web": 1}
    connection.close()


def test_cached_market_quote_rehydrates_bounded_payload_after_runtime_restart(tmp_path):
    path = tmp_path / "market-quote-ledger.sqlite3"
    connection, ledger = _ledger(path)
    scope = replace(Scope.company_only("600519", "Synthetic Company"),
                    source_policy=SourcePolicy(local_pdf=False, market_data=True))
    call = SourceCall("tencent", "quote", "market", {"symbol": "600519"})
    original = normalize_source(call, {
        "as_of": "2026-10-28",
        "data": [{"symbol": "600519", "price": 123.4, "date": "2026-10-28"}],
    })
    calls = []
    first_runtime = SourceRuntime(scope, CallBudget(total=1, market=1, web=0),
                                  lambda _call: True, ledger=ledger, run_id="run-market-quote-1")
    first = first_runtime.call(call, lambda: calls.append("called") or original)
    connection.close()
    connection, ledger = _ledger(path)
    second_runtime = SourceRuntime(scope, CallBudget(total=1, market=1, web=0),
                                   lambda _call: True, ledger=ledger, run_id="run-market-quote-1")
    second = second_runtime.call(call, lambda: calls.append("duplicated") or original)

    assert first.payload == second.payload == ({"symbol": "600519", "price": 123.4},)
    assert second.as_of == "2026-10-28"
    assert first.call_id == second.call_id
    assert second.request_context == {"symbol": "600519"}
    assert calls == ["called"]
    assert second_runtime.budget.snapshot() == {"total": 1, "market": 1, "web": 0}
    connection.close()


def test_started_call_after_crash_is_unknown_and_never_reissued(tmp_path):
    connection, ledger = _ledger(tmp_path / "unknown.sqlite3")
    call = _call()
    claim = ledger.claim(
        run_id="run-synthetic-1", scope=_scope().to_dict(), call=call,
        limits={"total": 1, "market": 0, "web": 1},
    )
    invocations = []
    restarted = _runtime(ledger)

    result = restarted.call(call, lambda: invocations.append(True) or SourceResult(
        "x", "x", "web_search", "web", "success", content="must not execute",
    ))

    assert claim.disposition == "reserved"
    assert result.status == "unavailable"
    assert result.error_code == "interrupted_unknown_outcome"
    assert invocations == []
    assert restarted.budget.snapshot()["web"] == 1
    connection.close()


def test_durable_budget_claim_is_atomic_across_independent_connections(tmp_path):
    path = tmp_path / "concurrent.sqlite3"
    connection_a, ledger_a = _ledger(path)
    connection_b, ledger_b = _ledger(path)
    calls = []
    call_a = _call()
    call_b = SourceCall("synthetic", "web_search", "web", {"query": "SYNTHETIC: another query"})
    runtimes = (_runtime(ledger_a), _runtime(ledger_b))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda pair: pair[0].call(pair[1], lambda: calls.append(True) or SourceResult(
            "x", "x", "web_search", "web", "success", content="SYNTHETIC: one result",
        )), zip(runtimes, (call_a, call_b))))

    assert sum(result.status == "success" for result in results) == 1
    assert sum(result.error_code == "budget_exhausted" for result in results) == 1
    assert calls == [True]
    connection_a.close()
    connection_b.close()


def test_ledger_persists_only_argument_hash_and_redacts_credential_shaped_output(tmp_path):
    connection, ledger = _ledger(tmp_path / "redaction.sqlite3")
    runtime = _runtime(ledger)
    runtime.call(_call(), lambda: SourceResult(
        "x", "x", "web_search", "web", "success",
        content="SYNTHETIC: Bearer synthetic-secret-value sk-abcdefghijklmnop",
    ))

    stored = str(connection.execute(
        "SELECT * FROM agent_source_call_ledger WHERE run_id = ?", ("run-synthetic-1",),
    ).fetchone())
    columns = [row[1] for row in connection.execute("PRAGMA table_info(agent_source_call_ledger)")]
    assert "arguments" not in columns
    assert "SYNTHETIC: latest filing news" not in stored
    assert "synthetic-secret-value" not in stored
    assert "abcdefghijklmnop" not in stored
    connection.close()


def test_persisted_budget_rejects_new_distinct_calls_after_restart(tmp_path):
    connection, ledger = _ledger(tmp_path / "budget.sqlite3")
    first = _runtime(ledger)
    first.call(_call(), lambda: SourceResult(
        "x", "x", "web_search", "web", "success", content="SYNTHETIC: first",
    ))
    second = _runtime(ledger)
    another_call = SourceCall("synthetic", "web_search", "web", {"query": "SYNTHETIC: different query"})
    result = second.call(another_call, lambda: SourceResult(
        "x", "x", "web_search", "web", "success", content="must not execute",
    ))

    assert result.status == "unavailable"
    assert result.error_code == "budget_exhausted"
    connection.close()
