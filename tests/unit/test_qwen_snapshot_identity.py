import pytest
from financial_report_fetcher.rag.config import RagConfig
from financial_report_fetcher.rag.qwen_embedding import MODEL_ID, MODEL_REVISION


def test_qwen_identity_freezes_model_and_encoding_contract():
    cfg = RagConfig(embedding_backend='sentence_transformers', embedding_model=MODEL_ID,
                    embedding_revision=MODEL_REVISION, embedding_max_length=2048)
    identity = cfg.embedding_identity()
    for part in ('sentence_transformers', MODEL_ID, MODEL_REVISION, '1024', '2048', 'query-v1', 'normalized'):
        assert part in identity
    assert RagConfig(embedding_model='old').embedding_identity() == 'old'
    changed = RagConfig(embedding_backend='sentence_transformers', embedding_model=MODEL_ID,
                        embedding_revision=MODEL_REVISION, embedding_max_length=1024)
    assert changed.embedding_identity() != identity


def test_qwen_backend_rejects_mislabeled_model():
    with pytest.raises(ValueError):
        RagConfig(embedding_backend='sentence_transformers', embedding_model='not-qwen',
                  embedding_revision=MODEL_REVISION)


def test_qwen_unverified_revision_is_rejected():
    with pytest.raises(ValueError):
        RagConfig(embedding_backend='sentence_transformers', embedding_model=MODEL_ID,
                  embedding_revision='a' * 40)


def test_unknown_backend_is_rejected():
    with pytest.raises(ValueError):
        RagConfig(embedding_backend='unknown')
