import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import pytest
from financial_report_fetcher.trusted_metadata import MetadataStore
from financial_report_fetcher.trusted_metadata_models import Claim, StaleRevision, StorageError, ValidationError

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

@pytest.mark.parametrize('field,value', [('reason', '\ud800'), ('basename', '\ud800.pdf'),
                                         ('reason', '\x00'), ('basename', 'x\x00.pdf')])
def test_invalid_text_rejected_before_sql(tmp_path, field, value):
    from financial_report_fetcher.trusted_metadata_models import ValidationError
    with MetadataStore(tmp_path/'m.sqlite3') as s:
        statements = []
        s.connection.set_trace_callback(statements.append)
        args = dict(pdf_hash=H, basename='a.pdf', expected_locator_version=0,
                    operation_id='create', actor=ACTOR, reason='reason')
        args[field] = value
        with pytest.raises(ValidationError):
            s.create_asset(**args)
        assert statements == []
        s.connection.set_trace_callback(None)
        assert s.connection.execute('select count(*) from operations').fetchone()[0] == 0
        assert s.connection.execute('select count(*) from audit').fetchone()[0] == 0


@pytest.mark.parametrize('operation_id', ['\ud800', '\udc00', '', 'bad/id', 'a'*129, 123, True, b'valid'])
def test_list_audit_invalid_operation_id_rejected_before_sql(tmp_path, operation_id):
    with MetadataStore(tmp_path/'m.sqlite3') as s:
        statements = []
        s.connection.set_trace_callback(statements.append)
        with pytest.raises(ValidationError):
            s.list_audit(operation_id=operation_id)
        assert statements == []


def test_list_audit_filter_and_none(tmp_path):
    db = tmp_path/'m.sqlite3'
    setup(db)
    with MetadataStore(db) as s:
        all_events = s.list_audit(operation_id=None)
        assert [event.operation_id for event in all_events] == ['create', 'confirm']
        assert s.list_audit(operation_id='create') == (all_events[0],)
        assert s.list_audit(operation_id='confirm') == (all_events[1],)
        assert s.list_audit(operation_id='missing_123-OK') == ()


def test_unicode_text_preserved(tmp_path):
    with MetadataStore(tmp_path/'m.sqlite3') as s:
        result = s.create_asset(pdf_hash=H, basename='报告😀.pdf', expected_locator_version=0,
                                operation_id='unicode', actor=ACTOR, reason='确认😀')
        assert result.locator.basename == '报告😀.pdf'
        assert s.list_audit(operation_id='unicode')[0].reason == '确认😀'


def test_engine_deferred_foreign_key_commit_failure(tmp_path):
    db = tmp_path/'m.sqlite3'
    a = setup(db)
    with MetadataStore(db) as s:
        # Synthetic objects are added only after the production schema was validated.
        s.connection.executescript('''
            CREATE TABLE synthetic_parent(id INTEGER PRIMARY KEY);
            CREATE TABLE synthetic_child(id INTEGER REFERENCES synthetic_parent(id)
                DEFERRABLE INITIALLY DEFERRED);
            CREATE TRIGGER synthetic_failure AFTER INSERT ON audit
                WHEN NEW.operation_id = 'engine_fault'
                BEGIN INSERT INTO synthetic_child VALUES (1); END;
        ''')
        statements = []
        s.connection.set_trace_callback(statements.append)
        with pytest.raises(StorageError) as error:
            s.revoke(asset_id=a.asset_id, expected_revision=1, expected_hash=H,
                     operation_id='engine_fault', actor=ACTOR, reason='revoke')
        assert isinstance(error.value.__cause__, sqlite3.IntegrityError)
        assert 'COMMIT' in statements and 'ROLLBACK' in statements
        assert not s.connection.in_transaction
        assert len(s.list_revisions(a.asset_id)) == 1
        assert s.list_audit(operation_id='engine_fault') == ()
        assert s.connection.execute("select count(*) from operations where operation_id='engine_fault'").fetchone()[0] == 0
        assert s.connection.execute('select count(*) from synthetic_child').fetchone()[0] == 0
    with MetadataStore(db) as s:
        assert len(s.list_revisions(a.asset_id)) == 1
        assert s.list_audit(operation_id='engine_fault') == ()
        assert s.connection.execute("select count(*) from operations where operation_id='engine_fault'").fetchone()[0] == 0
        assert s.connection.execute('select count(*) from synthetic_child').fetchone()[0] == 0
