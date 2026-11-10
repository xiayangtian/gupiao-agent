"""Research broker contract tests, using no real provider calls."""
import pytest


def test_production_constructor_rejects_executor_override():
    from webapp.research_source_broker import build_production_research_source_broker
    for name in ('specs', 'invoke', 'registry', 'authorizer', 'test_mode', 'adapter_path'):
        with pytest.raises(TypeError):
            build_production_research_source_broker(**{name: object()})


def test_production_broker_requires_assembled_stores_and_has_no_dependency_injection():
    from webapp.research_source_broker import (
        ResearchSourceBroker, build_production_research_source_broker,
    )
    for name in ('executor', 'catalog', 'specs', 'invoke', 'registry',
                 'authorizer', 'test_mode', 'adapter_path'):
        with pytest.raises(TypeError):
            build_production_research_source_broker(**{name: object()})
        with pytest.raises(TypeError):
            ResearchSourceBroker(**{name: object()})
    # The trusted factory needs the application's durable stores; the class only
    # accepts the trusted assembly token.
    with pytest.raises(TypeError):
        build_production_research_source_broker()
    with pytest.raises(TypeError):
        ResearchSourceBroker()
    with pytest.raises((TypeError, ValueError)):
        build_production_research_source_broker(store=object(), ledger=object())


def test_legacy_facade_executor_cannot_create_or_upgrade_trusted_binding(tmp_path, monkeypatch):
    from tests.unit.test_research_controlled_sources import setup_sources
    from webapp.source_call_ledger import SQLiteSourceCallLedger

    calls = []
    connection, sources = setup_sources(tmp_path / 'ledger.sqlite', calls)
    try:
        result = sources.execute('web_search', {'query': '业绩'})
        assert result.status == 'success' and len(calls) == 1
        ledger = sources._registry.source_runtime.ledger
        assert connection.execute('select count(*) from research_source_reservations').fetchone() == (0,)
        assert connection.execute('select count(*) from research_versioned_bindings').fetchone() == (0,)
        envelope = {
            'schema_version': 1, 'session_id': 'session', 'research_run_id': 'research',
            'graph_run_id': 'research-run', 'call_id': result.source_result.call_id,
            'call_key': connection.execute('select call_key from agent_source_call_ledger').fetchone()[0],
            'adapter_id': 'web.tavily.search.v1', 'adapter_version': '1', 'normalizer_version': '1',
            'scope_fingerprint': '0' * 64, 'policy_fingerprint': '0' * 64,
            'history_fingerprint': '0' * 64, 'authorization_refs': [],
            'effective_scope_fingerprint': '0' * 64, 'fetched_at': '2026-01-01T00:00:00Z',
            'evidence': [], 'facts': [],
        }
        envelope['payload_digest'] = SQLiteSourceCallLedger.research_payload_digest(envelope)
        with pytest.raises(ValueError, match='reservation unavailable'):
            ledger.store_versioned_research_binding(envelope)
        monkeypatch.setattr(type(sources), 'execute', lambda *a: pytest.fail('legacy dispatch'))
        with pytest.raises(ValueError, match='reservation unavailable'):
            ledger.store_versioned_research_binding(envelope)
        assert len(calls) == 1
    finally:
        connection.close()


def test_same_version_normalizer_rederives_web_evidence_without_dispatch(monkeypatch):
    from webapp import research_source_adapters as adapters
    rows = [{'url': 'https://example.test/a', 'title': 'title', 'content': 'text', 'published_date': '2026-01-01'}]
    normalize = getattr(adapters, 'derive_tavily_product', None)
    assert callable(normalize), 'restore needs the same deterministic adapter derivation'
    monkeypatch.setattr(adapters, '_tavily_rows', lambda *a: pytest.fail('restore dispatched'))
    product = normalize(rows, fetched_at='2026-01-02T00:00:00Z')
    assert product.evidence[0].url == rows[0]['url']
    assert product.facts == () and len(product.locators) == 1
    with pytest.raises(ValueError):
        normalize([{**rows[0], 'url': 'file:///etc/passwd'}], fetched_at='2026-01-02T00:00:00Z')
