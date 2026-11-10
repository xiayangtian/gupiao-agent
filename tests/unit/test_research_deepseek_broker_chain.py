"""Offline synthetic broker dispatch observations with trusted shared stores."""
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest

from webapp.chat_models import CompanyRef, Scope
from webapp.chat_store import ChatStore
from webapp.research_source_adapters import _TavilyAdapter
from webapp.research_source_broker import ResearchSourceBroker, _broker_token
from webapp.search_usage_store import SearchUsageStore
from webapp.source_call_ledger import SQLiteSourceCallLedger
from tests.unit.test_research_source_broker_call import build_rig, research_web_policy
from tests.unit.research_deepseek_isolation import block_network, clean_environment, CHILD_NETWORK_GUARD


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    block_network(monkeypatch)

OPERATION = 'web.deepseek.search.v1'
ARGS = {'query': '业绩'}


class SyntheticDeepSeek:
    adapter_id = OPERATION
    adapter_version = normalizer_version = '1'
    provider = 'deepseek'
    category = 'web'
    policy_tool = 'web_search'
    validate = _TavilyAdapter().validate

    def __init__(self, rig, usage):
        self.rig, self.usage = rig, usage
        self.sends = []
        self.lock = threading.Lock()

    def execute(self, arguments, *, fetched_at):
        # Observe the real committed rows at the actual synthetic send boundary.
        with sqlite3.connect(self.rig.ledger_path) as db:
            rows = db.execute('''SELECT l.status, r.session_id, r.research_run_id,
                r.graph_run_id, r.call_id, l.call_id, r.call_key, l.call_key,
                p.consumed FROM research_source_reservations r
                JOIN agent_source_call_ledger l ON l.run_id=r.graph_run_id AND l.call_key=r.call_key
                JOIN research_deepseek_dispatch_permissions p ON p.graph_run_id=r.graph_run_id
                    AND p.call_key=r.call_key''').fetchall()
        with self.lock:
            self.sends.append((rows, self.usage.usage_for_month()))
        # Unknown remote outcome: never re-send this reservation on recovery.
        raise ValueError('source_unknown')


def assemble(tmp_path, monkeypatch, *, scope=None):
    rig = build_rig(tmp_path, monkeypatch, scope=scope)
    rig.ledger_path = tmp_path / 'ledger.sqlite'
    usage = SearchUsageStore(str(tmp_path / 'usage.sqlite'), 1,
                             clock=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc))
    transport = SyntheticDeepSeek(rig, usage)
    rig.broker = ResearchSourceBroker(store=rig.store, ledger=rig.ledger,
                                      catalog={OPERATION: transport}, _token=_broker_token,
                                      _quota_stores=(SearchUsageStore(str(tmp_path / 'usage.sqlite')), usage))
    return rig, usage, transport


def invoke(rig):
    try:
        rig.broker.call(rig.identity, OPERATION, ARGS)
    except ValueError:
        pass


def test_fixture_uses_real_stores_and_no_production_deepseek_catalog(tmp_path, monkeypatch):
    from webapp.research_source_adapters import build_production_research_source_catalog
    rig, usage, transport = assemble(tmp_path, monkeypatch)
    assert type(rig.store) is ChatStore and type(rig.ledger) is SQLiteSourceCallLedger
    assert type(usage) is SearchUsageStore and transport.sends == []
    assert OPERATION not in build_production_research_source_catalog()
    assert usage.usage_for_month()['in_flight'] == 0


def test_started_identity_permission_and_month_slot_precede_send(tmp_path, monkeypatch):
    rig, usage, transport = assemble(tmp_path, monkeypatch)
    invoke(rig)
    assert len(transport.sends) == 1
    rows, quota = transport.sends[0]
    assert len(rows) == 1
    status, session, research, graph, reserved_id, ledger_id, reserved_key, ledger_key, consumed = rows[0]
    assert (status, session, research, graph) == ('started', rig.identity.session_id, 'research', 'graph')
    assert reserved_id == ledger_id and reserved_key == ledger_key and consumed == 1
    assert quota['in_flight'] == 1 and quota['successful'] == 0


def test_month_slot_is_committed_before_synthetic_send(tmp_path, monkeypatch):
    rig, _, transport = assemble(tmp_path, monkeypatch)
    invoke(rig)
    assert len(transport.sends) == 1
    assert transport.sends[0][1]['in_flight'] == 1
    assert transport.sends[0][1]['successful'] == 0


