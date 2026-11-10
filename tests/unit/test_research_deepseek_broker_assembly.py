"""Offline broker-owned quota assembly contracts; no production bootstrap."""
import pytest
from webapp.research_source_broker import ResearchSourceBroker, _broker_token
from webapp.search_usage_store import SearchUsageStore
from tests.unit.test_research_deepseek_broker_chain import SyntheticDeepSeek, OPERATION, ARGS, invoke
from tests.unit.test_research_source_broker_call import build_rig
from tests.unit.research_deepseek_isolation import block_network

@pytest.fixture(autouse=True)
def offline(monkeypatch):
    block_network(monkeypatch)

def rig_for(tmp_path, monkeypatch, assembled=True):
    rig = build_rig(tmp_path, monkeypatch)
    rig.ledger_path = tmp_path / 'ledger.sqlite'
    ordinary = SearchUsageStore(str(tmp_path / 'usage.sqlite'))
    research = SearchUsageStore(str(tmp_path / 'usage.sqlite'), 1)
    transport = SyntheticDeepSeek(rig, ordinary)
    kw = {'_quota_stores': (ordinary, research)} if assembled else {}
    rig.broker = ResearchSourceBroker(store=rig.store, ledger=rig.ledger,
        catalog={OPERATION: transport}, _token=_broker_token, **kw)
    return rig, ordinary, research, transport

def test_unassembled_rejects_without_dispatch(tmp_path, monkeypatch):
    rig, ordinary, _, transport = rig_for(tmp_path, monkeypatch, False)
    invoke(rig)
    assert not transport.sends and ordinary.usage_for_month()['in_flight'] == 0

def test_shared_pool_and_research_limit_only(tmp_path, monkeypatch):
    rig, ordinary, research, transport = rig_for(tmp_path, monkeypatch)
    invoke(rig)
    assert len(transport.sends) == 1
    assert research.reserve_deepseek_slot() is None
    assert ordinary.reserve_deepseek_slot() is not None
    assert ordinary.usage_for_month()['in_flight'] == 2

def test_ordinary_slot_blocks_research_after_started(tmp_path, monkeypatch):
    rig, ordinary, _, transport = rig_for(tmp_path, monkeypatch)
    assert ordinary.reserve_deepseek_slot()
    invoke(rig)
    assert not transport.sends
    assert rig.connection.execute('select status from agent_source_call_ledger').fetchall() == [('started',)]

def test_mismatched_reservation_identity_never_dispatches(tmp_path, monkeypatch):
    rig, ordinary, _, transport = rig_for(tmp_path, monkeypatch)
    original = rig.ledger.consume_research_dispatch_permission
    def mismatch(**kwargs):
        kwargs['session_id'] = 'incorrect'
        return original(**kwargs)
    monkeypatch.setattr(rig.ledger, 'consume_research_dispatch_permission', mismatch)
    invoke(rig)
    assert not transport.sends and ordinary.usage_for_month()['in_flight'] == 0

@pytest.mark.parametrize('field', ['quota', 'path', 'limit', 'claim', 'executor', 'billable'])
def test_request_injection_rejected(tmp_path, monkeypatch, field):
    rig, ordinary, _, transport = rig_for(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match='invalid_arguments'):
        rig.broker.call(rig.identity, OPERATION, {**ARGS, field: 'forged'})
    assert not transport.sends and ordinary.usage_for_month()['in_flight'] == 0

def test_rejects_distinct_pools(tmp_path, monkeypatch):
    rig = build_rig(tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        ResearchSourceBroker(store=rig.store, ledger=rig.ledger,
            catalog={OPERATION: SyntheticDeepSeek(rig, SearchUsageStore(str(tmp_path / 'a')))},
            _token=_broker_token, _quota_stores=(SearchUsageStore(str(tmp_path / 'a')), SearchUsageStore(str(tmp_path / 'b'))))
