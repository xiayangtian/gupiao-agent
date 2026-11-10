import math
import threading
from concurrent.futures import ThreadPoolExecutor
import pytest


def test_qwen_lazy_query_and_document_encoding(monkeypatch, tmp_path):
    from financial_report_fetcher.rag.qwen_embedding import QwenEmbedder, QUERY_INSTRUCTION
    calls, constructors = [], []
    class Fake:
        def __init__(self, path, **kw):
            constructors.append((path, kw))
            self.max_seq_length = None
        def encode(self, texts, **kw):
            calls.append((list(texts), kw))
            return [[1.0] + [0.0] * 1023 for _ in texts]
    emb = QwenEmbedder(str(tmp_path), model_factory=Fake, device='cpu')
    assert constructors == [] and emb.state == 'available'
    assert len(emb.embed_documents(['合成报告'])[0]) == 1024
    assert emb.state == 'ready'
    assert emb.embed_query('营业收入')[0] == 1.0
    assert calls[0][0] == ['Synthetic embedding validation.']
    assert calls[1][0] == ['合成报告']
    assert calls[2][0] == [f'Instruct: {QUERY_INSTRUCTION}\nQuery: 营业收入']
    assert constructors[0][1]['local_files_only'] is True
    assert constructors[0][1]['trust_remote_code'] is False
    assert calls[0][1]['normalize_embeddings'] is True
    assert len(constructors) == 1


def test_real_loader_verifies_assets_before_loading(tmp_path, monkeypatch):
    from financial_report_fetcher.rag.qwen_embedding import QwenEmbedder
    from financial_report_fetcher.rag import model_assets
    called = []
    def reject(path):
        called.append(path)
        raise ValueError('model assets incomplete')
    monkeypatch.setattr(model_assets, 'verify_qwen_model', reject)
    with pytest.raises(ValueError, match='model assets incomplete'):
        QwenEmbedder(str(tmp_path), device='cpu').embed_query('合成')
    assert called == [str(tmp_path)]


def test_qwen_parallel_calls_load_once(tmp_path):
    from financial_report_fetcher.rag.qwen_embedding import QwenEmbedder
    count = []
    class Fake:
        def __init__(self, *args, **kwargs): count.append(1)
        def encode(self, texts, **kwargs): return [[1.0] + [0.0]*1023 for _ in texts]
    emb = QwenEmbedder(str(tmp_path), model_factory=Fake, device='cpu')
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert len(list(pool.map(emb.embed_query, ['一', '二', '三', '四']))) == 4
    assert len(count) == 1


@pytest.mark.parametrize('value', ['', '  ', None])
def test_qwen_rejects_blank_input(tmp_path, value):
    from financial_report_fetcher.rag.qwen_embedding import QwenEmbedder
    with pytest.raises(ValueError):
        QwenEmbedder(str(tmp_path), device='cpu').embed_query(value)


def test_qwen_normalizes_low_precision_provider_output(tmp_path):
    from financial_report_fetcher.rag.qwen_embedding import QwenEmbedder
    class Fake:
        def __init__(self, *args, **kwargs): pass
        def encode(self, texts, **kwargs): return [[1.0033] + [0.0]*1023]
    vector = QwenEmbedder(str(tmp_path), model_factory=Fake, device='cpu').embed_query('合成')
    assert math.isclose(sum(v*v for v in vector), 1.0, abs_tol=1e-7)


@pytest.mark.parametrize('vector', [[0.0]*1024, [float('nan')]*1024, [1.0]])
def test_qwen_rejects_invalid_vectors(tmp_path, vector):
    from financial_report_fetcher.rag.qwen_embedding import QwenEmbedder
    class Fake:
        def __init__(self, *args, **kwargs): pass
        def encode(self, texts, **kwargs): return [vector]
    embedder = QwenEmbedder(str(tmp_path), model_factory=Fake, device='cpu')
    with pytest.raises(ValueError):
        embedder.embed_query('合成')
    assert embedder.state == 'error'
