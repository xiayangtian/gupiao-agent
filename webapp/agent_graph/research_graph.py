"""Isolated research subgraph; deliberately not connected to production routing.

Only web tool, verify and answer steps are currently supported. Unsupported steps
fail closed. Checkpoint content is a cursor, never an authority or evidence source.
"""
from __future__ import annotations
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from webapp.agent_graph.research_state import validate_research_cursor
from webapp.chat_store import ChatStore
from webapp.chat_verifier import ClaimVerifier
from webapp.research_model_broker import ResearchModelBroker, ResearchModelBudgetExhausted
from webapp.research_model_ledger import ModelResultUnavailable
from webapp.research_models import ResearchAnalysis, ResearchStepRun
from webapp.research_planner import validate_plan
from webapp.research_source_authority import ResearchSourceAuthority, ResearchSourceIdentity
from webapp.research_source_broker import ResearchSourceBroker
from webapp.research_synthesis import validate_research_claims

_OPERATION = 'web.tavily.search.v1'


class ResearchCursor(TypedDict):
    version: int
    session_id: str
    research_run_id: str
    graph_run_id: str
    phase: str
    step_id: str | None
    completed_steps: list[str]
    source_call_ids: list[str]
    model_call_ids: list[str]


def initial_research_cursor(identity: ResearchSourceIdentity) -> ResearchCursor:
    return validate_research_cursor({'version': 1, 'session_id': identity.session_id,
        'research_run_id': identity.research_run_id, 'graph_run_id': identity.graph_run_id,
        'phase': 'created', 'step_id': None, 'completed_steps': [], 'source_call_ids': [],
        'model_call_ids': []}, identity)


