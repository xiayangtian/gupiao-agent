import json
import sqlite3
from dataclasses import replace
import pytest
from financial_report_fetcher.trusted_metadata import MetadataStore
from financial_report_fetcher.trusted_metadata_models import Claim, HashConflict, HashMismatch, LocatorMismatch, StaleRevision, UnknownAsset, OperationIdReuse

H = 'sha256:' + 'a'*64
B = 'sha256:' + 'b'*64
ACTOR = 'local-uid:1000'
C = Claim('cn-stock:600519', 'annual', '2025-01-01', '2025-12-31', 'annual')

def test_locator_lifecycle_and_persistent_rejections(tmp_path):
    db = tmp_path / 'm.sqlite3'
    with MetadataStore(db) as s:
        a = s.create_asset(pdf_hash=H, basename='old.pdf', expected_locator_version=0, operation_id='create', actor=ACTOR, reason='create').asset
        s.confirm(asset_id=a.asset_id, claim=C, expected_revision=0, expected_hash=H, operation_id='confirm', actor=ACTOR, reason='confirm')
        args = dict(asset_id=a.asset_id, new_basename='new.pdf', expected_hash=H, expected_revision=1, expected_locator_version=0, operation_id='rename', actor=ACTOR, reason='rename')
        r = s.rebind_locator(**args)
        assert r is not None and r.locator.basename == 'new.pdf'
        assert s.rebind_locator(**args) == r
        with pytest.raises(OperationIdReuse): s.rebind_locator(**{**args, 'reason':'changed'})
        for op, change, error in [('hash', {'expected_hash':B}, HashMismatch), ('stale', {'expected_revision':0}, StaleRevision), ('unknown', {'asset_id':'f'*32}, UnknownAsset), ('occupied', {'new_basename':'old.pdf', 'expected_locator_version':1}, LocatorMismatch)]:
            with pytest.raises(error): s.rebind_locator(**{**args, **change, 'operation_id':op})
        with pytest.raises(LocatorMismatch): s.create_asset(pdf_hash=B, basename='old.pdf', expected_locator_version=1, operation_id='occupied-create', actor=ACTOR, reason='replacement')
        m = dict(basename='old.pdf', expected_locator_version=1, operation_id='missing', actor=ACTOR, reason='renamed')
        marked = s.mark_unavailable(**m)
        assert marked.declaration.revision == 1 and not marked.locator.available
        assert s.mark_unavailable(**m) == marked
        with pytest.raises(LocatorMismatch): s.mark_unavailable(**{**m, 'expected_locator_version':2, 'operation_id':'missing-again'})
        new = s.create_asset(pdf_hash=B, basename='old.pdf', expected_locator_version=2, operation_id='replacement', actor=ACTOR, reason='new bytes')
        assert new.locator.version == 3 and new.asset != a and s.get(new.asset.asset_id) is None
        assert s.get_locator('absent.pdf') is None
        assert [x.basename for x in s.list_locators(a.asset_id)] == ['new.pdf']
        assert s.list_locators('f'*32) == ()
    with MetadataStore(db) as s:
        assert s.get_locator('new.pdf').asset_id == a.asset_id
        for op, code in [('hash','HashMismatch'), ('stale','StaleRevision'), ('unknown','UnknownAsset'), ('occupied','LocatorMismatch'), ('occupied-create','LocatorMismatch'), ('missing-again','LocatorMismatch')]:
            assert s.list_audit(operation_id=op)[0].error_code == code
        assert [e.outcome for e in s.list_audit(operation_id='rename')] == ['success','operation_id_reuse']
    with sqlite3.connect(db) as c:
        req = json.loads(c.execute("select request_json from operations where operation_id='rename'").fetchone()[0])
        assert req == {'action':'rebind_locator', **{k:v for k,v in args.items() if k != 'operation_id'}}
        assert c.execute('select basename,version,available from locator_history order by basename,version').fetchall() == [('new.pdf',1,1),('old.pdf',1,1),('old.pdf',2,0),('old.pdf',3,1)]
        assert c.execute('pragma foreign_key_check').fetchall() == []

def test_blocked_hash_cannot_rebind(tmp_path):
    with MetadataStore(tmp_path/'m.sqlite3') as s:
        a = s.create_asset(pdf_hash=H, basename='a.pdf', expected_locator_version=0, operation_id='a', actor=ACTOR, reason='create').asset
        b = s.create_asset(pdf_hash=H, basename='b.pdf', expected_locator_version=0, operation_id='b', actor=ACTOR, reason='create').asset
        s.confirm(asset_id=a.asset_id, claim=C, expected_revision=0, expected_hash=H, operation_id='c', actor=ACTOR, reason='confirm')
        with pytest.raises(HashConflict): s.confirm(asset_id=b.asset_id, claim=replace(C, company_ref='cn-stock:000001'), expected_revision=0, expected_hash=H, operation_id='conflict', actor=ACTOR, reason='conflict')
        with pytest.raises(HashConflict): s.rebind_locator(asset_id=a.asset_id, new_basename='c.pdf', expected_hash=H, expected_revision=1, expected_locator_version=0, operation_id='blocked', actor=ACTOR, reason='rename')
        s.mark_unavailable(basename='a.pdf', expected_locator_version=1, operation_id='unavailable', actor=ACTOR, reason='missing')
        assert s.is_hash_blocked(H)
