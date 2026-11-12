"""Synthetic-only fixtures for trusted index authority tests."""
from pathlib import Path
import os
import pytest
from financial_report_fetcher.trusted_metadata import MetadataStore
from financial_report_fetcher.trusted_metadata_models import Claim
from financial_report_fetcher.trusted_index_models import PublishRequest


def make_confirmed(store, *, basename='one.pdf'):
    digest='sha256:'+'b'*64
    actor=f'local-uid:{os.geteuid()}'
    created=store.create_asset(pdf_hash=digest,basename=basename,expected_locator_version=0,
        operation_id='create_synthetic',actor=actor,reason='synthetic')
    return store.confirm(asset_id=created.asset.asset_id,claim=Claim('cn-stock:600519','annual',
        '2025-01-01','2025-12-31','annual'),expected_revision=0,expected_hash=digest,
        operation_id='confirm_synthetic',actor=actor,reason='synthetic',
        expected_locator=(basename,created.locator.version)).declaration


def make_request(declaration, *, generation='1'*32, parent=None):
    return PublishRequest(asset_id=declaration.asset_id,basename='one.pdf',pdf_hash=declaration.pdf_hash,
        metadata_revision=declaration.revision,locator_version=1,generation=generation,
        expected_parent_generation=parent,descriptor_digest='sha256:'+'d'*64,
        source_blob_digest=declaration.pdf_hash,parser_identity='parser:v1',chunker_identity='chunker:v1',
        embedding_identity='model:v1',embedding_dimension=32,chunk_count=2,actor=declaration.actor,reason='synthetic')


@pytest.fixture
def v1_db(tmp_path):
    path=tmp_path/'metadata.sqlite3'
    fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600); os.close(fd)
    with MetadataStore(path) as store: make_confirmed(store)
    return path


@pytest.fixture
def authority(v1_db, tmp_path):
    from financial_report_fetcher.trusted_index_schema import upgrade_v1_to_v2
    from financial_report_fetcher.trusted_index_authority import IndexAuthority
    upgrade_v1_to_v2(v1_db, backup_path=tmp_path/'backup.sqlite3')
    with MetadataStore.open_existing(v1_db) as store:
        yield IndexAuthority(store)


@pytest.fixture
def publish_request(v1_db):
    with MetadataStore.open_readonly(v1_db) as store:
        locator=store.get_locator('one.pdf')
        return make_request(store.get(locator.asset_id))
