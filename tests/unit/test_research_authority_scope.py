import hashlib
import json
import time
import pytest
from webapp.chat_models import IntentDecision, Scope, ToolPolicy
from webapp.chat_store import ChatStore
from webapp.research_models import ResearchPlan, ResearchRun, ResearchStep
from webapp.research_source_authority import ResearchSourceAuthority, ResearchSourceIdentity


@pytest.fixture
def authority_fixture(tmp_path):
    store = ChatStore(str(tmp_path / 'chat.json'))
    sid = store.create_session()['id']
    scope = Scope.company_only('601288', '测试')
    plan = ResearchPlan('研究', scope, (ResearchStep('get', 'retrieve', '检索'),), ('核对',))
    run = ResearchRun.new(plan, run_id='research')
    store.save_research_run(sid, run)
    resume = {'question': '研究', 'scope': scope.to_dict(),
              'intent_decision': IntentDecision(intent='research_task').to_dict(),
              'tool_policy': ToolPolicy(intent='research_task').to_dict(),
              'history_count': 0, 'history_digest': hashlib.sha256(b'[]').hexdigest()}
    assert store.save_graph_run_context(sid, 'graph', {'deadline_at': time.time() + 3600, 'resume': resume}, research_run_id=run.id)
    return store, ResearchSourceIdentity(sid, 'research', 'graph')


def test_authority_rejects_fresh_revocation(authority_fixture):
    store, identity = authority_fixture
    authority = ResearchSourceAuthority(store)
    assert authority.read(identity)
    with open(store.path, encoding='utf-8') as f:
        data = json.load(f)
    data['sessions'] = []
    with open(store.path, 'w', encoding='utf-8') as f:
        json.dump(data, f)
    assert store.get_session(identity.session_id) is not None
    with pytest.raises(ValueError):
        authority.read(identity)


@pytest.mark.parametrize('change', ['expired', 'wrong_owner', 'cancelled', 'malformed_context'])
def test_authority_rejects_invalid_durable_state(authority_fixture, change):
    store, identity = authority_fixture
    with open(store.path, encoding='utf-8') as f:
        data = json.load(f)
    if change == 'expired':
        data['graph_run_contexts']['graph']['context']['deadline_at'] = 1
    elif change == 'wrong_owner':
        data['graph_run_contexts']['graph']['session_id'] = 'other'
    elif change == 'cancelled':
        data['research_cancellations'] = {'graph': {'session_id': identity.session_id, 'research_run_id': 'research'}}
    else:
        data['graph_run_contexts']['graph']['context']['resume'] = {}
    with open(store.path, 'w', encoding='utf-8') as f:
        json.dump(data, f)
    with pytest.raises(ValueError):
        ResearchSourceAuthority(store).read(identity)


def test_duplicate_mapping_and_supplement_fail_closed(authority_fixture):
    store, identity = authority_fixture
    authority = ResearchSourceAuthority(store)
    with open(store.path, encoding='utf-8') as f:
        data = json.load(f)
    data['graph_run_contexts']['second'] = data['graph_run_contexts']['graph']
    with open(store.path, 'w', encoding='utf-8') as f:
        json.dump(data, f)
    with pytest.raises(ValueError):
        authority.read(identity)
    del data['graph_run_contexts']['second']
    data['supplements']['sample'] = {'research_run_id': 'research', 'status': 'approved'}
    with open(store.path, 'w', encoding='utf-8') as f:
        json.dump(data, f)
    with pytest.raises(ValueError):
        authority.read(identity)
