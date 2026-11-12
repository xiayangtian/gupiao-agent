from dataclasses import replace
import pytest
from financial_report_fetcher.trusted_index_models import ParentMismatch, RevisionMismatch, OperationIdReuse, NotConfirmed, LocatorMismatch, GenerationExists
from financial_report_fetcher.trusted_metadata import MetadataStore

pytest_plugins=('tests.unit.trusted_index_fixtures',)


def test_success_and_exact_replay(authority,publish_request):
    result=authority.record_publication(publish_request,operation_id='op1')
    assert result.request==publish_request and result.operation_id=='op1'
    assert authority.record_publication(publish_request,operation_id='op1')==result
    assert authority.read_operation('op1').publication==result
    assert authority.latest_publication(publish_request.asset_id)==result
    assert authority.store.connection.execute('SELECT COUNT(*) FROM d3_audit').fetchone()==(1,)


def test_failed_parent_is_durable(authority,publish_request):
    bad=replace(publish_request,expected_parent_generation='2'*32)
    with pytest.raises(ParentMismatch): authority.record_publication(bad,operation_id='bad_parent')
    assert authority.read_operation('bad_parent').error_code=='ParentMismatch'
    assert authority.latest_publication(publish_request.asset_id) is None
    with pytest.raises(ParentMismatch): authority.record_publication(bad,operation_id='bad_parent')
    assert authority.store.connection.execute('SELECT COUNT(*) FROM d3_audit').fetchone()==(1,)


def test_reuse_is_audited_without_replacing_original(authority,publish_request):
    first=authority.record_publication(publish_request,operation_id='op1')
    changed=replace(publish_request,reason='different')
    with pytest.raises(OperationIdReuse): authority.record_publication(changed,operation_id='op1')
    assert authority.read_operation('op1').publication==first
    assert authority.store.connection.execute('SELECT outcome FROM d3_audit ORDER BY event_id').fetchall()==[('success',),('operation_id_reuse',)]


def test_stale_revision_is_durable(authority,publish_request):
    bad=replace(publish_request,metadata_revision=2)
    with pytest.raises(RevisionMismatch): authority.record_publication(bad,operation_id='stale')
    assert authority.read_operation('stale').error_code=='RevisionMismatch'


def test_locator_mismatch_is_durable(authority,publish_request):
    bad=replace(publish_request,locator_version=2)
    with pytest.raises(LocatorMismatch): authority.record_publication(bad,operation_id='bad_locator')
    assert authority.read_operation('bad_locator').error_code=='LocatorMismatch'


def test_second_publish_requires_parent_and_unique_generation(authority,publish_request):
    first=authority.record_publication(publish_request,operation_id='op1')
    with pytest.raises(ParentMismatch):
        authority.record_publication(replace(publish_request,generation='2'*32),operation_id='op2')
    second=replace(publish_request,generation='2'*32,expected_parent_generation=first.request.generation)
    assert authority.record_publication(second,operation_id='op3').request == second
    reused=replace(publish_request,expected_parent_generation='2'*32)
    with pytest.raises(GenerationExists): authority.record_publication(reused,operation_id='op4')


def test_hash_block_revokes_current_database_eligibility(authority,publish_request):
    from financial_report_fetcher.trusted_metadata_models import Claim, HashConflict
    pub=authority.record_publication(publish_request,operation_id='op1')
    created=authority.store.create_asset(pdf_hash=publish_request.pdf_hash,basename='two.pdf',
        expected_locator_version=0,operation_id='new_asset',actor=publish_request.actor,reason='synthetic')
    with pytest.raises(HashConflict):
        authority.store.confirm(asset_id=created.asset.asset_id,
            claim=Claim('cn-stock:000001','annual','2025-01-01','2025-12-31','annual'),
            expected_revision=0,expected_hash=publish_request.pdf_hash,operation_id='conflicting',
            actor=publish_request.actor,reason='synthetic')
    assert authority.read_operation('op1').publication==pub
    with pytest.raises(NotConfirmed): authority.require_current(pub.request.asset_id,generation=pub.request.generation)
    with pytest.raises(NotConfirmed):
        authority.record_publication(replace(publish_request,generation='3'*32,expected_parent_generation=pub.request.generation),operation_id='op2')
    assert authority.read_operation('op2').error_code=='NotConfirmed'


def test_success_operation_without_publication_is_corruption(authority,publish_request):
    from financial_report_fetcher.trusted_index_models import encode_request, IndexStorageError
    authority.store.connection.execute('INSERT INTO d3_operations VALUES (?,?,?,?)',('corrupt',encode_request(publish_request),'success',None))
    with pytest.raises(IndexStorageError): authority.read_operation('corrupt')


def test_revoke_before_publish_is_durable_rejection(authority,publish_request):
    authority.store.revoke(asset_id=publish_request.asset_id,expected_hash=publish_request.pdf_hash,
        expected_revision=1,operation_id='revoke_first',actor=publish_request.actor,reason='synthetic')
    with pytest.raises(NotConfirmed): authority.record_publication(publish_request,operation_id='late')
    assert authority.read_operation('late').error_code=='NotConfirmed'
    assert authority.latest_publication(publish_request.asset_id) is None


def test_success_history_not_current_after_revoke(authority,publish_request):
    pub=authority.record_publication(publish_request,operation_id='op1')
    authority.store.revoke(asset_id=publish_request.asset_id,expected_hash=publish_request.pdf_hash,
        expected_revision=1,operation_id='revoke',actor=publish_request.actor,reason='synthetic')
    assert authority.read_operation('op1').publication==pub
    with pytest.raises(NotConfirmed): authority.require_current(publish_request.asset_id,generation=pub.request.generation)
