import json
import pytest
from tests.unit.test_research_source_broker_call import build_rig, OPERATION, rows_count


def test_relevant_supplement_is_explicitly_unsupported_without_dispatch(tmp_path, monkeypatch):
    rig = build_rig(tmp_path, monkeypatch)
    with open(rig.store.path, encoding='utf-8') as f:
        data = json.load(f)
    data['supplements']['grant'] = {'research_run_id': 'research'}
    with open(rig.store.path, 'w', encoding='utf-8') as f:
        json.dump(data, f)
    with pytest.raises(ValueError, match='^authorization_refs_unavailable$'):
        rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    assert rig.dispatch == []
    assert rows_count(rig) == 0