class _ResearchGraph:
    def __init__(self, graph, store, source, model):
        self._graph, self._store, self._source, self._model = graph, store, source, model
        self._assembly = source._assembly
        self._authority = ResearchSourceAuthority(store)

    def invoke(self, cursor, config):
        if not isinstance(cursor, dict):
            raise ValueError('invalid research cursor')
        try:
            ident = ResearchSourceIdentity(cursor['session_id'], cursor['research_run_id'], cursor['graph_run_id'])
            clean = validate_research_cursor(cursor, ident)
            if not isinstance(config, dict) or config.get('configurable') != {'thread_id': 'research-' + ident.graph_run_id}:
                raise ValueError('invalid research thread')
            with self._assembly.execution_gate(ident):
                return self._graph.invoke(clean, config)
        except Exception:
            raise ValueError('research_graph_unavailable') from None

    def resume(self, identity):
        """Resume the server-selected checkpoint after fresh identity validation."""
        try:
            if type(identity) is not ResearchSourceIdentity:
                raise ValueError('invalid identity')
            initial_research_cursor(identity)  # strict bounded identity validation
            config = {'configurable': {'thread_id': 'research-' + identity.graph_run_id}}
            with self._assembly.execution_gate(identity):
                snapshot = self._fresh(identity)
                checkpoint = self._graph.get_state(config)
                if not checkpoint.values:
                    raise ValueError('research checkpoint unavailable')
                cursor = validate_research_cursor(checkpoint.values, identity)
                if not checkpoint.next and cursor['model_call_ids']:
                    lost = [item for item in snapshot.run.step_runs if item.error == 'model_result_unavailable']
                    if lost:
                        completed = [item.step_id for item in snapshot.run.step_runs if item.status == 'completed']
                        source = self._source_for_completed(identity, snapshot, completed)
                        return {**cursor, 'phase':'terminal', 'step_id':lost[0].step_id,
                                'completed_steps':completed, 'source_call_ids':[source.call_id] if source else [],
                                'model_call_ids':[]}
                    return self.node(cursor)
                return self._graph.invoke(None, config)
        except Exception:
            raise ValueError('research_graph_unavailable') from None

    def _fresh(self, ident):
        snapshot = self._authority.read(ident)
        valid, issues = validate_plan(snapshot.run.plan, snapshot.scope, snapshot.policy)
        if valid is None or issues:
            raise ValueError('invalid research plan')
        return snapshot

    def _source_result(self, ident, snapshot, *, allow_dispatch):
        arguments = {'query': snapshot.question, 'max_results': 1}
        existing = self._source.lookup_existing(ident, _OPERATION, arguments)
        if existing is None:
            if not allow_dispatch:
                raise ValueError('missing source binding')
            existing = self._source.call(ident, _OPERATION, arguments)
        return existing

    def _save_step(self, ident, step_id):
        with self._assembly.active_session(ident.session_id):
            snapshot = self._fresh(ident)
            self._store._require_current_authority_document()
            run = snapshot.run
            if run.status == 'planned':
                run = run.transition('running')
            if run.status != 'running':
                raise ValueError('research run not active')
            existing = {item.step_id: item for item in run.step_runs}.get(step_id)
            if existing is not None and existing.status == 'completed':
                return
            run = run.with_step_run(ResearchStepRun(step_id, status='completed'))
            if self._store.save_research_run(ident.session_id, run) is None:
                raise ValueError('research run missing')

    def _mark_partial(self, ident, step_id, error):
        with self._assembly.active_session(ident.session_id):
            current = self._fresh(ident).run
            self._store._require_current_authority_document()
            if current.status == 'planned':
                current = current.transition('running')
            if current.status not in ('running', 'partial'):
                raise ValueError('research run not active')
            existing = next((item for item in current.step_runs if item.step_id == step_id), None)
            if existing is None or existing.status != 'completed':
                current = current.with_step_run(ResearchStepRun(step_id, status='failed', error=error))
            if current.status == 'running':
                current = current.transition('partial')
            if self._store.save_research_run(ident.session_id, current) is None:
                raise ValueError('research run missing')

    def _source_for_completed(self, ident, snapshot, completed):
        tools = [s for s in snapshot.run.plan.steps if s.id in completed and s.kind == 'tool']
        if not tools:
            return None
        if any(step.tools != ('web_search',) for step in tools):
            raise ValueError('unsupported source')
        return self._source_result(ident, snapshot, allow_dispatch=False)

    @staticmethod
    def _verify_model_result(snapshot, source, result):
        if source is None or (not source.evidence and not source.facts):
            raise ValueError('verified source unavailable')
        analysis = ResearchAnalysis.from_dict(result.analysis)
        verification = validate_research_claims(analysis.claims, scope=snapshot.scope,
                                                facts=source.facts, artifacts=source.evidence)
        numeric = ClaimVerifier().verify(result.answer, snapshot.scope, source.facts, source.evidence, ())
        if verification.status == 'blocked' or numeric.status == 'blocked':
            raise ValueError('research verification failed')

    def node(self, cursor):
        ident = ResearchSourceIdentity(cursor['session_id'], cursor['research_run_id'], cursor['graph_run_id'])
        cursor = validate_research_cursor(cursor, ident)
        snapshot = self._fresh(ident)
        if any(item.status in ('failed', 'stopped', 'skipped') for item in snapshot.run.step_runs):
            raise ValueError('failed or stopped research step')
        completed = [s.step_id for s in snapshot.run.step_runs if s.status == 'completed']
        if any(step.id in completed and any(dep not in completed for dep in step.depends_on)
               for step in snapshot.run.plan.steps):
            raise ValueError('completed step has incomplete dependencies')
        source = self._source_for_completed(ident, snapshot, completed)
        if any(step.id in completed and step.kind in ('verify', 'answer') for step in snapshot.run.plan.steps):
            if source is None or not (source.evidence or source.facts):
                raise ValueError('verified source unavailable')
        source_ids = [source.call_id] if source else []
        model_ids = []
        answers = [s for s in snapshot.run.plan.steps if s.id in completed and s.kind == 'answer']
        for answer in answers:
            try:
                result = self._model.lookup_existing(ident, step_id=answer.id, source_call_ids=source_ids)
            except ModelResultUnavailable:
                self._mark_partial(ident, answer.id, 'model_result_unavailable')
                return {**cursor, 'phase':'terminal', 'step_id':answer.id,
                        'completed_steps':[item for item in completed if item != answer.id],
                        'source_call_ids':source_ids, 'model_call_ids':model_ids}
            if result is None:
                raise ValueError('model binding unavailable')
            self._verify_model_result(snapshot, source, result)
            model_ids.append(result.call_id)
        if (any(item not in completed for item in cursor['completed_steps']) or
                any(item not in source_ids for item in cursor['source_call_ids']) or
                any(item not in model_ids for item in cursor['model_call_ids']) or
                (cursor['phase'] == 'terminal' and snapshot.run.status not in ('partial', 'completed'))):
            raise ValueError('untrusted checkpoint references')
        if snapshot.run.status in ('partial', 'completed'):
            return {**cursor, 'phase':'terminal', 'step_id':None, 'completed_steps':completed,
                    'source_call_ids':source_ids, 'model_call_ids':model_ids}
        if snapshot.run.status not in ('planned', 'running'):
            raise ValueError('research run unavailable')
        ready = [s for s in snapshot.run.plan.steps if s.id not in completed and all(d in completed for d in s.depends_on)]
        if not ready:
            raise ValueError('research dependencies unavailable')
        step = ready[0]
        if step.kind == 'tool' and step.tools == ('web_search',):
            source = self._source_result(ident, snapshot, allow_dispatch=True)
            source_ids = [source.call_id]
        elif step.kind == 'verify' and source is not None:
            if not source.evidence and not source.facts:
                raise ValueError('verified source unavailable')
        elif step.kind == 'answer' and source is not None:
            try:
                result = self._model.lookup_existing(ident, step_id=step.id, source_call_ids=source_ids)
            except ModelResultUnavailable:
                self._mark_partial(ident, step.id, 'model_result_unavailable')
                return {**cursor, 'phase':'terminal', 'step_id':step.id, 'completed_steps':completed,
                        'source_call_ids':source_ids, 'model_call_ids':model_ids}
            if result is None:
                try:
                    result = self._model.synthesize(ident, step_id=step.id, source_call_ids=source_ids)
                except ResearchModelBudgetExhausted:
                    self._mark_partial(ident, step.id, 'model_budget_exhausted')
                    return {**cursor, 'phase':'terminal', 'step_id':step.id, 'completed_steps':completed,
                            'source_call_ids':source_ids, 'model_call_ids':model_ids}
            model_ids = [result.call_id]
            self._verify_model_result(snapshot, source, result)
        else:
            self._mark_partial(ident, step.id, 'unsupported_research_step')
            return {**cursor, 'phase':'terminal', 'step_id':step.id, 'completed_steps':completed,
                    'source_call_ids':source_ids, 'model_call_ids':model_ids}
        self._save_step(ident, step.id)
        completed.append(step.id)
        if len(completed) == len(snapshot.run.plan.steps):
            with self._assembly.active_session(ident.session_id):
                current = self._fresh(ident).run
                self._store._require_current_authority_document()
                # Slice 2 has no canonical answer projection; never overclaim completion.
                if current.status == 'running':
                    self._store.save_research_run(ident.session_id, current.transition('partial'))
            return {**cursor, 'phase':'terminal', 'step_id':None, 'completed_steps':completed,
                    'source_call_ids':source_ids, 'model_call_ids':model_ids}
        return {**cursor, 'phase':'running', 'step_id':step.id, 'completed_steps':completed,
                'source_call_ids':source_ids, 'model_call_ids':model_ids}


def build_research_graph(*, checkpointer, store, source_broker, model_broker):
    if (checkpointer is None or type(store) is not ChatStore or type(source_broker) is not ResearchSourceBroker
            or type(model_broker) is not ResearchModelBroker or model_broker._assembly is not source_broker._assembly
            or source_broker._assembly._store is not store):
        raise ValueError('trusted research assembly required')
    executor = _ResearchGraph(None, store, source_broker, model_broker)
    builder = StateGraph(ResearchCursor)
    builder.add_node('execute', executor.node)
    builder.add_edge(START, 'execute')
    builder.add_conditional_edges('execute', lambda state: 'end' if state['phase'] == 'terminal' else 'next',
                                  {'end': END, 'next': 'execute'})
    executor._graph = builder.compile(checkpointer=checkpointer)
    return executor
