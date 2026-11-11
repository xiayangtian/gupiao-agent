import hashlib
import io

import pytest

from tests.unit.trusted_metadata_d2_helpers import synthetic_deployment
from financial_report_fetcher.trusted_metadata import MetadataStore


class TtyBuffer(io.StringIO):
    def isatty(self): return True


def case(tmp_path):
    spec=synthetic_deployment(tmp_path)
    content=b'%PDF-1.7\nsynthetic\n'
    (spec.reports_target/'one.pdf').write_bytes(content)
    digest='sha256:'+hashlib.sha256(content).hexdigest()
    args=['confirm','--basename','one.pdf','--company-ref','cn-stock:600519','--report-type','annual',
          '--period-start','2025-01-01','--period-end','2025-12-31','--period-kind','annual',
          '--expected-hash',digest,'--expected-revision','0','--expected-locator-version','0',
          '--operation-id','op1','--reason','synthetic declaration']
    return spec, digest, args


def invoke(spec, args, response=''):
    from financial_report_fetcher.trusted_metadata_cli import run_cli
    out=TtyBuffer()
    rc=run_cli(args, deployment=spec, stdin=TtyBuffer(response), stderr=out)
    return rc,out.getvalue()


@pytest.mark.parametrize('option,value', [
    ('--basename','two.pdf'), ('--company-ref','cn-stock:000001'),
    ('--report-type','custom'), ('--period-start','2025-02-01'),
    ('--period-end','2025-11-30'), ('--period-kind','custom'),
    ('--expected-hash','sha256:'+'f'*64), ('--expected-locator-version','1'),
    ('--operation-id','op2'), ('--reason','other reason'),
])
def test_internal_asset_key_binds_complete_confirmation_intent(tmp_path, option, value):
    from financial_report_fetcher.trusted_metadata_cli import _parse, _asset_operation_id
    spec,digest,args=case(tmp_path)
    original=_parse(args)
    changed=list(args); changed[changed.index(option)+1]=value
    if option == '--report-type': changed[changed.index('--period-kind')+1]='custom'
    if option == '--period-kind': changed[changed.index('--report-type')+1]='custom'
    assert _asset_operation_id(original,'local-uid:1') != _asset_operation_id(_parse(changed),'local-uid:1')
    assert _asset_operation_id(original,'local-uid:1') != _asset_operation_id(original,'local-uid:2')
    extra=_parse(args+['--disclosure-date','2026-01-01'])
    assert _asset_operation_id(original,'local-uid:1') != _asset_operation_id(extra,'local-uid:1')
    assert _asset_operation_id(original,'local-uid:1') == _asset_operation_id(_parse(args),'local-uid:1')


def test_cancel_creates_no_private_storage(tmp_path):
    spec,digest,args=case(tmp_path)
    rc,_=invoke(spec,args,'NO\n')
    assert rc == 1 and not (spec.data_target/'trusted-report-metadata').exists()


def test_eof_without_newline_cancels_even_if_text_matches(tmp_path):
    spec,digest,args=case(tmp_path)
    assert invoke(spec,args,f'CONFIRM {digest}')[0] == 1
    assert not (spec.data_target/'trusted-report-metadata').exists()


def test_confirm_exact_replay_and_inspect_without_pdf_read(tmp_path):
    spec,digest,args=case(tmp_path)
    rc,out=invoke(spec,args,f'CONFIRM {digest}\n')
    assert rc == 0 and digest in out
    db=spec.data_target/'trusted-report-metadata'/'report_metadata.sqlite3'
    with MetadataStore(db) as store:
        locator=store.get_locator('one.pdf'); dec=store.get(locator.asset_id)
        assert dec.revision == 1 and dec.status == 'confirmed'
        assert len(store.list_audit()) == 2
    assert invoke(spec,args,f'CONFIRM {digest}\n')[0] == 0
    with MetadataStore(db) as store:
        assert len(store.list_audit()) == 2
    (spec.reports_target/'one.pdf').unlink()
    rc,out=invoke(spec,['inspect','--basename','one.pdf'])
    assert rc == 0 and '未核验' in out


