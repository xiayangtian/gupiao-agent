import hashlib
import json
from pathlib import Path
import pytest


def test_prepare_model_uses_fixed_revision_and_checks_hash(tmp_path, monkeypatch):
    from financial_report_fetcher.rag import model_assets as assets
    content = b'synthetic weight'
    sha = hashlib.sha256(content).hexdigest()
    monkeypatch.setattr(assets, 'WEIGHT_SHA256', sha)
    monkeypatch.setattr(assets, 'WEIGHT_SIZE', len(content))
    monkeypatch.setattr(assets, 'FILE_GIT_BLOBS', {})
    monkeypatch.setattr(assets, 'TOKENIZER_SHA256', hashlib.sha256(b'{}').hexdigest())
    calls = []
    def download(**kwargs):
        calls.append(kwargs)
        path = tmp_path / 'cache' / 'snapshot'
        (path / '1_Pooling').mkdir(parents=True)
        for name in assets.REQUIRED_FILES:
            dest = path / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content if name == 'model.safetensors' else b'{}')
        return str(path)
    path = assets.prepare_qwen_model(str(tmp_path / 'cache'), downloader=download)
    assert calls[0]['revision'] == assets.MODEL_REVISION
    assert Path(path, 'model.safetensors').read_bytes() == content
    assert assets.verify_qwen_model(path)
    Path(path, 'model.safetensors').write_bytes(b'bad')
    with pytest.raises(ValueError):
        assets.verify_qwen_model(path)


def test_missing_model_is_not_available(tmp_path):
    from financial_report_fetcher.rag.model_assets import verify_qwen_model
    with pytest.raises(ValueError):
        verify_qwen_model(str(tmp_path))
