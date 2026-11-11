"""Isolated durable broker call contract; no provider network access."""
import hashlib
import json
import sqlite3
import threading
import time
from datetime import datetime
from types import SimpleNamespace

import pytest

from webapp.chat_models import CompanyRef, IntentDecision, Scope, SourcePolicy, ToolPolicy
from webapp.chat_store import ChatStore
from webapp.research_models import ResearchPlan, ResearchRun, ResearchStep
from webapp.research_source_authority import ResearchSourceIdentity
from webapp.research_source_deletion import ResearchSourceAssembly
from webapp.source_call_ledger import SQLiteSourceCallLedger

OPERATION = 'web.tavily.search.v1'


def research_web_policy(*, max_calls=1, allowed_tools=('web_search',), web=True):
    return ToolPolicy(intent='research_task', allowed_tools=allowed_tools, max_calls=max_calls,
                      source_policy=SourcePolicy(web=web))


def _rows(query, count, depth):
    return [{'url': 'https://example.test/a?secret=1#fragment', 'title': '公告',
             'content': '正文内容', 'published_date': '2026-01-01'}]


def build_rig(tmp_path, monkeypatch, *, scope=None, policy=None, deadline_at=None, resolver=None):
    policy = policy or research_web_policy()
    scope = scope or Scope.whole_corpus(source_policy=policy.source_policy)
    store = ChatStore(str(tmp_path / 'chat.json'))
    session_id = store.create_session()['id']
    run = ResearchRun.new(ResearchPlan('研究', scope, (ResearchStep('get', 'retrieve', '检索'),), ('核对',)), run_id='research')
    store.save_research_run(session_id, run)
    context = {
        'deadline_at': time.time() + 3600 if deadline_at is None else deadline_at,
        'resume': {
            'question': '研究', 'scope': scope.to_dict(),
            'intent_decision': IntentDecision(intent='research_task').to_dict(),
            'tool_policy': policy.to_dict(),
            'history_count': 0, 'history_digest': hashlib.sha256(b'[]').hexdigest(),
        },
    }
    assert store.save_graph_run_context(session_id, 'graph', context, research_run_id=run.id)
    connection = sqlite3.connect(tmp_path / 'ledger.sqlite', check_same_thread=False)
    ledger = SQLiteSourceCallLedger(connection, threading.RLock())
    ledger.setup()
    assembly = ResearchSourceAssembly(store, ledger)
    rig = SimpleNamespace(store=store, session_id=session_id, connection=connection, ledger=ledger,
                          assembly=assembly, identity=ResearchSourceIdentity(session_id, 'research', 'graph'),
                          dispatch=[], rows=_rows)
    def dispatch(query, count, depth, send_boundary):
        # The durable reservation must already exist when the physical call starts.
        rig.dispatch.append({
            'query': query, 'count': count, 'depth': depth,
            'statuses': [row[0] for row in connection.execute(
                'SELECT status FROM agent_source_call_ledger ORDER BY call_id')],
        })
        return rig.rows(query, count, depth)
    monkeypatch.setattr('webapp.research_source_adapters._tavily_rows', dispatch)
    from webapp.research_source_broker import build_production_research_source_broker
    rig.broker = build_production_research_source_broker(store=store, ledger=ledger, resolver=resolver)
    return rig


def rows_count(rig):
    return rig.connection.execute('SELECT count(*) FROM agent_source_call_ledger').fetchone()[0]


def bindings(rig):
    return rig.connection.execute('SELECT payload FROM research_versioned_bindings').fetchall()


def test_lookup_existing_recovers_completed_or_rejects_unknown_without_dispatch(tmp_path, monkeypatch):
    rig = build_rig(tmp_path, monkeypatch)
    args = {'query': '业绩', 'max_results': 1}
    assert rig.broker.lookup_existing(rig.identity, OPERATION, args) is None
    result = rig.broker.call(rig.identity, OPERATION, args)
    restored = rig.broker.lookup_existing(rig.identity, OPERATION, args)
    assert restored.call_id == result.call_id and len(rig.dispatch) == 1
    rig.connection.execute("UPDATE agent_source_call_ledger SET status='started'")
    rig.connection.commit()
    with pytest.raises(ValueError, match='interrupted_unknown_outcome'):
        rig.broker.lookup_existing(rig.identity, OPERATION, args)
    assert len(rig.dispatch) == 1


