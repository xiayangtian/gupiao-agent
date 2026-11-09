from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
import sqlite3
import pytest
from financial_report_fetcher.trusted_metadata import MetadataStore
from financial_report_fetcher.trusted_metadata_models import (
    Claim, HashConflict, HashMismatch, StaleRevision, OperationIdReuse,
    ValidationError, StorageError,
)

H = "sha256:" + "a" * 64
ACTOR = "local-uid:1000"


def claim():
    return Claim("cn-stock:600519", "annual", "2025-01-01", "2025-12-31", "annual")


def asset(s, name="one.pdf", op="create", h=H):
    return s.create_asset(pdf_hash=h, basename=name, expected_locator_version=0,
                          operation_id=op, actor=ACTOR, reason="synthetic").asset


def confirm(s, a, op="confirm", rev=0, c=None, h=H):
    return s.confirm(asset_id=a.asset_id, claim=c or claim(), expected_revision=rev,
                     expected_hash=h, operation_id=op, actor=ACTOR, reason="declared")


def test_revision_history_revoke_and_sql_immutability(tmp_path):
    db = tmp_path / "m.sqlite3"
    with MetadataStore(db) as s:
        a = asset(s)
        assert s.get(a.asset_id) is None
        r1 = confirm(s, a).declaration
        r2 = confirm(s, a, op="correct", rev=1,
                     c=replace(claim(), disclosure_date="2026-03-01")).declaration
        r3 = s.revoke(asset_id=a.asset_id, expected_revision=2, expected_hash=H,
                      operation_id="revoke", actor=ACTOR, reason="withdraw").declaration
        assert [r.revision for r in s.list_revisions(a.asset_id)] == [1, 2, 3]
        assert (r1.supersedes_revision, r2.supersedes_revision, r3.status) == (None, 1, "revoked")
        assert r1.claim.disclosure_date is None
        assert r3.confirmed_at == r2.confirmed_at
        with pytest.raises(ValidationError):
            s.require_confirmed(a.asset_id)
    with sqlite3.connect(db) as c:
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("UPDATE revisions SET status='revoked'")
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("DELETE FROM audit")


def test_conflict_blocks_hash_across_assets_without_rewriting_history(tmp_path):
    db = tmp_path / "m.sqlite3"
    with MetadataStore(db) as s:
        a, b = asset(s), asset(s, "two.pdf", "create2")
        original = confirm(s, a).declaration
        with pytest.raises(HashConflict):
            confirm(s, b, op="conflict", c=replace(claim(), company_ref="cn-stock:000001"))
    # 异常已被抛出，再重开仍必须看到阻断与失败审计。
    with MetadataStore(db) as s:
        assert s.get(a.asset_id) == original
        assert s.list_revisions(b.asset_id) == ()
        assert s.is_hash_blocked(H)
        for item in (a, b):
            with pytest.raises(HashConflict):
                # blocked优先于pending错误，避免b绕过
                s.require_confirmed(item.asset_id)
        events = s.list_audit(operation_id="conflict")
        assert len(events) == 1 and events[0].error_code == "HashConflict"
        with pytest.raises(HashConflict):
            confirm(s, b, op="conflict", c=replace(claim(), company_ref="cn-stock:000001"))
        assert len(s.list_audit(operation_id="conflict")) == 1


def test_success_and_failed_operation_replay_and_reuse(tmp_path):
    db = tmp_path / "m.sqlite3"
    with MetadataStore(db) as s:
        a = asset(s)
        first = confirm(s, a)
        assert confirm(s, a) == first  # expected_revision=0已经陈旧，原结果仍重放
        with pytest.raises(StaleRevision):
            confirm(s, a, op="stale", rev=0)
        with pytest.raises(OperationIdReuse):
            confirm(s, a, op="confirm", rev=1)
        with pytest.raises(HashMismatch):
            confirm(s, a, op="bad-hash", rev=1, h="sha256:" + "b"*64)
    with MetadataStore(db) as s:
        with pytest.raises(StaleRevision):
            confirm(s, a, op="stale", rev=0)
        with pytest.raises(OperationIdReuse):
            confirm(s, a, op="stale", rev=1)
        assert len(s.list_revisions(a.asset_id)) == 1
        assert [e.outcome for e in s.list_audit(operation_id="stale")] == ["rejected", "operation_id_reuse"]
        assert s.list_audit(operation_id="bad-hash")[0].error_code == "HashMismatch"


