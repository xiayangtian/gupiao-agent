from dataclasses import replace
import json
import pytest

from financial_report_fetcher.trusted_index_models import (
    PublishRequest, IndexValidationError, encode_request, decode_request,
)


@pytest.fixture
def publish_request():
    return PublishRequest(asset_id='a'*32, basename='one.pdf', pdf_hash='sha256:'+'b'*64,
        metadata_revision=1, locator_version=1, generation='c'*32,
        expected_parent_generation=None, descriptor_digest='sha256:'+'d'*64,
        source_blob_digest='sha256:'+'b'*64, parser_identity='parser:v1',
        chunker_identity='chunker:v1', embedding_identity='model:v1',
        embedding_dimension=32, chunk_count=2, actor='local-uid:1', reason='synthetic')


def test_canonical_roundtrip_and_all_fields_bound(publish_request):
    original=encode_request(publish_request)
    assert decode_request(original)==publish_request
    values={'asset_id':'e'*32,'basename':'two.pdf','pdf_hash':'sha256:'+'f'*64,
       'metadata_revision':2,'locator_version':2,'generation':'f'*32,
       'expected_parent_generation':'1'*32,'descriptor_digest':'sha256:'+'e'*64,
       'source_blob_digest':'sha256:'+'f'*64,'parser_identity':'parser:v2',
       'chunker_identity':'chunker:v2','embedding_identity':'model:v2',
       'embedding_dimension':64,'chunk_count':3,'actor':'local-uid:2','reason':'other'}
    for field,value in values.items():
        changes={field:value}
        if field=='pdf_hash': changes['source_blob_digest']=value
        if field=='source_blob_digest': changes['pdf_hash']=value
        assert encode_request(replace(publish_request,**changes)) != original


@pytest.mark.parametrize('field,value',[
    ('metadata_revision',True),('metadata_revision',0),('metadata_revision',2**31),
    ('locator_version',0),('chunk_count',0),('embedding_dimension',65537),
    ('basename','bad\x1b.pdf'),('parser_identity','x\n'),('chunker_identity',''),
    ('embedding_identity','x'*4097),('embedding_identity','display-name-only'),('pdf_hash','sha256:'+'f'*64),
    ('asset_id','A'*32),('expected_parent_generation','c'*32)])
def test_invalid_request_is_rejected(publish_request,field,value):
    with pytest.raises(IndexValidationError): replace(publish_request,**{field:value})


def test_string_subclasses_rejected(publish_request):
    class String(str): pass
    with pytest.raises(IndexValidationError): replace(publish_request,asset_id=String('a'*32))


def test_decoder_rejects_noncanonical_and_duplicate_fields(publish_request):
    original=encode_request(publish_request)
    for invalid in ('{"schema_version":1,"schema_version":1}',original+' ',
                    json.dumps({'schema_version':2}),original.replace('"schema_version":1','"schema_version":2')):
        with pytest.raises(IndexValidationError): decode_request(invalid)
