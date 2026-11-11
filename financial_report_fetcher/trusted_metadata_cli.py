"""TTY-only local declarations. Not connected to RAG or web services."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

from .trusted_metadata import MetadataStore, _canonical_request
from .trusted_metadata_deployment import open_deployment, ensure_private_database, production_spec, recheck_deployment
from .trusted_metadata_files import open_pdf, hash_open_pdf, recheck_pdf
from .trusted_metadata_models import (Claim, MetadataError, SchemaError, StorageError,
                                      ValidationError, _basename, _match, _reason)
from .trusted_metadata_preflight import read_preflight, classify_operation


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError('invalid_arguments')


def _parser():
    parser = _Parser(add_help=False, allow_abbrev=False)
    sub = parser.add_subparsers(dest='action', required=True, parser_class=_Parser)
    for name in ('prepare', 'inspect'):
        p = sub.add_parser(name, add_help=False, allow_abbrev=False)
        p.add_argument('--basename', required=True)
    p = sub.add_parser('confirm', add_help=False, allow_abbrev=False)
    for name in ('basename', 'company-ref', 'report-type', 'period-start', 'period-end', 'period-kind',
                 'expected-hash', 'expected-revision', 'expected-locator-version', 'operation-id', 'reason'):
        p.add_argument('--'+name, required=True)
    p.add_argument('--asset-id'); p.add_argument('--disclosure-date')
    p = sub.add_parser('revoke', add_help=False, allow_abbrev=False)
    for name in ('asset-id', 'expected-hash', 'expected-revision', 'operation-id', 'reason'):
        p.add_argument('--'+name, required=True)
    return parser


def _integer(value, minimum=0):
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or len(value) > 12:
        raise ValidationError('invalid_integer')
    number = int(value)
    if number < minimum:
        raise ValidationError('invalid_integer')
    return number


def _parse(argv):
    args = _parser().parse_args(argv)
    if args.action in ('prepare','inspect','confirm'):
        _basename(args.basename)
        if any(ord(c) < 32 or ord(c) == 127 for c in args.basename):
            raise ValidationError('unsafe_name')
    if args.action in ('confirm','revoke'):
        _match(args.expected_hash, r'sha256:[0-9a-f]{64}')
        _match(args.operation_id, r'[A-Za-z0-9_-]{1,120}')
        _reason(args.reason)
        args.expected_revision = _integer(args.expected_revision, 1 if args.action == 'revoke' else 0)
        if args.asset_id is not None:
            _match(args.asset_id, r'[0-9a-f]{32}')
    if args.action == 'confirm':
        args.expected_locator_version = _integer(args.expected_locator_version)
        args.claim = Claim(args.company_ref, args.report_type, args.period_start, args.period_end,
                           args.period_kind, args.disclosure_date)
        if args.asset_id is None and args.expected_revision != 0:
            raise ValidationError('asset_required')
    return args


def _tty(stdin, stderr):
    return bool(stdin.isatty() and stderr.isatty())


def _display(stderr, data):
    stderr.write(json.dumps(data, ensure_ascii=True, sort_keys=True, default=str) + '\n')
    stderr.flush()


def _approve(stdin, stderr, expected):
    stderr.write('输入 ' + expected + ' 确认，其他输入取消：\n')
    stderr.flush()
    line = stdin.readline(256)
    if not line.endswith('\n'):
        return False
    line = line[:-1]
    if line.endswith('\r'):
        line = line[:-1]
    return line == expected


def _actor():
    return f'local-uid:{os.geteuid()}'


def _stored(ops, key):
    return dict(ops).get(key)


def _asset_operation_id(args, actor):
    intent = {
        'version': 1, 'operation_id': args.operation_id, 'basename': args.basename,
        'expected_hash': args.expected_hash, 'expected_revision': args.expected_revision,
        'expected_locator_version': args.expected_locator_version, 'actor': actor,
        'reason': args.reason, 'company_ref': args.claim.company_ref,
        'report_type': args.claim.report_type, 'period_start': args.claim.period_start,
        'period_end': args.claim.period_end, 'period_kind': args.claim.period_kind,
        'disclosure_date': args.claim.disclosure_date,
    }
    encoded = json.dumps(intent, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')
    return 'asset_' + hashlib.sha256(encoded).hexdigest()


def _prepare_confirm(args, handles, actual):
    if actual != args.expected_hash:
        raise ValidationError('hash_mismatch')
    actor = _actor()
    asset_op = _asset_operation_id(args, actor)
    confirm_op = args.operation_id+'_confirm'
    operations = (asset_op, confirm_op) if args.asset_id is None else (confirm_op,)
    pre = read_preflight(handles.database_path, basename=args.basename, asset_id=args.asset_id, operation_ids=operations, pdf_hash=actual)
    asset = pre.asset
    create_state = 'absent'
    if args.asset_id is None:
        create_parameters = dict(pdf_hash=actual, basename=args.basename,
            expected_locator_version=args.expected_locator_version, actor=actor, reason=args.reason)
        saved = _stored(pre.operations, asset_op)
        create_state = classify_operation(saved, _canonical_request('create_asset', create_parameters))
        if create_state == 'rejected':
            raise saved.error
        if create_state == 'success':
            asset = saved.result.asset
            if (pre.locator is None or not pre.locator.available or pre.locator.asset_id != asset.asset_id
                    or pre.locator.pdf_hash != actual or pre.locator.version != saved.result.locator.version):
                raise ValidationError('locator_mismatch')
        elif create_state == 'absent':
            if _stored(pre.operations, confirm_op) is not None:
                raise ValidationError('operation_already_used')
            if pre.locator is not None and (pre.locator.available or pre.locator.version != args.expected_locator_version):
                raise ValidationError('locator_mismatch')
            if pre.locator is None and args.expected_locator_version != 0:
                raise ValidationError('locator_mismatch')
            asset = None
        else:
            # Defer operation-id reuse to D1 after explicit confirmation for audit.
            asset = None
    elif (asset is None or pre.declaration is None or asset.pdf_hash != actual
          or pre.locator is None or not pre.locator.available
          or pre.locator.asset_id != args.asset_id or pre.locator.version != args.expected_locator_version):
        raise ValidationError('locator_mismatch')
    if pre.hash_blocked:
        raise ValidationError('hash_blocked')
    if asset is not None and pre.declaration is not None and pre.declaration.asset_id == asset.asset_id:
        revision = pre.declaration.revision
    else:
        revision = 0
    locator_version = (pre.locator.version if args.asset_id is None and create_state == 'success'
                       else args.expected_locator_version)
    confirm_state = 'absent'
    if asset is not None:
        params = dict(asset_id=asset.asset_id, claim=args.claim, expected_revision=args.expected_revision,
                      expected_hash=actual, actor=actor, reason=args.reason,
                      expected_locator=(args.basename, locator_version))
        saved_confirm = _stored(pre.operations, confirm_op)
        confirm_state = classify_operation(saved_confirm, _canonical_request('confirm', params))
        if confirm_state == 'rejected':
            raise saved_confirm.error
    if confirm_state not in ('success','reuse') and create_state != 'reuse' and revision != args.expected_revision:
        raise ValidationError('stale_revision')
    return actor, asset, create_state, confirm_state, pre


def _confirm(args, handles, stdin, stderr):
    with open_pdf(handles.reports_fd, args.basename) as opened:
        actual = hash_open_pdf(opened)
        actor, asset, create_state, confirm_state, pre = _prepare_confirm(args, handles, actual)
        stderr.write('声明不等于内容核验，登记不等于已可检索；审计原因不应包含秘密。\n')
        _display(stderr, {'basename':args.basename, 'sha256':actual, 'company_ref':args.claim.company_ref,
            'report_type':args.claim.report_type, 'period_start':args.claim.period_start,
            'period_end':args.claim.period_end, 'period_kind':args.claim.period_kind,
            'disclosure_date':args.claim.disclosure_date, 'expected_revision':args.expected_revision,
            'expected_locator_version':args.expected_locator_version, 'asset_id':args.asset_id,
            'operation_id':args.operation_id, 'actor':actor,
            'source':'user_declaration', 'reason':args.reason,
            'notice':'声明不等于内容核验，登记不等于已可检索；审计原因不应包含秘密'})
        if not _approve(stdin, stderr, 'CONFIRM '+actual):
            return 1
        recheck_pdf(opened, actual)
        recheck_deployment(handles)
        if confirm_state == 'success' and create_state != 'reuse':
            _display(stderr, {'status':'original_operation_succeeded',
                              'notice':'历史操作已成功，不代表当前声明仍有效'})
            return 0
        path = ensure_private_database(handles)
        try:
            with MetadataStore(path) as store:
                if args.asset_id is None:
                    if create_state == 'success':
                        created = _stored(pre.operations, _asset_operation_id(args, actor)).result
                    else:
                        created = store.create_asset(pdf_hash=actual, basename=args.basename,
                            expected_locator_version=args.expected_locator_version,
                            operation_id=_asset_operation_id(args, actor), actor=actor, reason=args.reason)
                    asset_id = created.asset.asset_id
                    locator_version = created.locator.version
                else:
                    asset_id = args.asset_id
                    locator_version = args.expected_locator_version
                store.confirm(asset_id=asset_id, claim=args.claim, expected_revision=args.expected_revision,
                    expected_hash=actual, expected_locator=(args.basename, locator_version),
                    operation_id=args.operation_id+'_confirm', actor=actor, reason=args.reason)
        except (MetadataError, OSError):
            stderr.write('已进入写入阶段；可能保留待确认资产、空库或审计记录，请检查后再操作。\n')
            raise
        _display(stderr, {'status':'confirmed','asset_id':asset_id})
        return 0


def _revoke(args, handles, stdin, stderr):
    pre = read_preflight(handles.database_path, basename=None, asset_id=args.asset_id, operation_ids=(args.operation_id,))
    actor = _actor()
    params = dict(asset_id=args.asset_id, expected_revision=args.expected_revision,
                  expected_hash=args.expected_hash, actor=actor, reason=args.reason)
    saved = _stored(pre.operations, args.operation_id)
    state = classify_operation(saved, _canonical_request('revoke', params))
    if state == 'rejected':
        raise saved.error
    if (pre.asset is None or pre.asset.pdf_hash != args.expected_hash or pre.declaration is None or
            (state not in ('success','reuse') and pre.declaration.revision != args.expected_revision)):
        raise ValidationError('asset_or_revision_mismatch')
    _display(stderr, {'asset_id':args.asset_id,'expected_hash':args.expected_hash,
                      'expected_revision':args.expected_revision,'reason':args.reason,'actor':actor,
                      'notice':'撤销只追加声明，不删除 PDF 或索引；审计原因不应包含秘密'})
    if not _approve(stdin, stderr, f'REVOKE {args.asset_id} {args.expected_revision}'):
        return 1
    recheck_deployment(handles)
    if state == 'success':
        _display(stderr, {'status':'already_revoked'})
        return 0
    try:
        with MetadataStore.open_existing(handles.database_path) as store:
            store.revoke(**params, operation_id=args.operation_id)
    except (MetadataError, OSError):
        stderr.write('已进入写入阶段；事务可能已产生审计记录，请检查后再操作。\n')
        raise
    _display(stderr, {'status':'revoked'})
    return 0


def _run(args, deployment, stdin, stderr):
    with open_deployment(deployment) as handles:
        if args.action == 'prepare':
            with open_pdf(handles.reports_fd, args.basename) as opened:
                digest = hash_open_pdf(opened)
                pre = read_preflight(handles.database_path, basename=args.basename, asset_id=None, operation_ids=(), pdf_hash=digest)
                recheck_pdf(opened, digest)
                recheck_deployment(handles)
                _display(stderr, {'basename':args.basename,'sha256':digest,
                    'asset_id':pre.asset.asset_id if pre.asset else None,
                    'revision':pre.declaration.revision if pre.declaration else 0,
                    'locator_version':pre.locator.version if pre.locator else 0,
                    'hash_blocked':pre.hash_blocked,
                    'notice':'声明不等于内容核验，登记不等于已可检索'})
                return 0
        if args.action == 'inspect':
            stderr.write('未核验当前文件字节。\n')
            pre = read_preflight(handles.database_path, basename=args.basename, asset_id=None, operation_ids=())
            _display(stderr, {'basename':args.basename, 'asset':pre.asset, 'declaration':pre.declaration,
                              'locator':pre.locator, 'hash_blocked':pre.hash_blocked,
                              'notice':'未核验当前文件字节'})
            return 0
        if args.action == 'confirm':
            return _confirm(args, handles, stdin, stderr)
        return _revoke(args, handles, stdin, stderr)


def run_cli(argv, *, deployment, stdin, stderr):
    if not _tty(stdin, stderr):
        return 2
    try:
        args = _parse(argv)
        return _run(args, deployment, stdin, stderr)
    except StorageError:
        _display(stderr, {'error':'storage_unavailable'})
        return 3
    except (MetadataError, ValueError, OSError, TypeError):
        _display(stderr, {'error':'request_rejected'})
        return 2


def main(argv=None):
    if not _tty(sys.stdin, sys.stderr):
        return 2
    try:
        args = _parse(sys.argv[1:] if argv is None else argv)
        deployment = production_spec(Path(__file__).absolute())
        return _run(args, deployment, sys.stdin, sys.stderr)
    except StorageError:
        _display(sys.stderr, {'error':'storage_unavailable'})
        return 3
    except (MetadataError, ValueError, OSError, TypeError):
        _display(sys.stderr, {'error':'request_rejected'})
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
