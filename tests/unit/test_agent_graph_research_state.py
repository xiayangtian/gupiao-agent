import copy
import pytest

from webapp.research_source_authority import ResearchSourceIdentity


def cursor():
    return {'version': 1, 'session_id': 's1', 'research_run_id': 'r1', 'graph_run_id': 'g1',
            'phase': 'running', 'step_id': 'step1', 'completed_steps': [],
            'source_call_ids': [], 'model_call_ids': []}


def test_cursor_validated_as_detached_closed_control_data():
    from webapp.agent_graph.research_state import validate_research_cursor
    value = cursor()
    result = validate_research_cursor(value, ResearchSourceIdentity('s1', 'r1', 'g1'))
    result['completed_steps'].append('step1')
    assert value['completed_steps'] == []


@pytest.mark.parametrize('field,value', [('version', True), ('phase', 'completed'), ('step_id', '../bad'),
                                         ('source_call_ids', ['a', 'a']), ('model_call_ids', ['contains spaces'])])
def test_cursor_rejects_invalid_fields(field, value):
    from webapp.agent_graph.research_state import validate_research_cursor
    data = cursor(); data[field] = value
    with pytest.raises(ValueError):
        validate_research_cursor(data, ResearchSourceIdentity('s1', 'r1', 'g1'))


def test_cursor_rejects_cross_owner_extra_fields_and_reference_regression():
    from webapp.agent_graph.research_state import validate_research_cursor
    identity = ResearchSourceIdentity('s1', 'r1', 'g1')
    data = cursor(); data['question'] = 'private content'
    with pytest.raises(ValueError): validate_research_cursor(data, identity)
    with pytest.raises(ValueError): validate_research_cursor(cursor(), ResearchSourceIdentity('s2', 'r1', 'g1'))
    old = cursor(); old['source_call_ids'] = ['call1']
    with pytest.raises(ValueError): validate_research_cursor(cursor(), identity, previous=old)
