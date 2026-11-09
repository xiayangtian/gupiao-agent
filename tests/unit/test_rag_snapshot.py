"""Snapshot coordination tests: synthetic temporary directories only."""
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from financial_report_fetcher.rag.snapshot import SnapshotCoordinator
from financial_report_fetcher.rag.snapshot_models import (
    SnapshotBusyError, SnapshotDescriptor, SnapshotLimits, SnapshotUnavailableError, SnapshotWriteError,
)


def descriptor():
    generation = uuid.uuid4().hex
    return SnapshotDescriptor(
        generation=generation, parent_generation=None, collection='gpv2_' + generation,
        created_at='2026-11-09T00:00:00Z', manifest={}, embedding_model='synthetic',
        embedding_dimension=None, record_count=0, records_sha256='0' * 64,
    )


def test_corrupt_descriptor_never_falls_back(tmp_path):
    root = tmp_path / '.snapshots-v2'
    root.mkdir()
    (root / 'active.json').write_text('{broken', encoding='utf-8')
    coordinator = SnapshotCoordinator(str(root), limits=SnapshotLimits())
    try:
        with pytest.raises(SnapshotUnavailableError):
            with coordinator.read():
                pass
    finally:
        coordinator.close()
    assert not (root / 'chroma').exists()


def test_descriptor_publish_roundtrip_and_lease_keeps_old_version(tmp_path):
    coordinator = SnapshotCoordinator(str(tmp_path), limits=SnapshotLimits())
    try:
        old = descriptor()
        coordinator.publish(old)
        with coordinator.read() as pinned:
            new = descriptor()
            coordinator.publish(new)
            assert pinned.generation == old.generation
            with coordinator.read() as current:
                assert current.generation == new.generation
        assert json.loads((tmp_path / 'active.json').read_text())['generation'] == new.generation
    finally:
        coordinator.close()


