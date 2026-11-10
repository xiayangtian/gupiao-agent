"""Real v2 adapter products exercise the complete UTF-8 envelope limit."""
import json

import pytest

from tests.unit.test_research_source_broker_call import OPERATION, bindings, build_rig
from webapp.research_source_adapters import derive_tavily_product
from webapp.research_source_broker import ResearchSourceError
from webapp.source_call_ledger import SQLiteSourceCallLedger


def rows(content):
    return [{'url': 'https://example.test/' + str(i) + '/' + 'a' * 1900,
             'title': '标题' * 150, 'content': content, 'published_date': '2026-01-01'}
            for i in range(5)]


@pytest.mark.parametrize('content,oversize', [('中' * 400, False), ('😀' * 1200, True)])
def test_real_64k_limit_uses_consistent_multiline_projection(tmp_path, monkeypatch, content, oversize):
    rig = build_rig(tmp_path, monkeypatch)
    rig.rows = lambda *args: rows(content)
    measured = []
    original = SQLiteSourceCallLedger.research_envelope_bytes
    def measure(envelope):
        product = derive_tavily_product(envelope['source_rows'], fetched_at=envelope['fetched_at'])
        assert [e.to_dict() for e in product.evidence] == envelope['evidence']
        assert [list(x) for x in product.locators] == envelope['locators']
        measured.append((original(envelope), len(json.dumps(envelope, ensure_ascii=False, sort_keys=True, separators=(',', ':')))))
        return measured[-1][0]
    monkeypatch.setattr(SQLiteSourceCallLedger, 'research_envelope_bytes', staticmethod(measure))
    if oversize:
        with pytest.raises(ResearchSourceError, match='evidence_too_large'):
            rig.broker.call(rig.identity, OPERATION, {'query': '业绩', 'max_results': 5})
        assert not bindings(rig)
        assert measured[0][0] > 65536
    else:
        result = rig.broker.call(rig.identity, OPERATION, {'query': '业绩', 'max_results': 5})
        assert rig.broker.restore(rig.identity, result.call_id) == result
        assert measured[0][0] <= 65536
    assert len(rig.dispatch) == 1


@pytest.mark.parametrize('character', ['中', '😀'])
def test_byte_limit_not_character_count(tmp_path, monkeypatch, character):
    rig = build_rig(tmp_path, monkeypatch)
    rig.rows = lambda *args: [{'url': 'https://example.test/a', 'title': 'title',
                              'content': character * 1200, 'published_date': ''}]
    measured = []
    original = SQLiteSourceCallLedger.research_envelope_bytes
    def measure(envelope):
        product = derive_tavily_product(envelope['source_rows'], fetched_at=envelope['fetched_at'])
        assert [e.to_dict() for e in product.evidence] == envelope['evidence']
        assert [list(x) for x in product.locators] == envelope['locators']
        measured.append((original(envelope), len(json.dumps(envelope, ensure_ascii=False, sort_keys=True, separators=(',', ':')))))
        return measured[-1][0]
    monkeypatch.setattr(SQLiteSourceCallLedger, 'research_envelope_bytes', staticmethod(measure))
    monkeypatch.setattr(SQLiteSourceCallLedger, 'RESEARCH_BINDING_MAX_BYTES', 5000)
    with pytest.raises(ResearchSourceError, match='evidence_too_large'):
        rig.broker.call(rig.identity, OPERATION, {'query': '业绩'})
    assert measured[0][1] < 5000 < measured[0][0]
    assert not bindings(rig) and len(rig.dispatch) == 1