def test_prepare_reads_only_file_not_creating_db(tmp_path):
    spec,digest,_=case(tmp_path)
    rc,out=invoke(spec,['prepare','--basename','one.pdf'])
    assert rc == 0 and digest in out
    assert not (spec.data_target/'trusted-report-metadata').exists()


def test_stale_hash_fails_before_creating_db(tmp_path):
    spec,digest,args=case(tmp_path)
    args[args.index('--expected-hash')+1]='sha256:'+'f'*64
    rc,_=invoke(spec,args,f'CONFIRM {digest}\n')
    assert rc == 2 and not (spec.data_target/'trusted-report-metadata').exists()


def test_changed_new_asset_intent_does_not_claim_existing_asset(tmp_path):
    spec,digest,args=case(tmp_path)
    assert invoke(spec,args,f'CONFIRM {digest}\n')[0] == 0
    changed=list(args); changed[changed.index('--reason')+1]='different reason'
    db=spec.data_target/'trusted-report-metadata'/'report_metadata.sqlite3'
    assert invoke(spec,changed,f'CONFIRM {digest}\n')[0] == 2
    with MetadataStore(db) as store: assert len(store.list_audit()) == 2


def test_same_user_operation_cannot_create_second_asset(tmp_path):
    spec,digest,args=case(tmp_path)
    assert invoke(spec,args,f'CONFIRM {digest}\n')[0] == 0
    (spec.reports_target/'two.pdf').write_bytes((spec.reports_target/'one.pdf').read_bytes())
    changed=list(args); changed[changed.index('--basename')+1]='two.pdf'
    assert invoke(spec,changed,f'CONFIRM {digest}\n')[0] == 2
    db=spec.data_target/'trusted-report-metadata'/'report_metadata.sqlite3'
    with MetadataStore(db) as store:
        assert store.get_locator('two.pdf') is None
        assert len(store.list_audit()) == 2


def test_existing_asset_operation_reuse_is_audited_after_confirmation(tmp_path):
    spec,digest,args=case(tmp_path)
    assert invoke(spec,args,f'CONFIRM {digest}\n')[0] == 0
    db=spec.data_target/'trusted-report-metadata'/'report_metadata.sqlite3'
    with MetadataStore(db) as store: asset=store.get_locator('one.pdf').asset_id
    changed=list(args)+['--asset-id',asset]
    changed[changed.index('--expected-locator-version')+1]='1'
    changed[changed.index('--reason')+1]='different reason'
    assert invoke(spec,changed,'NO\n')[0] == 1
    rc,out=invoke(spec,changed,f'CONFIRM {digest}\n')
    assert rc == 2 and '写入阶段' in out
    with MetadataStore(db) as store:
        events=store.list_audit(operation_id='op1_confirm')
        assert len(events) == 2 and events[-1].outcome == 'operation_id_reuse'


def test_replay_after_revocation_is_historical_not_current(tmp_path):
    spec,digest,args=case(tmp_path)
    assert invoke(spec,args,f'CONFIRM {digest}\n')[0] == 0
    db=spec.data_target/'trusted-report-metadata'/'report_metadata.sqlite3'
    with MetadataStore(db) as store: asset=store.get_locator('one.pdf').asset_id
    rev=['revoke','--asset-id',asset,'--expected-hash',digest,'--expected-revision','1','--operation-id','op2','--reason','synthetic revoke']
    assert invoke(spec,rev,f'REVOKE {asset} 1\n')[0] == 0
    rc,out=invoke(spec,args,f'CONFIRM {digest}\n')
    assert rc == 0 and 'original_operation_succeeded' in out
    with MetadataStore(db) as store: assert store.get(asset).status == 'revoked'


def test_main_passes_cli_source_to_production_spec_without_touching_real_data(monkeypatch):
    import sys
    import financial_report_fetcher.trusted_metadata_cli as cli
    from financial_report_fetcher.trusted_metadata_deployment import _SOURCE
    monkeypatch.setattr(cli,'__file__',str(_SOURCE/'financial_report_fetcher'/'trusted_metadata_cli.py'))
    monkeypatch.setattr(sys,'stdin',TtyBuffer())
    monkeypatch.setattr(sys,'stderr',TtyBuffer())
    seen=[]
    def no_io(args, deployment, stdin, stderr):
        seen.append(deployment.source_root)
        return 0
    monkeypatch.setattr(cli,'_run',no_io)
    assert cli.main(['prepare','--basename','one.pdf']) == 0
    assert seen == [_SOURCE]