def test_two_connections_compete_at_same_revision(tmp_path):
    db = tmp_path / "m.sqlite3"
    with MetadataStore(db) as s:
        a = asset(s)
        confirm(s, a)
    ready = Barrier(2)

    def contender(n):
        # 每个线程内部建立独立SQLite连接；不共享连接，不用sleep猜时序。
        with MetadataStore(db, timeout=5.0) as s:
            ready.wait(timeout=5)
            try:
                confirm(s, a, op=f"race{n}", rev=1,
                        c=replace(claim(), disclosure_date=f"2026-03-0{n}"))
                return "success"
            except StaleRevision:
                return "stale"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(contender, (1, 2)))
    assert sorted(outcomes) == ["stale", "success"]
    with MetadataStore(db) as s:
        assert [r.revision for r in s.list_revisions(a.asset_id)] == [1, 2]
        events = [e for e in s.list_audit() if e.operation_id in ("race1", "race2")]
        assert sorted(e.outcome for e in events) == ["rejected", "success"]
        assert sum(e.error_code == "StaleRevision" for e in events) == 1


def test_different_hashes_never_auto_associate(tmp_path):
    with MetadataStore(tmp_path / "m.sqlite3") as s:
        a = asset(s)
        b = asset(s, "two.pdf", "create2", "sha256:" + "b"*64)
        confirm(s, a)
        assert a.asset_id != b.asset_id
        assert s.get(b.asset_id) is None
        assert s.list_revisions(b.asset_id) == ()


@pytest.mark.parametrize("changes", [
    {"expected_revision": True}, {"expected_revision": -1},
    {"expected_hash": "sha256:"+"A"*64}, {"actor": "provider:trusted"},
    {"reason": ""}, {"operation_id": "bad/id"},
])
def test_invalid_envelope_never_enters_audit(tmp_path, changes):
    with MetadataStore(tmp_path / "m.sqlite3") as s:
        a = asset(s)
        before = s.list_audit()
        kw = dict(asset_id=a.asset_id, claim=claim(), expected_revision=0, expected_hash=H,
                  operation_id="invalid", actor=ACTOR, reason="synthetic")
        with pytest.raises(ValidationError):
            s.confirm(**{**kw, **changes})
        assert s.list_revisions(a.asset_id) == ()
        assert s.list_audit() == before


def test_audit_storage_failure_rolls_back_revision_and_operation(tmp_path):
    db = tmp_path / "m.sqlite3"
    with MetadataStore(db) as s:
        a = asset(s)
        with sqlite3.connect(db) as c:
            c.execute("CREATE TRIGGER inject_audit_failure BEFORE INSERT ON audit "
                      "WHEN NEW.operation_id='fault' BEGIN SELECT RAISE(ABORT,'injected'); END")
        with pytest.raises(StorageError):
            confirm(s, a, op="fault")
    with MetadataStore(db) as s:
        assert s.get(a.asset_id) is None
        assert s.list_audit(operation_id="fault") == ()
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT count(*) FROM operations WHERE operation_id='fault'").fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM hash_identities").fetchone()[0] == 0


def test_begin_immediate_lock_timeout_is_storage_error_without_writes(tmp_path):
    db = tmp_path / "m.sqlite3"
    with MetadataStore(db) as setup:
        a = asset(setup)
    # 在持锁前初始化第二个独立连接，确保测试的是写事务 BEGIN 而非初始化。
    with MetadataStore(db, timeout=0.01) as writer:
        with sqlite3.connect(db, isolation_level=None) as locker:
            before = tuple(locker.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                           for table in ("operations", "audit", "revisions"))
            locker.execute("BEGIN IMMEDIATE")
            try:
                with pytest.raises(StorageError):
                    confirm(writer, a, op="locked")
            finally:
                locker.execute("ROLLBACK")
            after = tuple(locker.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                          for table in ("operations", "audit", "revisions"))
            assert after == before
        assert writer.list_audit(operation_id="locked") == ()
        assert writer.list_revisions(a.asset_id) == ()


