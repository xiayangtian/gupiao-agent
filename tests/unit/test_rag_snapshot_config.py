import pytest
from financial_report_fetcher.rag.config import RagConfig


def test_snapshot_limits_defaults():
    cfg = RagConfig()
    assert cfg.snapshot_limits().batch_size == 256
    assert cfg.snapshot_limits().min_free_bytes == 1073741824


@pytest.mark.parametrize('key,value', [('snapshot_batch_size', 0), ('snapshot_batch_size', 1001),
                                       ('snapshot_min_free_bytes', -1), ('snapshot_copy_timeout_seconds', True),
                                       ('snapshot_max_payload_bytes', '100')])
def test_snapshot_limits_reject_invalid_values(key, value):
    with pytest.raises(ValueError):
        RagConfig(**{key: value})