def test_owner_lock_blocks_other_process_until_last_same_process_close(tmp_path):
    one = SnapshotCoordinator(str(tmp_path), limits=SnapshotLimits())
    two = SnapshotCoordinator(str(tmp_path), limits=SnapshotLimits())
    script = '''import sys\nfrom financial_report_fetcher.rag.snapshot import SnapshotCoordinator\nfrom financial_report_fetcher.rag.snapshot_models import SnapshotLimits, SnapshotBusyError\ntry:\n c=SnapshotCoordinator(sys.argv[1], limits=SnapshotLimits()); c.close()\nexcept SnapshotBusyError:\n sys.exit(23)\n'''
    def child():
        return subprocess.run([sys.executable, '-c', script, str(tmp_path)], check=False).returncode
    try:
        assert child() == 23
        one.close()
        assert child() == 23
    finally:
        two.close()
    assert child() == 0


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='requires fork')
def test_owner_lock_rejects_inherited_registry_after_fork(tmp_path):
    script = '''import os,sys\nfrom financial_report_fetcher.rag.snapshot import SnapshotCoordinator\nfrom financial_report_fetcher.rag.snapshot_models import SnapshotLimits, SnapshotBusyError, SnapshotUnavailableError\nowner=SnapshotCoordinator(sys.argv[1], limits=SnapshotLimits())\npid=os.fork()\nif pid == 0:\n try:\n  with owner.read(): os._exit(3)\n except SnapshotUnavailableError: pass\n try: SnapshotCoordinator(sys.argv[1], limits=SnapshotLimits())\n except SnapshotBusyError: os._exit(0)\n except BaseException: os._exit(2)\n os._exit(1)\n_,status=os.waitpid(pid,0)\nowner.close()\nsys.exit(os.waitstatus_to_exitcode(status))\n'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path)], timeout=10, check=False)
    assert result.returncode == 0


@pytest.mark.parametrize('raw', [
    '{"generation":"a","generation":"b"}',
    '{"generation":NaN}',
    '[]',
])
def test_descriptor_rejects_duplicate_keys_nonfinite_and_wrong_shape(tmp_path, raw):
    (tmp_path / 'active.json').write_text(raw, encoding='utf-8')
    coordinator = SnapshotCoordinator(str(tmp_path), limits=SnapshotLimits())
    try:
        with pytest.raises(SnapshotUnavailableError):
            with coordinator.read():
                pass
    finally:
        coordinator.close()


def test_descriptor_checksum_tampering_is_rejected(tmp_path):
    coordinator = SnapshotCoordinator(str(tmp_path), limits=SnapshotLimits())
    try:
        coordinator.publish(descriptor())
        path = tmp_path / 'active.json'
        record = json.loads(path.read_text())
        record['manifest']['changed'] = True
        path.write_text(json.dumps(record))
        with pytest.raises(SnapshotUnavailableError):
            with coordinator.read():
                pass
    finally:
        coordinator.close()


def test_descriptor_replace_failure_keeps_old_version(tmp_path, monkeypatch):
    import financial_report_fetcher.rag.snapshot as module
    coordinator = SnapshotCoordinator(str(tmp_path), limits=SnapshotLimits())
    try:
        previous = descriptor()
        coordinator.publish(previous)
        monkeypatch.setattr(module.os, 'replace', lambda *args: (_ for _ in ()).throw(OSError('failed')))
        with pytest.raises(SnapshotWriteError):
            coordinator.publish(descriptor())
        with coordinator.read() as current:
            assert current.generation == previous.generation
    finally:
        coordinator.close()


def test_descriptor_directory_fsync_failure_reports_committed(tmp_path, monkeypatch, caplog):
    import financial_report_fetcher.rag.snapshot as module
    coordinator = SnapshotCoordinator(str(tmp_path), limits=SnapshotLimits())
    try:
        coordinator.publish(descriptor())
        next_version = descriptor()
        real_fsync = module.os.fsync
        calls = 0
        def fail_directory(fd):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError('directory fsync failed')
            return real_fsync(fd)
        monkeypatch.setattr(module.os, 'fsync', fail_directory)
        coordinator.publish(next_version)
        with coordinator.read() as current:
            assert current.generation == next_version.generation
        assert 'durability' in caplog.text
    finally:
        coordinator.close()


def test_descriptor_unconfirmable_after_replace_poisons_owner(tmp_path, monkeypatch):
    coordinator = SnapshotCoordinator(str(tmp_path), limits=SnapshotLimits())
    try:
        coordinator.publish(descriptor())
        monkeypatch.setattr(coordinator, '_load', lambda: (_ for _ in ()).throw(SnapshotUnavailableError('unreadable')))
        with pytest.raises(SnapshotUnavailableError):
            coordinator.publish(descriptor())
        assert coordinator._owner.poisoned
        with pytest.raises(SnapshotUnavailableError):
            coordinator.publish(descriptor())
    finally:
        coordinator.close()


def test_owner_rejects_lock_symlink(tmp_path):
    (tmp_path / 'writer.lock').symlink_to(tmp_path / 'elsewhere')
    with pytest.raises(SnapshotUnavailableError):
        SnapshotCoordinator(str(tmp_path), limits=SnapshotLimits())
    assert not (tmp_path / 'elsewhere').exists()


def test_owner_cannot_close_last_reference_with_active_lease(tmp_path):
    coordinator = SnapshotCoordinator(str(tmp_path), limits=SnapshotLimits())
    coordinator.publish(descriptor())
    with coordinator.read():
        with pytest.raises(SnapshotUnavailableError):
            coordinator.close()
    coordinator.close()


def test_replacement_embedding_failure_keeps_published_records(tmp_path):
    from financial_report_fetcher.rag.chunking import Chunk
    from financial_report_fetcher.rag.store import RagStore

    class Embedder:
        fail = False
        def embed(self, texts):
            if self.fail:
                raise RuntimeError('synthetic embedding failure')
            return [[1.0, 0.0, 0.0] for _ in texts]

    embedder = Embedder()
    store = RagStore(str(tmp_path), embedder)
    store.initialize_snapshot(confirm_offline=True, embedding_model='synthetic')
    rid = '600900:2025-12-31:annual'
    old_chunk = Chunk(rid, 'pdf', 'old', 'section', 1, 0)
    prepared = store.prepare_replacement([old_chunk], report_id=rid, source='pdf')
    store.replace(prepared, manifest={rid: {'pdf_hash': 'old', 'pdf_chunks': 1}})
    embedder.fail = True
    with pytest.raises(RuntimeError):
        store.prepare_replacement([Chunk(rid, 'pdf', 'new', 'section', 1, 0)],
                                  report_id=rid, source='pdf')
    embedder.fail = False
    assert store.count_source_chunks(rid, 'pdf') == 1
    assert [item['text'] for item in store.query('query')] == ['old']
    assert store.read_manifest()[rid]['pdf_hash'] == 'old'
    store.close()


def test_descriptor_symlink_is_not_followed(tmp_path):
    target = tmp_path / 'other.json'
    target.write_text('{}')
    (tmp_path / 'active.json').symlink_to(target)
    coordinator = SnapshotCoordinator(str(tmp_path), limits=SnapshotLimits())
    try:
        with pytest.raises(SnapshotUnavailableError):
            with coordinator.read():
                pass
    finally:
        coordinator.close()