def test_confirm_checks_locator_inside_transaction(tmp_path):
    from financial_report_fetcher.trusted_metadata_models import LocatorMismatch
    db = tmp_path / "m.sqlite3"
    with MetadataStore(db) as s:
        a = asset(s)
        with pytest.raises(LocatorMismatch):
            s.confirm(asset_id=a.asset_id, claim=claim(), expected_revision=0, expected_hash=H,
                      operation_id="stale-location", actor=ACTOR, reason="synthetic",
                      expected_locator=("one.pdf", 0))
        assert s.get(a.asset_id) is None
    with MetadataStore(db) as s:
        assert s.list_audit(operation_id="stale-location")[0].error_code == "LocatorMismatch"


def test_confirm_appends_revision_and_audit_after_real_asset(tmp_path):
    db = tmp_path / 'm.sqlite3'
    with MetadataStore(db) as s:
        a = asset(s)
        try:
            confirm(s, a)
        except NotImplementedError:
            pass
    with sqlite3.connect(db) as c:
        assert c.execute('SELECT count(*) FROM revisions WHERE asset_id=?', (a.asset_id,)).fetchone()[0] == 1
        assert c.execute("SELECT count(*) FROM audit WHERE operation_id='confirm'").fetchone()[0] == 1


def test_conflict_persists_hash_block_after_real_confirmation(tmp_path):
    db = tmp_path / 'm.sqlite3'
    with MetadataStore(db) as s:
        a, b = asset(s), asset(s, 'two.pdf', 'create2')
        confirm(s, a)
        try:
            confirm(s, b, op='conflict', c=replace(claim(), company_ref='cn-stock:000001'))
        except HashConflict:
            pass
    with sqlite3.connect(db) as c:
        assert c.execute('SELECT count(*) FROM hash_state WHERE pdf_hash=?', (H,)).fetchone()[0] == 1
        assert c.execute("SELECT count(*) FROM audit WHERE operation_id='conflict' AND error_code='HashConflict'").fetchone()[0] == 1


def test_create_asset_replay_after_reopen_preserves_snapshot_and_audit(tmp_path):
    db = tmp_path / 'm.sqlite3'
    args = dict(pdf_hash=H, basename='one.pdf', expected_locator_version=0,
                operation_id='create', actor=ACTOR, reason='synthetic')
    with MetadataStore(db) as s:
        original = s.create_asset(**args)
    with MetadataStore(db) as s:
        assert s.create_asset(**args) == original
        assert len(s.list_audit(operation_id='create')) == 1
    with sqlite3.connect(db) as c:
        assert c.execute('SELECT count(*) FROM assets').fetchone()[0] == 1
        assert c.execute('SELECT count(*) FROM locator_history').fetchone()[0] == 1


def test_create_asset_reuse_and_canonical_request_after_reopen(tmp_path):
    from financial_report_fetcher.trusted_metadata import _canonical_request
    db = tmp_path / 'm.sqlite3'
    args = dict(pdf_hash=H, basename='one.pdf', expected_locator_version=0,
                operation_id='create', actor=ACTOR, reason='合成')
    with MetadataStore(db) as s:
        original = s.create_asset(**args)
    with MetadataStore(db) as s:
        with pytest.raises(OperationIdReuse):
            s.create_asset(**{**args, 'reason': 'different'})
        assert s.create_asset(**args) == original
        assert [e.outcome for e in s.list_audit(operation_id='create')] == ['success', 'operation_id_reuse']
    with sqlite3.connect(db) as c:
        expected = _canonical_request('create_asset', {k: v for k, v in args.items() if k != 'operation_id'})
        assert c.execute('SELECT request_json FROM operations').fetchone()[0] == expected
        assert '合成' in expected and ': ' not in expected
        assert [c.execute(f'SELECT count(*) FROM {t}').fetchone()[0]
                for t in ('assets', 'locators', 'locator_history', 'operations', 'audit')] == [1, 1, 1, 1, 2]