def test_lookup_rejects_tampered_ledger_provider_metadata(tmp_path, monkeypatch):
    rig = build_rig(tmp_path, monkeypatch)
    args = {'query': '业绩', 'max_results': 1}
    rig.broker.call(rig.identity, OPERATION, args)
    rig.connection.execute("UPDATE agent_source_call_ledger SET provider='different'")
    rig.connection.commit()
    with pytest.raises(ValueError, match='binding_invalid'):
        rig.broker.lookup_existing(rig.identity, OPERATION, args)
    assert len(rig.dispatch) == 1


def test_call_commits_started_complete_and_immutable_binding(tmp_path, monkeypatch):
    rig = build_rig(tmp_path, monkeypatch)
    result = rig.broker.call(rig.identity, OPERATION, {'query': '业绩', 'max_results': 1})
    assert len(rig.dispatch) == 1
    # The ledger was reserved before the single physical dispatch.
    assert rig.dispatch[0]['statuses'] == ['started']
    assert rig.connection.execute('SELECT status FROM agent_source_call_ledger').fetchall() == [('success',)]
    rows = bindings(rig)
    assert len(rows) == 1
    envelope = json.loads(rows[0][0])
    assert envelope['schema_version'] == 3
    assert tuple(envelope[name] for name in ('session_id', 'research_run_id', 'graph_run_id')) == (
        rig.identity.session_id, rig.identity.research_run_id, rig.identity.graph_run_id)
    assert envelope['call_key'] == rig.connection.execute('SELECT call_key FROM agent_source_call_ledger').fetchone()[0]
    assert (envelope['adapter_id'], envelope['adapter_version'], envelope['normalizer_version']) == (OPERATION, '1', '1')
    assert envelope['authorization_refs'] == []
    assert envelope['facts'] == []
    for name in ('scope_fingerprint', 'policy_fingerprint', 'history_fingerprint', 'effective_scope_fingerprint', 'payload_digest'):
        assert len(envelope[name]) == 64 and set(envelope[name]) <= set('0123456789abcdef')
    assert envelope['scope_fingerprint'] == envelope['effective_scope_fingerprint']
    assert envelope['history_fingerprint'] == hashlib.sha256(b'[]').hexdigest()
    assert envelope['payload_digest'] == SQLiteSourceCallLedger.research_payload_digest(envelope)
    # Only the bounded direct projection is persisted: query text and source
    # query strings never reach the ledger or the binding.
    stored = rows[0][0] + json.dumps(rig.connection.execute('SELECT * FROM agent_source_call_ledger').fetchall())
    assert '业绩' not in stored and 'secret=1' not in stored and 'fragment' not in stored
    # The safe completion stores only a fixed status, never content or arguments.
    assert rig.connection.execute('SELECT content, error_code FROM agent_source_call_ledger').fetchall() == [('', '')]
    evidence = envelope['evidence'][0]
    assert evidence['url'] == 'https://example.test/a'
    assert evidence['fetched_at'] == envelope['fetched_at'] and evidence['published_at'] == '2026-01-01'
    assert result.call_id == json.loads(rows[0][0])['call_id']
    assert result.evidence[0].url == 'https://example.test/a' and result.facts == ()
    assert result.fetched_at == envelope['fetched_at']
    # A repeated identical call must not reuse a completed call without restore.
    with pytest.raises(ValueError) as exc:
        rig.broker.call(rig.identity, OPERATION, {'query': '业绩', 'max_results': 1})
    assert str(exc.value) in {'research_source_restore_unavailable', 'interrupted_unknown_outcome'}
    assert len(rig.dispatch) == 1


@pytest.mark.parametrize('operation,arguments,code', [
    ('mcp.foo.v1', {}, 'unsupported_operation'),
    ('local_pdf.retrieve.v1', {}, 'unsupported_operation'),
    (OPERATION, {'query': 'x', 'endpoint': 'https://evil.test'}, 'invalid_arguments'),
    (OPERATION, {'query': 'x', 'authorizer': True}, 'invalid_arguments'),
    (OPERATION, {'query': 'x', 'executor': 'legacy'}, 'invalid_arguments'),
    (OPERATION, {'query': 'x' * 301}, 'invalid_arguments'),
    (OPERATION, {'query': ''}, 'invalid_arguments'),
    (OPERATION, {'query': 'x', 'max_results': 9}, 'invalid_arguments'),
    (OPERATION, {'query': 'x', 'search_depth': 'deep'}, 'invalid_arguments'),
    (OPERATION, [], 'invalid_arguments'),
])
def test_closed_operation_and_schema_are_rejected_before_reservation(tmp_path, monkeypatch, operation, arguments, code):
    rig = build_rig(tmp_path, monkeypatch)
    with pytest.raises(ValueError) as exc:
        rig.broker.call(rig.identity, operation, arguments)
    assert str(exc.value) == code
    assert rig.dispatch == [] and rows_count(rig) == 0 and bindings(rig) == []


