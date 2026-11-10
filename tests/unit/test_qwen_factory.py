from financial_report_fetcher.rag.config import RagConfig
from financial_report_fetcher.rag.embedding import LocalEmbedder
from financial_report_fetcher.rag.qwen_embedding import MODEL_ID, MODEL_REVISION, QwenEmbedder


def test_factory_keeps_old_backend_and_constructs_local_qwen(tmp_path):
    from financial_report_fetcher.rag.embedding import build_embedder
    assert isinstance(build_embedder(RagConfig()), LocalEmbedder)
    cfg = RagConfig(embedding_backend='sentence_transformers', embedding_model=MODEL_ID,
                    embedding_revision=MODEL_REVISION, embedding_model_path=str(tmp_path))
    model = build_embedder(cfg)
    assert isinstance(model, QwenEmbedder)
    assert model.model_path == str(tmp_path)
    assert model._model is None