def test_create_asset_storage_failure_rolls_back_and_lock_maps_error(tmp_path):
    db = tmp_path / 'm.sqlite3'
    args = dict(pdf_hash=H, basename='one.pdf', expected_locator_version=0,
                operation_id='create', actor=ACTOR, reason='synthetic')
    with MetadataStore(db, timeout=0.01) as s:
        with sqlite3.connect(db) as c:
            c.execute("CREATE TRIGGER fail_create BEFORE INSERT ON audit BEGIN SELECT RAISE(ABORT,'fault'); END")
        with pytest.raises(StorageError):
            s.create_asset(**args)
        with sqlite3.connect(db, isolation_level=None) as c:
            c.execute('BEGIN IMMEDIATE')
            try:
                with pytest.raises(StorageError):
                    s.create_asset(**args)
            finally:
                c.execute('ROLLBACK')
            assert [c.execute(f'SELECT count(*) FROM {t}').fetchone()[0]
                    for t in ('assets', 'locators', 'locator_history', 'operations', 'audit')] == [0]*5


def test_create_asset_occupied_locator_rejected_and_replayed(tmp_path):
    from financial_report_fetcher.trusted_metadata_models import LocatorMismatch
    db = tmp_path / 'm.sqlite3'
    args = dict(pdf_hash=H, basename='one.pdf', expected_locator_version=0,
                operation_id='other', actor=ACTOR, reason='synthetic')
    with MetadataStore(db) as s:
        asset(s)
        with pytest.raises(LocatorMismatch):
            s.create_asset(**args)
    with MetadataStore(db) as s:
        with pytest.raises(LocatorMismatch):
            s.create_asset(**args)
        assert [e.outcome for e in s.list_audit(operation_id='other')] == ['rejected']


def test_confirm_snapshot_replay_and_rejections_persist_in_sqlite(tmp_path):
    db = tmp_path / 'm.sqlite3'
    with MetadataStore(db) as s:
        a = asset(s)
        first = confirm(s, a)
        assert (first.declaration.revision, first.declaration.claim, first.declaration.source) == (1, claim(), 'user_declaration')
    with MetadataStore(db) as s:
        assert confirm(s, a) == first
        with pytest.raises(OperationIdReuse):
            confirm(s, a, rev=1)
        with pytest.raises(StaleRevision):
            confirm(s, a, op='stale')
        with pytest.raises(HashMismatch):
            confirm(s, a, op='hash', rev=1, h='sha256:' + 'b'*64)
    with MetadataStore(db) as s:
        for op, error in [('stale', StaleRevision), ('hash', HashMismatch)]:
            with pytest.raises(error):
                confirm(s, a, op=op, rev=0 if op == 'stale' else 1,
                        h=H if op == 'stale' else 'sha256:' + 'b'*64)
            assert len(s.list_audit(operation_id=op)) == 1
        assert [e.outcome for e in s.list_audit(operation_id='confirm')] == ['success', 'operation_id_reuse']
    with sqlite3.connect(db) as c:
        assert c.execute('SELECT count(*) FROM revisions').fetchone()[0] == 1


@pytest.mark.parametrize('different', [
    {'company_ref': 'cn-stock:000001'},
    {'report_type': 'custom', 'period_kind': 'custom'},
    {'period_start': '2025-02-01'},
    {'period_end': '2025-11-30'},
])
def test_confirm_cross_asset_conflict_permanently_blocks_matching_identity(tmp_path, different):
    db = tmp_path / 'm.sqlite3'
    with MetadataStore(db) as s:
        a = asset(s)
        b = asset(s, 'two.pdf', 'create2')
        c = asset(s, 'three.pdf', 'create3')
        confirm(s, a)
        with pytest.raises(HashConflict):
            confirm(s, b, op='conflict', c=replace(claim(), **different))
    with MetadataStore(db) as s:
        with pytest.raises(HashConflict):
            confirm(s, c, op='blocked')
        assert s.list_audit(operation_id='conflict')[0].error_code == 'HashConflict'
        assert s.list_audit(operation_id='blocked')[0].error_code == 'HashConflict'
    with sqlite3.connect(db) as con:
        assert con.execute('SELECT blocked,first_conflict_operation_id FROM hash_state').fetchall() == [(1, 'conflict')]
        assert con.execute('SELECT asset_id FROM revisions').fetchall() == [(a.asset_id,)]


