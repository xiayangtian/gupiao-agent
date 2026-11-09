import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import pytest
from financial_report_fetcher.trusted_metadata import MetadataStore
from financial_report_fetcher.trusted_metadata_models import Claim, StaleRevision, StorageError

H = 'sha256:' + 'a'*64
ACTOR = 'local-uid:1000'
C = Claim('cn-stock:600519', 'annual', '2025-01-01', '2025-12-31', 'annual')

def setup(db):
    with MetadataStore(db) as s:
        a = s.create_asset(pdf_hash=H, basename='a.pdf', expected_locator_version=0, operation_id='create', actor=ACTOR, reason='create').asset
        s.confirm(asset_id=a.asset_id, claim=C, expected_revision=0, expected_hash=H, operation_id='confirm', actor=ACTOR, reason='confirm')
        return a

def test_revoke_two_connections_same_revision(tmp_path):
    db = tmp_path/'m.sqlite3'
    a = setup(db)
    barrier = Barrier(2)
    def compete(i):
        with MetadataStore(db) as s:
            barrier.wait(timeout=5)
            try:
                s.revoke(asset_id=a.asset_id, expected_revision=1, expected_hash=H, operation_id=f'race{i}', actor=ACTOR, reason='revoke')
                return 'success'
            except StaleRevision:
                return 'stale'
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(compete, (1,2))) == ['stale','success']
    with MetadataStore(db) as s:
        assert [r.status for r in s.list_revisions(a.asset_id)] == ['confirmed','revoked']
        events = [e for e in s.list_audit() if e.operation_id.startswith('race')]
        assert sorted(e.outcome for e in events) == ['rejected','success']
        assert [e.error_code for e in events if e.outcome == 'rejected'] == ['StaleRevision']

def test_commit_failure_rolls_back_real_transaction(tmp_path):
    db = tmp_path/'m.sqlite3'
    a = setup(db)
    class CommitFault:
        def __init__(self, real):
            self.real = real
            self.failed = False
            self.rolled_back = False
        @property
        def in_transaction(self): return self.real.in_transaction
        def execute(self, sql, *args):
            if sql == 'COMMIT' and not self.failed:
                assert self.real.in_transaction
                self.failed = True
                raise sqlite3.OperationalError('injected commit fault')
            if sql == 'ROLLBACK':
                assert self.real.in_transaction
                self.rolled_back = True
            return self.real.execute(sql, *args)
        def close(self): self.real.close()
    with MetadataStore(db) as s:
        proxy = CommitFault(s.connection)
        s.connection = proxy
        with pytest.raises(StorageError):
            s.revoke(asset_id=a.asset_id, expected_revision=1, expected_hash=H, operation_id='fault', actor=ACTOR, reason='revoke')
        assert proxy.failed and proxy.rolled_back and not proxy.real.in_transaction
    with MetadataStore(db) as s:
        assert len(s.list_revisions(a.asset_id)) == 1
        assert s.list_audit(operation_id='fault') == ()
        assert s.connection.execute("select count(*) from operations where operation_id='fault'").fetchone()[0] == 0

def test_begin_timeout_is_storage_error(tmp_path):
    db = tmp_path/'m.sqlite3'
    a = setup(db)
    with MetadataStore(db, timeout=0) as s, sqlite3.connect(db, isolation_level=None) as lock:
        lock.execute('BEGIN IMMEDIATE')
        with pytest.raises(StorageError):
            s.revoke(asset_id=a.asset_id, expected_revision=1, expected_hash=H, operation_id='timeout', actor=ACTOR, reason='revoke')
        lock.execute('ROLLBACK')
    with MetadataStore(db) as s:
        assert s.list_audit(operation_id='timeout') == ()
        assert len(s.list_revisions(a.asset_id)) == 1