def test_non_tty_rejected_before_deployment(tmp_path):
    from financial_report_fetcher.trusted_metadata_cli import run_cli
    rc=run_cli(['prepare','--basename','one.pdf'],deployment=None,stdin=io.StringIO(),stderr=TtyBuffer())
    assert rc == 2


def test_revoke_requires_confirmation_and_preserves_audit(tmp_path):
    spec,digest,args=case(tmp_path)
    assert invoke(spec,args,f'CONFIRM {digest}\n')[0] == 0
    db=spec.data_target/'trusted-report-metadata'/'report_metadata.sqlite3'
    with MetadataStore(db) as store: asset=store.get_locator('one.pdf').asset_id
    rev=['revoke','--asset-id',asset,'--expected-hash',digest,'--expected-revision','1','--operation-id','op2','--reason','synthetic revoke']
    assert invoke(spec,rev,'no\n')[0] == 1
    assert invoke(spec,rev,f'REVOKE {asset} 1\n')[0] == 0
    with MetadataStore(db) as store: assert store.get(asset).status == 'revoked'


def test_file_replaced_at_confirmation_rejected_without_writes(tmp_path):
    from financial_report_fetcher.trusted_metadata_cli import run_cli
    spec,digest,args=case(tmp_path)
    class ReplacingTty(TtyBuffer):
        def readline(self, *a):
            new=spec.reports_target/'replacement.pdf'; new.write_bytes(b'%PDF-1.7\\nother')
            __import__('os').replace(new,spec.reports_target/'one.pdf')
            return super().readline(*a)
    assert run_cli(args,deployment=spec,stdin=ReplacingTty(f'CONFIRM {digest}\n'),stderr=TtyBuffer()) == 2
    assert not (spec.data_target/'trusted-report-metadata').exists()


def test_revision_change_after_preflight_is_rejected_and_audited(tmp_path):
    from financial_report_fetcher.trusted_metadata_cli import run_cli
    from financial_report_fetcher.trusted_metadata_models import Claim
    spec,digest,args=case(tmp_path)
    assert invoke(spec,args,f'CONFIRM {digest}\n')[0] == 0
    db=spec.data_target/'trusted-report-metadata'/'report_metadata.sqlite3'
    with MetadataStore(db) as store: asset=store.get_locator('one.pdf').asset_id
    args=list(args)
    args += ['--asset-id',asset]
    args[args.index('--expected-revision')+1]='1'
    args[args.index('--expected-locator-version')+1]='1'
    args[args.index('--operation-id')+1]='op2'
    class RacingTty(TtyBuffer):
        def readline(self, *a):
            with MetadataStore(db) as store:
                store.confirm(asset_id=asset, claim=Claim('cn-stock:600519','annual','2025-01-01','2025-12-31','annual'),
                    expected_revision=1, expected_hash=digest, operation_id='race', actor=f'local-uid:{__import__("os").geteuid()}', reason='race', expected_locator=('one.pdf',1))
            return super().readline(*a)
    output=TtyBuffer()
    assert run_cli(args,deployment=spec,stdin=RacingTty(f'CONFIRM {digest}\n'),stderr=output) == 2
    assert '写入阶段' in output.getvalue()
    with MetadataStore(db) as store:
        assert store.get(asset).revision == 2
        assert store.list_audit(operation_id='op2_confirm')[0].error_code == 'StaleRevision'