def test_confirm_correction_same_identity_and_audit_versions(tmp_path):
    db = tmp_path / 'm.sqlite3'
    with MetadataStore(db) as s:
        a = asset(s)
        b = asset(s, 'two.pdf', 'create2')
        confirm(s, a)
        second = confirm(s, a, op='correction', rev=1, c=replace(claim(), disclosure_date='2026-03-01'))
        assert (second.declaration.revision, second.declaration.supersedes_revision) == (2, 1)
        confirm(s, b, op='same-identity')
        event = s.list_audit(operation_id='correction')[0]
        assert (event.before_revision, event.after_revision) == (1, 2)
    with sqlite3.connect(db) as c:
        assert c.execute('SELECT count(*) FROM hash_identities').fetchone()[0] == 1
        assert c.execute('SELECT count(*) FROM hash_state').fetchone()[0] == 0


def test_confirm_storage_failure_rolls_back_all_sqlite_writes(tmp_path):
    db = tmp_path / 'm.sqlite3'
    with MetadataStore(db) as s:
        a = asset(s)
        with sqlite3.connect(db) as c:
            c.execute("CREATE TRIGGER fault_confirm BEFORE INSERT ON audit WHEN NEW.operation_id='fault' BEGIN SELECT RAISE(ABORT,'fault'); END")
        with pytest.raises(StorageError):
            confirm(s, a, op='fault')
    with sqlite3.connect(db) as c:
        for table in ('revisions', 'hash_identities', 'hash_state'):
            assert c.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM operations WHERE operation_id='fault'").fetchone()[0] == 0

class UncheckedClaim(Claim):
    def __post_init__(self):
        pass


@pytest.mark.parametrize('changes', [
    {'period_start': '2025-02-30'},
    {'disclosure_date': '2026-13-01'},
    {'company_ref': 'cn-stock:600519\x00'},
    {'report_type': 'annual\x00'},
])
def test_confirm_unchecked_claim_rejected_before_io(tmp_path, changes):
    db = tmp_path / 'm.sqlite3'
    with MetadataStore(db) as s:
        a = asset(s)
        bad = UncheckedClaim(**{**claim().__dict__, **changes})
        statements = []
        s.connection.set_trace_callback(statements.append)
        with pytest.raises(ValidationError):
            confirm(s, a, c=bad)
        s.connection.set_trace_callback(None)
        assert statements == []
    with sqlite3.connect(db) as c:
        assert c.execute('SELECT count(*) FROM revisions').fetchone()[0] == 0
        assert c.execute('SELECT count(*) FROM operations').fetchone()[0] == 1
        assert c.execute('SELECT count(*) FROM audit').fetchone()[0] == 1


def test_nul_reason_rejected_before_io_and_valid_subclass_replays(tmp_path):
    db = tmp_path / 'm.sqlite3'
    with MetadataStore(db) as s:
        a = asset(s)
        statements = []
        s.connection.set_trace_callback(statements.append)
        with pytest.raises(ValidationError):
            s.confirm(asset_id=a.asset_id, claim=claim(), expected_revision=0, expected_hash=H,
                      operation_id='confirm', actor=ACTOR, reason='\x00bad')
        assert statements == []
        s.connection.set_trace_callback(None)
        original = confirm(s, a, c=UncheckedClaim(**claim().__dict__))
        assert type(original.declaration.claim) is Claim
    with MetadataStore(db) as s:
        assert confirm(s, a) == original
        assert len(s.list_audit(operation_id='confirm')) == 1