def test_budget_exhaustion_never_dispatches(tmp_path, monkeypatch):
    rig = build_rig(tmp_path, monkeypatch, policy=research_web_policy(max_calls=0))
    with pytest.raises(ValueError) as exc:
        rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    assert str(exc.value) == 'budget_exhausted'
    assert rig.dispatch == [] and rows_count(rig) == 0


def test_budget_is_shared_across_distinct_queries(tmp_path, monkeypatch):
    rig = build_rig(tmp_path, monkeypatch)
    rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    with pytest.raises(ValueError) as exc:
        rig.broker.call(rig.identity, OPERATION, {'query': '估值'})
    assert str(exc.value) == 'budget_exhausted' and len(rig.dispatch) == 1


@pytest.mark.parametrize('case', ['cancel', 'deadline', 'deleted_session', 'tool_not_allowed', 'web_disallowed', 'not_an_identity'])
def test_unauthorized_state_never_dispatches(tmp_path, monkeypatch, case):
    rig = build_rig(
        tmp_path, monkeypatch,
        policy=research_web_policy(allowed_tools=() if case == 'tool_not_allowed' else ('web_search',),
                                  web=case != 'web_disallowed'),
        deadline_at=time.time() - 1 if case == 'deadline' else None,
    )
    identity = rig.identity
    if case == 'cancel':
        rig.store.cancel_research_graph(rig.session_id, 'research', 'graph', threading.Event())
    elif case == 'deleted_session':
        rig.store.delete_session(rig.session_id)
    elif case == 'not_an_identity':
        identity = object()
    with pytest.raises(ValueError) as exc:
        rig.broker.call(identity, OPERATION, {'query': '业绩'})
    assert str(exc.value) == 'authority_invalid'
    assert rig.dispatch == [] and rows_count(rig) == 0 and bindings(rig) == []


def test_authorization_revoked_after_response_writes_no_binding(tmp_path, monkeypatch):
    rig = build_rig(tmp_path, monkeypatch)
    def revoke(query, count, depth):
        with open(rig.store.path, encoding='utf-8') as handle:
            data = json.load(handle)
        data['sessions'] = []
        with open(rig.store.path, 'w', encoding='utf-8') as handle:
            json.dump(data, handle)
        return _rows(query, count, depth)
    rig.rows = revoke
    with pytest.raises(ValueError) as exc:
        rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    assert str(exc.value) == 'authority_invalid'
    # The physical call is over; only the conservative completion survives.
    assert rig.connection.execute('SELECT status FROM agent_source_call_ledger').fetchall() == [('success',)]
    assert bindings(rig) == []
    with pytest.raises(ValueError) as exc:
        rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    assert str(exc.value) == 'authority_invalid'
    assert len(rig.dispatch) == 1


def test_policy_change_after_response_writes_no_binding(tmp_path, monkeypatch):
    rig = build_rig(tmp_path, monkeypatch)
    def tighten(query, count, depth):
        with open(rig.store.path, encoding='utf-8') as handle:
            data = json.load(handle)
        data['graph_run_contexts']['graph']['context']['resume']['tool_policy']['max_calls'] = 0
        with open(rig.store.path, 'w', encoding='utf-8') as handle:
            json.dump(data, handle)
        return _rows(query, count, depth)
    rig.rows = tighten
    with pytest.raises(ValueError) as exc:
        rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    # The frozen policy fingerprint no longer matches, so no binding is written.
    assert str(exc.value) == 'authority_invalid'
    assert bindings(rig) == [] and len(rig.dispatch) == 1


def test_deadline_crossed_after_response_writes_no_binding(tmp_path, monkeypatch):
    rig = build_rig(tmp_path, monkeypatch)
    def expire(query, count, depth):
        with open(rig.store.path, encoding='utf-8') as handle:
            data = json.load(handle)
        data['graph_run_contexts']['graph']['context']['deadline_at'] = time.time() - 1
        with open(rig.store.path, 'w', encoding='utf-8') as handle:
            json.dump(data, handle)
        return _rows(query, count, depth)
    rig.rows = expire
    with pytest.raises(ValueError) as exc:
        rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    assert str(exc.value) == 'authority_invalid'
    assert bindings(rig) == [] and len(rig.dispatch) == 1