def test_locator_change_after_preflight_is_rejected(tmp_path):
    from financial_report_fetcher.trusted_metadata_cli import run_cli
    import os
    spec,digest,args=case(tmp_path)
    assert invoke(spec,args,f'CONFIRM {digest}\n')[0] == 0
    db=spec.data_target/'trusted-report-metadata'/'report_metadata.sqlite3'
    with MetadataStore(db) as store: asset=store.get_locator('one.pdf').asset_id
    args=list(args)+['--asset-id',asset]
    for option,value in [('--expected-revision','1'),('--expected-locator-version','1'),('--operation-id','op2')]:
        args[args.index(option)+1]=value
    class RacingTty(TtyBuffer):
        def readline(self, *a):
            with MetadataStore(db) as store:
                store.mark_unavailable(basename='one.pdf',expected_locator_version=1,
                    operation_id='release',actor=f'local-uid:{os.geteuid()}',reason='race')
            return super().readline(*a)
    assert run_cli(args,deployment=spec,stdin=RacingTty(f'CONFIRM {digest}\n'),stderr=TtyBuffer()) == 2
    with MetadataStore(db) as store:
        assert store.get(asset).revision == 1 and not store.get_locator('one.pdf').available
        assert store.list_audit(operation_id='op2_confirm')[0].error_code == 'LocatorMismatch'


def test_lock_timeout_does_not_duplicate_or_confirm(tmp_path,monkeypatch):
    import sqlite3
    import financial_report_fetcher.trusted_metadata_cli as cli
    spec,digest,args=case(tmp_path)
    assert invoke(spec,args,f'CONFIRM {digest}\n')[0] == 0
    db=spec.data_target/'trusted-report-metadata'/'report_metadata.sqlite3'
    with MetadataStore(db) as store: asset=store.get_locator('one.pdf').asset_id
    args=list(args)+['--asset-id',asset]
    for option,value in [('--expected-revision','1'),('--expected-locator-version','1'),('--operation-id','op2')]:
        args[args.index(option)+1]=value
    original=MetadataStore
    monkeypatch.setattr(cli,'MetadataStore',lambda path: original(path,timeout=.05))
    lock=sqlite3.connect(db,isolation_level=None); lock.execute('BEGIN IMMEDIATE')
    try:
        code,out=invoke(spec,args,f'CONFIRM {digest}\n')
        assert code == 3 and '写入阶段' in out
    finally:
        lock.execute('ROLLBACK'); lock.close()
    with original(db) as store:
        assert store.get(asset).revision == 1 and store.read_operation('op2_confirm') is None


def test_conflicting_identity_blocks_hash_and_reports_partial_write(tmp_path):
    spec,digest,args=case(tmp_path)
    assert invoke(spec,args,f'CONFIRM {digest}\n')[0] == 0
    (spec.reports_target/'two.pdf').write_bytes((spec.reports_target/'one.pdf').read_bytes())
    other=list(args)
    for option,value in [('--basename','two.pdf'),('--company-ref','cn-stock:000001'),('--operation-id','other')]:
        other[other.index(option)+1]=value
    rc,out=invoke(spec,other,f'CONFIRM {digest}\n')
    assert rc == 2 and '写入阶段' in out
    db=spec.data_target/'trusted-report-metadata'/'report_metadata.sqlite3'
    with MetadataStore(db) as store:
        assert store.is_hash_blocked(digest)
        loc=store.get_locator('two.pdf'); assert loc is not None and store.get(loc.asset_id) is None
    before=(spec.data_target/'trusted-report-metadata'/'report_metadata.sqlite3').read_bytes()
    assert invoke(spec,other,f'CONFIRM {digest}\n')[0] == 2
    assert db.read_bytes() == before


def test_initialization_failure_reports_possible_empty_database(tmp_path,monkeypatch):
    import financial_report_fetcher.trusted_metadata_cli as cli
    from financial_report_fetcher.trusted_metadata_models import StorageError
    spec,digest,args=case(tmp_path)
    def fail(*a,**kw): raise StorageError('synthetic')
    monkeypatch.setattr(cli,'MetadataStore',fail)
    code,out=invoke(spec,args,f'CONFIRM {digest}\n')
    assert code == 3 and '写入阶段' in out
    db=spec.data_target/'trusted-report-metadata'/'report_metadata.sqlite3'
    assert db.is_file() and db.stat().st_size == 0


def test_unknown_option_and_control_name_rejected(tmp_path):
    spec,_,_=case(tmp_path)
    assert invoke(spec,['prepare','--basename','one.pdf','--root','/'])[0] == 2
    code,out=invoke(spec,['prepare','--basename','bad\x1b.pdf'])
    assert code == 2 and '\x1b' not in out and str(tmp_path) not in out