def test_confirm_rejection_audit_trusted_context_after_reopen(tmp_path):
    from financial_report_fetcher.trusted_metadata_models import UnknownAsset
    db = tmp_path / 'm.sqlite3'
    with MetadataStore(db) as s:
        a, b = asset(s), asset(s, 'two.pdf', 'create2')
        confirm(s, a)
        with pytest.raises(StaleRevision): confirm(s, a, op='stale')
        with pytest.raises(HashMismatch): confirm(s, a, op='hash', rev=1, h='sha256:'+'b'*64)
        with pytest.raises(HashConflict): confirm(s, b, op='conflict', c=replace(claim(), company_ref='cn-stock:000001'))
        with pytest.raises(UnknownAsset):
            s.confirm(asset_id='f'*32, claim=claim(), expected_revision=0, expected_hash='sha256:'+'b'*64,
                      operation_id='unknown', actor=ACTOR, reason='synthetic')
    with MetadataStore(db) as s:
        for op, target, rev in [('stale', a, 1), ('hash', a, 1), ('conflict', b, None)]:
            e = s.list_audit(operation_id=op)[0]
            assert (e.asset_id, e.pdf_hash, e.before_revision, e.after_revision) == (target.asset_id, H, rev, rev)
        e = s.list_audit(operation_id='unknown')[0]
        assert (e.asset_id, e.pdf_hash, e.before_revision, e.after_revision) == (None, None, None, None)
        with pytest.raises(HashConflict): confirm(s, b, op='conflict', c=replace(claim(), company_ref='cn-stock:000001'))
        with pytest.raises(OperationIdReuse): confirm(s, b, op='conflict')
        assert len(s.list_audit(operation_id='conflict')) == 2
    with sqlite3.connect(db) as c:
        assert c.execute('SELECT blocked FROM hash_state').fetchall() == [(1,)]
        assert c.execute('SELECT count(*) FROM revisions').fetchone()[0] == 1


def test_read_history_and_active_authorization_after_conflict(tmp_path):
    from financial_report_fetcher.trusted_metadata_models import UnknownAsset
    db = tmp_path / 'read.sqlite3'
    with MetadataStore(db) as s:
        a = asset(s)
        b = asset(s, 'two.pdf', 'create2')
        assert s.get_asset(a.asset_id) == a
        assert s.get(a.asset_id) is None and s.list_revisions(a.asset_id) == ()
        with pytest.raises(ValidationError):
            s.require_confirmed(a.asset_id)
        first = confirm(s, a)
        second = confirm(s, a, op='correct', rev=1, c=replace(claim(), disclosure_date='2026-03-01'))
        assert s.get(a.asset_id) == second.declaration
        assert s.list_revisions(a.asset_id) == (first.declaration, second.declaration)
        assert s.require_confirmed(a.asset_id) == second.declaration
        assert confirm(s, a) == first
        with pytest.raises(StaleRevision):
            confirm(s, a, op='stale-read')
        with pytest.raises(HashConflict):
            confirm(s, b, op='conflict', c=replace(claim(), company_ref='cn-stock:000001'))
    with MetadataStore(db) as s:
        assert s.get(a.asset_id) == second.declaration
        assert s.list_revisions(a.asset_id) == (first.declaration, second.declaration)
        assert confirm(s, a) == first
        c = asset(s, 'three.pdf', 'create3')
        for item in (a, b, c):
            with pytest.raises(HashConflict):
                s.require_confirmed(item.asset_id)
        assert s.get_asset('f'*32) is None
        assert s.get('f'*32) is None and s.list_revisions('f'*32) == ()
        with pytest.raises(UnknownAsset):
            s.require_confirmed('f'*32)
        assert s.is_hash_blocked(H)
        assert not s.is_hash_blocked('sha256:'+'b'*64)
        with pytest.raises(ValidationError):
            s.is_hash_blocked('fake')


def test_read_revoked_and_single_statement_snapshot(tmp_path):
    db = tmp_path / 'revoked.sqlite3'
    with MetadataStore(db) as s:
        a = asset(s)
        first = confirm(s, a).declaration
        # Synthetic valid revoked revision; revoke itself is outside this step.
        s.connection.execute("INSERT INTO revisions SELECT asset_id,2,schema_version,'revoked',pdf_hash,company_ref,report_type,period_start,period_end,period_kind,disclosure_date,actor,source,reason,confirmed_at,1 FROM revisions WHERE asset_id=? AND revision=1", (a.asset_id,))
        statements = []
        s.connection.set_trace_callback(statements.append)
        with pytest.raises(ValidationError):
            s.require_confirmed(a.asset_id)
        s.connection.set_trace_callback(None)
        assert len([q for q in statements if q.lstrip().upper().startswith('SELECT')]) == 1
        assert s.get(a.asset_id).status == 'revoked'
        assert s.list_revisions(a.asset_id)[0] == first