def test_quota_exhaustion_keeps_started_and_never_sends(tmp_path, monkeypatch):
    rig, usage, transport = assemble(tmp_path, monkeypatch)
    assert usage.reserve_deepseek_slot()
    invoke(rig)
    assert transport.sends == []
    assert rig.connection.execute('select status from agent_source_call_ledger').fetchall() == [('started',)]


def test_two_threads_same_call_at_most_one_send(tmp_path, monkeypatch):
    rig, _, transport = assemble(tmp_path, monkeypatch)
    gate = threading.Barrier(2)
    def run():
        gate.wait(timeout=10)
        invoke(rig)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: run(), range(2)))
    assert len(transport.sends) == 1
    assert transport.sends[0][0][0][-1] == 1
    assert transport.sends[0][1]['in_flight'] == 1


def test_restart_unknown_does_not_send_again_or_release_slot(tmp_path, monkeypatch):
    rig, usage, transport = assemble(tmp_path, monkeypatch)
    invoke(rig)
    rig.connection.close()
    # A new process is necessary: the single-writer assembly registry intentionally
    # refuses a second assembly over the same files in this process.
    program = CHILD_NETWORK_GUARD + '''\nimport sqlite3, sys, threading\nfrom types import SimpleNamespace\nfrom webapp.chat_store import ChatStore\nfrom webapp.source_call_ledger import SQLiteSourceCallLedger\nfrom webapp.research_source_authority import ResearchSourceIdentity\nfrom webapp.research_source_broker import ResearchSourceBroker, _broker_token\nfrom webapp.search_usage_store import SearchUsageStore\nfrom tests.unit.test_research_deepseek_broker_chain import SyntheticDeepSeek, OPERATION, ARGS\nstore = ChatStore(sys.argv[1])\ndb = sqlite3.connect(sys.argv[2], check_same_thread=False)\nledger = SQLiteSourceCallLedger(db, threading.RLock()); ledger.setup()\nt = SyntheticDeepSeek(SimpleNamespace(ledger_path=sys.argv[2]), SearchUsageStore(sys.argv[3]))\nb = ResearchSourceBroker(store=store, ledger=ledger, catalog={OPERATION:t}, _token=_broker_token)\ntry: b.call(ResearchSourceIdentity(sys.argv[4], 'research', 'graph'), OPERATION, ARGS)\nexcept ValueError: pass\nassert not t.sends, 'restart sent again'\n'''
    result = subprocess.run([sys.executable, '-c', program, str(tmp_path / 'chat.json'),
                             str(rig.ledger_path), str(tmp_path / 'usage.sqlite'), rig.session_id],
                            capture_output=True, text=True, timeout=20, env=clean_environment())
    assert result.returncode == 0, result.stderr
    assert len(transport.sends) == 1
    assert usage.usage_for_month()['in_flight'] == 1


@pytest.mark.parametrize('case', ['scope', 'cancel', 'deletion'])
def test_authority_failures_never_send(tmp_path, monkeypatch, case):
    policy = research_web_policy()
    scope = Scope('company_only', (CompanyRef('601288', '农业银行'),), (),
                  source_policy=policy.source_policy) if case == 'scope' else None
    rig, usage, transport = assemble(tmp_path, monkeypatch, scope=scope)
    if case == 'cancel':
        rig.store.cancel_research_graph(rig.session_id, 'research', 'graph', threading.Event())
    elif case == 'deletion':
        rig.ledger.mark_session_deleting(rig.session_id)
    invoke(rig)
    assert transport.sends == []
    assert usage.usage_for_month()['in_flight'] == 0
    assert rig.connection.execute('select count(*) from agent_source_call_ledger').fetchone()[0] == 0


@pytest.mark.parametrize('field', ['claim', 'ledger', 'quota', 'store', 'monthly_limit', 'transport'])
def test_request_cannot_supply_trusted_dispatch_state(tmp_path, monkeypatch, field):
    rig, usage, transport = assemble(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match='invalid_arguments'):
        rig.broker.call(rig.identity, OPERATION, {**ARGS, field: 'forged'})
    assert transport.sends == [] and usage.usage_for_month()['in_flight'] == 0