def test_deletion_marker_committed_during_dispatch_blocks_binding(tmp_path, monkeypatch):
    rig = build_rig(tmp_path, monkeypatch)
    entered, release = threading.Event(), threading.Event()
    def block(query, count, depth):
        entered.set()
        assert release.wait(10)
        return _rows(query, count, depth)
    rig.rows = block
    outcome = []
    def call():
        try:
            rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
        except ValueError as exc:
            outcome.append(str(exc))
    worker = threading.Thread(target=call)
    worker.start()
    assert entered.wait(10)
    deleted = threading.Event()
    def delete():
        rig.assembly.deletion.delete(rig.session_id)
        deleted.set()
    deletion = threading.Thread(target=delete)
    deletion.start()
    assert deleted.wait(10)
    release.set()
    worker.join(timeout=10)
    assert not worker.is_alive() and not deletion.is_alive()
    assert outcome == ['session_deleting']
    assert rig.dispatch and bindings(rig) == []
    assert rig.store.get_session(rig.session_id) is None
    with pytest.raises(ValueError) as exc:
        rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    assert str(exc.value) == 'session_deleting' and len(rig.dispatch) == 1


def test_deleted_session_marker_blocks_call_before_dispatch(tmp_path, monkeypatch):
    rig = build_rig(tmp_path, monkeypatch)
    with rig.store.lifecycle_lock():
        rig.ledger.mark_session_deleting(rig.session_id)
    with pytest.raises(ValueError) as exc:
        rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    assert str(exc.value) == 'session_deleting'
    assert rig.dispatch == [] and rows_count(rig) == 0