def test_active_authorization_rejects_persisted_block_despite_replay(tmp_path):
    db = tmp_path / 'blocked.sqlite3'
    with MetadataStore(db) as s:
        a, b = asset(s), asset(s, 'two.pdf', 'create2')
        original = confirm(s, a)
        with pytest.raises(HashConflict):
            confirm(s, b, op='conflict', c=replace(claim(), company_ref='cn-stock:000001'))
    with MetadataStore(db) as s:
        assert confirm(s, a) == original
        assert s.get(a.asset_id) == original.declaration
        pending = asset(s, 'three.pdf', 'create3')
        for item in (a, b, pending):
            with pytest.raises(HashConflict):
                s.require_confirmed(item.asset_id)


def test_active_read_obeys_sqlite_snapshot_across_correction_and_conflict(tmp_path):
    db = tmp_path / 'snapshot.sqlite3'
    with MetadataStore(db) as setup:
        setup.connection.execute('PRAGMA journal_mode=WAL')
        a, b = asset(setup), asset(setup, 'two.pdf', 'create2')
        original = confirm(setup, a).declaration
    with MetadataStore(db) as reader, MetadataStore(db) as writer:
        reader.connection.execute('BEGIN')
        assert reader.require_confirmed(a.asset_id) == original
        corrected = confirm(writer, a, op='correct', rev=1,
                            c=replace(claim(), disclosure_date='2026-03-01')).declaration
        with pytest.raises(HashConflict):
            confirm(writer, b, op='conflict', c=replace(claim(), company_ref='cn-stock:000001'))
        assert reader.require_confirmed(a.asset_id) == original
        reader.connection.execute('COMMIT')
        assert reader.get(a.asset_id) == corrected
        with pytest.raises(HashConflict):
            reader.require_confirmed(a.asset_id)


def revoke(s, a, op='revoke', rev=1, h=H):
    return s.revoke(asset_id=a.asset_id, expected_revision=rev, expected_hash=h,
                    operation_id=op, actor=ACTOR, reason='withdraw')


def test_revoke_real_revision_and_replay_after_reopen(tmp_path):
    db = tmp_path / 'revoke.sqlite3'
    with MetadataStore(db) as s:
        a = asset(s)
        first = confirm(s, a).declaration
        try:
            result = revoke(s, a)
        except NotImplementedError:
            result = None
        assert result is not None  # business red after a real confirmed asset
        revoked = result.declaration
        assert (revoked.status, revoked.revision, revoked.supersedes_revision) == ('revoked', 2, 1)
        assert (revoked.claim, revoked.pdf_hash, revoked.confirmed_at) == (first.claim, H, first.confirmed_at)
    with MetadataStore(db) as s:
        assert s.list_revisions(a.asset_id) == (first, revoked)
        assert revoke(s, a) == result
        event, = s.list_audit(operation_id='revoke')
        assert (event.action, event.outcome, event.before_revision, event.after_revision) == ('revoke', 'success', 1, 2)
        with pytest.raises(ValidationError): s.require_confirmed(a.asset_id)
        with pytest.raises(OperationIdReuse): revoke(s, a, rev=2)
        assert [e.outcome for e in s.list_audit(operation_id='revoke')] == ['success', 'operation_id_reuse']
    with sqlite3.connect(db) as c:
        with pytest.raises(sqlite3.IntegrityError): c.execute("UPDATE revisions SET status='confirmed'")


