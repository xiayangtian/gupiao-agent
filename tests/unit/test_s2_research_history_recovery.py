"""A genuinely interrupted research run resumes with its original authority."""
import asyncio
import json
from threading import Event
from unittest.mock import Mock

import webapp.server as server
from webapp.agent_graph import request_contract
from webapp.chat_models import IntentDecision, Scope, ToolPolicy
from webapp.chat_store import ChatStore
from webapp.research_agent import ResearchAgent
from webapp.research_executor import ResearchExecutor
from webapp.source_runtime import SourceCall, SourceResult


def test_research_resume_keeps_interrupted_run_authority(tmp_path, monkeypatch):
    store = ChatStore(str(tmp_path / 'sessions.json'))
    monkeypatch.setattr(server, 'chat_store', store)
    session_id = store.create_session()['id']
    scope = Scope.company_only('601288', 'Synthetic', ['601288:2024-12-31:annual'])
    policy = ToolPolicy('research_task')
    intent = IntentDecision('research_task', 'high', True)
    question = '研究合成公司2024年财报'
    stopped = Event()
    stopped.set()
    agent = ResearchAgent(executor=ResearchExecutor({}),
                          persist=lambda run: store.save_research_run(session_id, run))
    original = agent.run(question, scope, intent, policy, stop_event=stopped, emit=lambda _: None)
    assert original.status == 'stopped'
    assert original.research_run_id
    store.append_turn(session_id, question=question, run=original)
    saved = store.get_research_run(session_id, original.research_run_id)
    assert saved.status == 'stopped'
    assert saved.plan.scope == scope

    contract = Mock(side_effect=AssertionError('resume rebuilt new-request contract'))
    monkeypatch.setattr(server, 'build_source_contract', contract)
    monkeypatch.setattr(request_contract, 'build_source_contract', contract)
    monkeypatch.setattr(server.RagConfig, 'load', staticmethod(lambda: server.RagConfig(
        web_search=True, mcp_tools=True, mcp_max_tool_calls=8)))
    external = []
    attempts = []

    class SyntheticRag:
        def answer_stream(self, question, **kwargs):
            runtime = kwargs['source_runtime']
            for call in (SourceCall('tencent', 'quote', 'market', {'symbol': '601288'}),
                         SourceCall('web', 'search', 'web', {'query': 'synthetic'})):
                result = runtime.call(call, lambda: external.append(call.provider) or SourceResult(
                    'fake', call.provider, call.operation, call.category, 'success'))
                attempts.append(result.status)
            yield {'type': 'error', 'error': 'synthetic local evidence unavailable'}

    monkeypatch.setattr(server, 'rag_qa', SyntheticRag())

    async def resume():
        request = Mock()
        async def connected():
            return False
        request.is_disconnected = connected
        response = await server.resume_research_run(
            original.research_run_id, server.ResumeResearchRequest(session_id=session_id), request)
        return ''.join([chunk async for chunk in response.body_iterator])

    text = asyncio.run(resume())
    events = [json.loads(line[6:]) for line in text.splitlines() if line.startswith('data: ')]
    result = next(event['run'] for event in events if 'run' in event and 'content' in event['run'])
    reopened = ChatStore(str(tmp_path / 'sessions.json'))
    persisted = reopened.get_research_run(session_id, original.research_run_id)
    assert contract.call_count == 0
    assert attempts == ['unavailable', 'unavailable']
    assert external == []
    assert result['scope'] == scope.to_dict()
    assert result['tool_policy'] == policy.to_dict()
    assert result['research_run_id'] == original.research_run_id
    assert persisted.plan.scope == scope
    assert persisted.status == result['status']
    assert any(message.get('run') == result for message in reopened.get_session(session_id)['messages'])