def test_two_concurrent_identical_calls_dispatch_once(tmp_path, monkeypatch):
    rig = build_rig(tmp_path, monkeypatch)
    barrier = threading.Barrier(2)
    results, failures = [], []
    def call():
        barrier.wait()
        try:
            results.append(rig.broker.call(rig.identity, OPERATION, {'query': '业绩'}))
        except ValueError as exc:
            failures.append(str(exc))
    threads = [threading.Thread(target=call) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert all(not thread.is_alive() for thread in threads)
    assert len(results) == 1 and len(failures) == 1
    assert failures[0] in {'research_source_restore_unavailable', 'interrupted_unknown_outcome'}
    assert len(rig.dispatch) == 1 and len(bindings(rig)) == 1


def test_supplement_scope_extension_is_refused_without_fabricating_references(tmp_path, monkeypatch):
    from webapp.chat_supplement import SupplementCandidate, SupplementRegistry
    policy = research_web_policy()
    scope = Scope('company_only', (CompanyRef('601288', '农业银行'),), (), source_policy=policy.source_policy)
    rig = build_rig(tmp_path, monkeypatch, scope=scope, policy=policy,
                    resolver=lambda text: '601288' if text == '农业银行' else None)
    registry = SupplementRegistry(clock=datetime.now, id_factory=lambda: 'grant')
    candidate = SupplementCandidate('candidate', '601288:2024-12-31:annual', '601288', '农业银行',
                                    '2024-12-31', 'annual', '巨潮资讯')
    request = registry.create(rig.session_id, '研究', scope, [candidate])
    base = {**request.to_dict(), 'research_run_id': 'research', 'research_graph_run_id': 'graph'}
    rig.store.save_supplement(base)
    rig.store.save_supplement({**base, **registry.approve('grant', rig.session_id, ['candidate']).to_dict()})
    # Slice 1 intentionally has no supplement execution API. Synthesize the
    # durable completed shape only; it must still never create authority.
    import json
    with open(rig.store.path, encoding='utf-8') as f:
        doc = json.load(f)
    doc['supplements']['grant']['execution_status'] = 'completed'
    doc['supplements']['grant']['execution_outcome'] = {'ingested_report_ids': [candidate.report_id]}
    with open(rig.store.path, 'w', encoding='utf-8') as f:
        json.dump(doc, f)
    with pytest.raises(ValueError) as exc:
        rig.broker.call(rig.identity, OPERATION, {'query': '农业银行业绩'})
    assert str(exc.value) == 'authorization_refs_unavailable'
    assert rig.dispatch == [] and rows_count(rig) == 0 and bindings(rig) == []


def test_company_scope_requires_assembled_resolver_and_binds_the_query(tmp_path, monkeypatch):
    policy = research_web_policy()
    scope = Scope('company_only', (CompanyRef('601288', '农业银行'),), (), source_policy=policy.source_policy)
    resolver = lambda text: '601288' if text == '农业银行' else ('600519' if text == '贵州茅台' else None)
    rig = build_rig(tmp_path, monkeypatch, scope=scope, policy=policy, resolver=resolver)
    rig.broker.call(rig.identity, OPERATION, {'query': '农业银行 业绩'})
    assert len(rig.dispatch) == 1
    assert rig.dispatch[0]['query'] == '范围限定公司：农业银行（601288）；农业银行 业绩'
    # The scope prefix counts against the provider limit: no silent truncation.
    with pytest.raises(ValueError) as exc:
        rig.broker.call(rig.identity, OPERATION, {'query': '业绩' * 148})
    assert str(exc.value) == 'invalid_arguments' and len(rig.dispatch) == 1
    with pytest.raises(ValueError) as exc:
        rig.broker.call(rig.identity, OPERATION, {'query': '贵州茅台 业绩'})
    assert str(exc.value) == 'authority_invalid' and len(rig.dispatch) == 1
    (tmp_path / 'no_resolver').mkdir()
    without_resolver = build_rig(tmp_path / 'no_resolver', monkeypatch, scope=scope, policy=policy)
    with pytest.raises(ValueError) as exc:
        without_resolver.broker.call(without_resolver.identity, OPERATION, {'query': '农业银行 业绩'})
    assert str(exc.value) == 'authority_invalid' and without_resolver.dispatch == []


def test_forged_source_fields_are_not_bound(tmp_path, monkeypatch):
    rig = build_rig(tmp_path, monkeypatch)
    rig.rows = lambda query, count, depth: [{
        'url': 'https://example.test/a', 'title': 'title', 'content': 'text',
        'provider': 'forged', 'call_id': 'forged-call', 'fact': {'value': 42},
        'locator': 'forged-locator',
    }]
    result = rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    envelope = json.loads(bindings(rig)[0][0])
    assert envelope['facts'] == []
    assert result.facts == ()
    assert len(envelope['evidence']) == 1
    assert set(envelope['evidence'][0]) == {
        'source', 'report_id', 'pdf_filename', 'page', 'snippet', 'pdf_url', 'availability',
        'url', 'title', 'published_at', 'fetched_at',
    }
    assert 42 not in json.loads(bindings(rig)[0][0])['evidence'][0].values()


def test_adapter_facts_are_refused_without_binding(tmp_path, monkeypatch):
    from webapp import research_source_adapters as adapters
    rig = build_rig(tmp_path, monkeypatch)
    monkeypatch.setattr(adapters, 'derive_tavily_product',
                        lambda rows, *, fetched_at: adapters.DirectSourceProduct((), (object(),), ()))
    with pytest.raises(ValueError) as exc:
        rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    assert str(exc.value) == 'binding_invalid'
    assert bindings(rig) == []
    assert rig.connection.execute('SELECT status FROM agent_source_call_ledger').fetchall() == [('started',)]
    with pytest.raises(ValueError) as exc:
        rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    assert str(exc.value) == 'interrupted_unknown_outcome' and len(rig.dispatch) == 1


def test_evidence_above_the_binding_limit_is_refused_without_binding(tmp_path, monkeypatch):
    from webapp import research_source_adapters as adapters
    from webapp.chat_models import EvidenceArtifact
    rig = build_rig(tmp_path, monkeypatch)
    def huge(rows, *, fetched_at):
        evidence = tuple(EvidenceArtifact.web(f'https://example.test/{index}', 'title', 'x' * 20000,
                                              fetched_at=fetched_at) for index in range(5))
        return adapters.DirectSourceProduct(evidence, (), ())
    monkeypatch.setattr(adapters, 'derive_tavily_product', huge)
    with pytest.raises(ValueError) as exc:
        rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    assert str(exc.value) == 'binding_invalid'
    assert bindings(rig) == []
    assert rig.connection.execute('SELECT status FROM agent_source_call_ledger').fetchall() == [('started',)]


def test_restore_missing_binding_is_rejected_and_dispatches_nothing(tmp_path, monkeypatch):
    rig = build_rig(tmp_path, monkeypatch)
    with pytest.raises(ValueError) as exc:
        rig.broker.restore(rig.identity, 'source-call')
    assert str(exc.value) == 'binding_invalid'
    assert rig.dispatch == [] and rows_count(rig) == 0 and bindings(rig) == []


def test_broker_never_reaches_legacy_facade(tmp_path, monkeypatch):
    from tests.unit.research_legacy_sources import ResearchControlledSources
    rig = build_rig(tmp_path, monkeypatch)
    monkeypatch.setattr(ResearchControlledSources, 'execute', lambda *args: pytest.fail('facade executed'))
    with pytest.raises(ValueError) as exc:
        rig.broker.call(rig.identity, 'mcp.foo.v1', {})
    assert str(exc.value) == 'unsupported_operation'
    rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    assert len(rig.dispatch) == 1