def test_revoke_rejections_and_block_persist(tmp_path):
    from financial_report_fetcher.trusted_metadata_models import UnknownAsset
    db = tmp_path / 'reject.sqlite3'
    with MetadataStore(db) as s:
        a, b = asset(s), asset(s, 'two.pdf', 'create2')
        with pytest.raises(ValidationError): revoke(s, b, op='pending', rev=0)
        confirm(s, a)
        with pytest.raises(StaleRevision): revoke(s, a, op='stale', rev=0)
        with pytest.raises(HashMismatch): revoke(s, a, op='hash', h='sha256:'+'b'*64)
        with pytest.raises(UnknownAsset):
            s.revoke(asset_id='f'*32, expected_revision=0, expected_hash=H, operation_id='unknown', actor=ACTOR, reason='withdraw')
        with pytest.raises(HashConflict): confirm(s, b, op='conflict', c=replace(claim(), company_ref='cn-stock:000001'))
        revoked = revoke(s, a).declaration
        with pytest.raises(ValidationError): revoke(s, a, op='again', rev=2)
    with MetadataStore(db) as s:
        assert s.is_hash_blocked(H) and s.get(a.asset_id) == revoked
        with pytest.raises(HashConflict): s.require_confirmed(a.asset_id)
        for op, error, target, rev in [('pending', 'ValidationError', b.asset_id, None), ('stale', 'StaleRevision', a.asset_id, 1), ('hash', 'HashMismatch', a.asset_id, 1), ('unknown', 'UnknownAsset', None, None), ('again', 'ValidationError', a.asset_id, 2)]:
            event, = s.list_audit(operation_id=op)
            assert (event.outcome, event.error_code, event.asset_id, event.before_revision, event.after_revision) == ('rejected', error, target, rev, rev)
        with pytest.raises(StaleRevision): revoke(s, a, op='stale', rev=0)
        assert len(s.list_audit(operation_id='stale')) == 1


@pytest.mark.parametrize('method', ['get', 'list_revisions', 'require_confirmed'])
def test_read_invalid_id_before_io_and_closed_connection(tmp_path, method):
    s = MetadataStore(tmp_path / 'read-errors.sqlite3')
    s.close()
    with pytest.raises(ValidationError): getattr(s, method)('bad')
    with pytest.raises(StorageError): getattr(s, method)('a'*32)


@pytest.mark.parametrize('method', ['get', 'list_revisions', 'require_confirmed'])
def test_read_malformed_persisted_claim_fails_closed(tmp_path, method):
    db = tmp_path / 'malformed.sqlite3'
    with MetadataStore(db) as s:
        a = asset(s)
        confirm(s, a)
    with sqlite3.connect(db) as c:
        c.execute('DROP TRIGGER revisions_no_update')
        c.execute("UPDATE revisions SET period_start='2025-02-30' WHERE asset_id=?", (a.asset_id,))
        c.execute("CREATE TRIGGER revisions_no_update BEFORE UPDATE ON revisions BEGIN SELECT RAISE(ABORT, 'immutable metadata'); END")
    with MetadataStore(db) as s:
        with pytest.raises((ValidationError, StorageError)): getattr(s, method)(a.asset_id)


def test_revoke_then_reconfirm_same_identity(tmp_path):
    with MetadataStore(tmp_path / 'reconfirm.sqlite3') as s:
        a = asset(s)
        confirm(s, a)
        revoke(s, a)
        restored = confirm(s, a, op='restore', rev=2).declaration
        assert (restored.revision, restored.status, restored.supersedes_revision) == (3, 'confirmed', 2)
        assert s.require_confirmed(a.asset_id) == restored


@pytest.mark.parametrize('changes', [
    {'asset_id': 'bad'}, {'expected_revision': True}, {'expected_revision': -1},
    {'expected_hash': 'bad'}, {'operation_id': 'bad/id'}, {'actor': 'bad'}, {'reason': '  '},
])
def test_revoke_invalid_envelope_before_io(tmp_path, changes):
    s = MetadataStore(tmp_path / 'invalid.sqlite3')
    s.close()
    args = dict(asset_id='a'*32, expected_revision=1, expected_hash=H,
                operation_id='revoke', actor=ACTOR, reason='withdraw')
    with pytest.raises(ValidationError): s.revoke(**{**args, **changes})


def test_revoke_audit_insert_failure_rolls_back(tmp_path):
    db = tmp_path / 'fault.sqlite3'
    with MetadataStore(db) as s:
        a = asset(s)
        first = confirm(s, a).declaration
        with sqlite3.connect(db) as c:
            c.execute("CREATE TRIGGER fault_revoke BEFORE INSERT ON audit WHEN NEW.operation_id='revoke' BEGIN SELECT RAISE(ABORT,'fault'); END")
        with pytest.raises(StorageError): revoke(s, a)
    with MetadataStore(db) as s:
        assert s.list_revisions(a.asset_id) == (first,)
        assert s.list_audit(operation_id='revoke') == ()
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT count(*) FROM operations WHERE operation_id='revoke'").fetchone()[0] == 0
