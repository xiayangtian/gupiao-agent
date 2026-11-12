import json
import sqlite3
import uuid
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone

from .trusted_metadata_models import (
    Asset, AuditEvent, Claim, Declaration, Locator, LocatorMismatch,
    MetadataError, OperationIdReuse, OperationResult, SchemaError, StorageError,
    ValidationError, UnknownAsset, StaleRevision, HashMismatch, HashConflict, StoredOperation,
    _basename, _integer, _match, _reason,
)

SCHEMA = "CREATE TABLE assets (\n  asset_id TEXT PRIMARY KEY,\n  pdf_hash TEXT NOT NULL,\n  created_at TEXT NOT NULL,\n  UNIQUE(asset_id,pdf_hash),\n  CHECK(length(pdf_hash)=71 AND substr(pdf_hash,1,7)='sha256:'\n        AND substr(pdf_hash,8) NOT GLOB '*[^0-9a-f]*')\n);\nCREATE TABLE revisions (\n  asset_id TEXT NOT NULL,\n  revision INTEGER NOT NULL CHECK(revision>=1),\n  schema_version INTEGER NOT NULL CHECK(schema_version=1),\n  status TEXT NOT NULL CHECK(status IN ('confirmed','revoked')),\n  pdf_hash TEXT NOT NULL,\n  company_ref TEXT NOT NULL CHECK(company_ref GLOB 'cn-stock:[0-9][0-9][0-9][0-9][0-9][0-9]' AND length(company_ref)=15),\n  report_type TEXT NOT NULL CHECK(report_type IN ('annual','semi_annual','quarterly','custom')),\n  period_start TEXT NOT NULL CHECK(length(period_start)=10),\n  period_end TEXT NOT NULL CHECK(length(period_end)=10 AND period_start<=period_end),\n  period_kind TEXT NOT NULL,\n  disclosure_date TEXT CHECK(disclosure_date IS NULL OR length(disclosure_date)=10),\n  actor TEXT NOT NULL,\n  source TEXT NOT NULL CHECK(source='user_declaration'),\n  reason TEXT NOT NULL CHECK(length(reason) BETWEEN 1 AND 1000),\n  confirmed_at TEXT NOT NULL,\n  supersedes_revision INTEGER,\n  PRIMARY KEY(asset_id,revision),\n  UNIQUE(asset_id,revision,pdf_hash),\n  FOREIGN KEY(asset_id,pdf_hash) REFERENCES assets(asset_id,pdf_hash),\n  FOREIGN KEY(asset_id,supersedes_revision) REFERENCES revisions(asset_id,revision),\n  CHECK((revision=1 AND supersedes_revision IS NULL) OR\n        (revision>1 AND supersedes_revision IS NOT NULL AND supersedes_revision=revision-1)),\n  CHECK((report_type='annual' AND period_kind='annual') OR\n        (report_type='semi_annual' AND period_kind='semi_annual') OR\n        (report_type='quarterly' AND period_kind IN ('single_quarter','year_to_date')) OR\n        (report_type='custom' AND period_kind='custom'))\n);\n-- 内容身份的首个已确认声明永久保留；撤销不释放该hash给另一身份。\nCREATE TABLE hash_identities (\n  pdf_hash TEXT PRIMARY KEY,\n  identity_json TEXT NOT NULL,\n  first_asset_id TEXT NOT NULL,\n  first_revision INTEGER NOT NULL,\n  FOREIGN KEY(first_asset_id,first_revision,pdf_hash) REFERENCES revisions(asset_id,revision,pdf_hash)\n);\n-- blocked只单向设为1，无本阶段解封入口。\nCREATE TABLE hash_state (\n  pdf_hash TEXT PRIMARY KEY REFERENCES hash_identities(pdf_hash),\n  blocked INTEGER NOT NULL CHECK(blocked=1),\n  first_conflict_operation_id TEXT NOT NULL UNIQUE\n    REFERENCES operations(operation_id) DEFERRABLE INITIALLY DEFERRED\n);\nCREATE TABLE locators (\n  basename TEXT PRIMARY KEY,\n  version INTEGER NOT NULL CHECK(version>=1),\n  asset_id TEXT NOT NULL,\n  pdf_hash TEXT NOT NULL,\n  available INTEGER NOT NULL CHECK(available IN (0,1)),\n  FOREIGN KEY(asset_id,pdf_hash) REFERENCES assets(asset_id,pdf_hash)\n);\nCREATE TABLE locator_history (\n  basename TEXT NOT NULL,\n  version INTEGER NOT NULL,\n  asset_id TEXT NOT NULL,\n  pdf_hash TEXT NOT NULL,\n  available INTEGER NOT NULL CHECK(available IN (0,1)),\n  operation_id TEXT NOT NULL UNIQUE\n    REFERENCES operations(operation_id) DEFERRABLE INITIALLY DEFERRED,\n  PRIMARY KEY(basename,version),\n  FOREIGN KEY(asset_id,pdf_hash) REFERENCES assets(asset_id,pdf_hash)\n);\nCREATE TABLE operations (\n  operation_id TEXT PRIMARY KEY,\n  request_json TEXT NOT NULL,\n  action TEXT NOT NULL,\n  outcome TEXT NOT NULL CHECK(outcome IN ('success','rejected')),\n  result_json TEXT,\n  error_code TEXT,\n  error_message TEXT,\n  CHECK((outcome='success' AND result_json IS NOT NULL AND error_code IS NULL AND error_message IS NULL)\n     OR (outcome='rejected' AND result_json IS NULL AND error_code IS NOT NULL AND error_message IS NOT NULL))\n);\nCREATE TABLE audit (\n  event_id INTEGER PRIMARY KEY AUTOINCREMENT,\n  operation_id TEXT NOT NULL REFERENCES operations(operation_id),\n  action TEXT NOT NULL,\n  outcome TEXT NOT NULL CHECK(outcome IN ('success','rejected','operation_id_reuse')),\n  error_code TEXT,\n  asset_id TEXT REFERENCES assets(asset_id),\n  pdf_hash TEXT,\n  before_revision INTEGER,\n  after_revision INTEGER,\n  actor TEXT NOT NULL,\n  reason TEXT NOT NULL,\n  occurred_at TEXT NOT NULL,\n  FOREIGN KEY(asset_id,before_revision) REFERENCES revisions(asset_id,revision),\n  FOREIGN KEY(asset_id,after_revision) REFERENCES revisions(asset_id,revision)\n);"


TABLES = ("assets", "revisions", "hash_identities", "operations", "audit", "locator_history", "hash_state")


def _initialize(connection):
    connection.executescript(SCHEMA)
    for table in TABLES:
        for verb in ("UPDATE", "DELETE"):
            connection.execute(
                f"CREATE TRIGGER {table}_no_{verb.lower()} BEFORE {verb} ON {table} "
                "BEGIN SELECT RAISE(ABORT, 'immutable metadata'); END"
            )


def _canonical_request(action: str, parameters: dict[str, object]) -> str:
    def convert(value):
        if is_dataclass(value):
            return asdict(value)
        raise TypeError("unsupported request value")
    return json.dumps({"action": action, **parameters}, sort_keys=True,
                      separators=(',', ':'), ensure_ascii=False, allow_nan=False,
                      default=convert)


def _encode_result(result: OperationResult) -> str:
    return json.dumps(asdict(result), sort_keys=True, separators=(',', ':'),
                      ensure_ascii=False, allow_nan=False)


def _decode_result(payload: str) -> OperationResult:
    try:
        data = json.loads(payload)
        asset = Asset(**data['asset'])
        declaration = data['declaration']
        if declaration is not None:
            declaration = dict(declaration)
            declaration['claim'] = Claim(**declaration['claim'])
            declaration = Declaration(**declaration)
        locator = None if data['locator'] is None else Locator(**data['locator'])
        return OperationResult(data['operation_id'], data['action'], asset, declaration, locator)
    except (ValueError, TypeError, KeyError, ValidationError) as exc:
        raise StorageError('invalid operation result') from exc


def _error_from_code(code: str, message: str) -> MetadataError:
    errors = {cls.__name__: cls for cls in (ValidationError, UnknownAsset, StaleRevision,
              HashMismatch, HashConflict, LocatorMismatch)}
    if code not in errors or not isinstance(message, str):
        raise StorageError('invalid operation error')
    return errors[code](message)


def _validate_schema(connection, *, strict=False):
    version = connection.execute('PRAGMA user_version').fetchone()[0]
    if version == 2:
        from .trusted_index_schema import validate_v2
        validate_v2(connection)
        return
    if version != 1:
        raise SchemaError('unsupported metadata schema')
    with sqlite3.connect(':memory:') as expected:
        _initialize(expected)
        definitions = expected.execute("SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name").fetchall()
    actual = connection.execute("SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name").fetchall()
    matches = set(definitions) == set(actual) if strict else set(definitions).issubset(actual)
    if not matches or connection.execute('PRAGMA quick_check').fetchall() != [('ok',)] or connection.execute('PRAGMA foreign_key_check').fetchall():
        raise SchemaError('invalid metadata schema')


class MetadataStore:
    @classmethod
    def open_readonly(cls, db_path, *, timeout=5.0):
        return cls._open_existing(db_path, timeout=timeout, readonly=True)

    @classmethod
    def open_existing(cls, db_path, *, timeout=5.0):
        return cls._open_existing(db_path, timeout=timeout, readonly=False)

    @classmethod
    def _open_existing(cls, db_path, *, timeout, readonly):
        from pathlib import Path
        obj = cls.__new__(cls)
        obj.connection = None
        obj._readonly = readonly
        try:
            uri = Path(db_path).as_uri() + ('?mode=ro' if readonly else '?mode=rw')
            obj.connection = sqlite3.connect(uri, uri=True, timeout=timeout, isolation_level=None)
            if readonly:
                obj.connection.execute('PRAGMA query_only=ON')
            obj.connection.execute('PRAGMA foreign_keys=ON')
            _validate_schema(obj.connection, strict=True)
            return obj
        except sqlite3.Error as exc:
            if obj.connection is not None:
                obj.connection.close()
            raise StorageError('metadata storage unavailable') from exc
        except BaseException:
            if obj.connection is not None:
                obj.connection.close()
            raise

    def __init__(self, db_path, *, timeout=5.0):
        self.connection = None
        self._readonly = False
        try:
            self.connection = sqlite3.connect(db_path, timeout=timeout, isolation_level=None)
            self.connection.execute("PRAGMA foreign_keys=ON")
            version = self.connection.execute("PRAGMA user_version").fetchone()[0]
            objects = self.connection.execute("SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name").fetchall()
            if version == 0 and not objects:
                # executescript commits implicitly, so include the transaction in its script.
                self.connection.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
                for table in TABLES:
                    for verb in ("UPDATE", "DELETE"):
                        self.connection.execute(f"CREATE TRIGGER {table}_no_{verb.lower()} BEFORE {verb} ON {table} BEGIN SELECT RAISE(ABORT, 'immutable metadata'); END")
                self.connection.execute("PRAGMA user_version=1")
                self.connection.execute("COMMIT")
            _validate_schema(self.connection)
        except sqlite3.Error as exc:
            if self.connection is not None:
                self.connection.close()
            raise StorageError("metadata storage unavailable") from exc
        except BaseException:
            if self.connection is not None:
                self.connection.close()
            raise

    def close(self):
        self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def _run_transaction(self, *, action, parameters, operation_id, write):
        if self._readonly:
            raise StorageError('metadata store is read only')
        request = _canonical_request(action, parameters)
        result = None
        committed_error = None
        try:
            self.connection.execute('BEGIN IMMEDIATE')
            previous = self.connection.execute(
                'SELECT request_json,outcome,result_json,error_code,error_message FROM operations WHERE operation_id=?',
                (operation_id,)).fetchone()
            if previous is not None:
                if previous[0] != request:
                    self.connection.execute(
                        "INSERT INTO audit(operation_id,action,outcome,error_code,actor,reason,occurred_at) VALUES (?,?,?,?,?,?,?)",
                        (operation_id, action, 'operation_id_reuse', 'OperationIdReuse',
                         parameters['actor'], parameters['reason'], datetime.now(timezone.utc).isoformat()))
                    committed_error = OperationIdReuse('operation id reused')
                elif previous[1] == 'success':
                    result = _decode_result(previous[2])
                elif previous[1] == 'rejected':
                    committed_error = _error_from_code(previous[3], previous[4])
                else:
                    raise StorageError('invalid operation outcome')
            else:
                result, committed_error, audit_context = write()
                now = datetime.now(timezone.utc).isoformat()
                if committed_error is None:
                    self.connection.execute('INSERT INTO operations VALUES (?,?,?,?,?,?,?)',
                        (operation_id, request, action, 'success', _encode_result(result), None, None))
                    asset_id, pdf_hash = result.asset.asset_id, result.asset.pdf_hash
                    outcome, code = 'success', None
                else:
                    code = type(committed_error).__name__
                    self.connection.execute('INSERT INTO operations VALUES (?,?,?,?,?,?,?)',
                        (operation_id, request, action, 'rejected', None, code, str(committed_error)))
                    asset_id, pdf_hash, outcome = None, None, 'rejected'
                before = after = None
                if audit_context is not None:
                    asset_id, pdf_hash, before, after = audit_context
                if result is not None and result.declaration is not None and action in ('confirm', 'revoke'):
                    after = result.declaration.revision
                    before = result.declaration.supersedes_revision
                self.connection.execute(
                    'INSERT INTO audit(operation_id,action,outcome,error_code,asset_id,pdf_hash,before_revision,after_revision,actor,reason,occurred_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                    (operation_id, action, outcome, code, asset_id, pdf_hash, before, after,
                     parameters['actor'], parameters['reason'], now))
            self.connection.execute('COMMIT')
        except BaseException as exc:
            if self.connection.in_transaction:
                try:
                    self.connection.execute('ROLLBACK')
                except sqlite3.Error:
                    self.connection.close()
            if isinstance(exc, sqlite3.Error):
                raise StorageError('metadata transaction unavailable') from exc
            raise
        if committed_error is not None:
            raise committed_error
        return result

    def create_asset(self, *, pdf_hash, basename, expected_locator_version, operation_id, actor, reason):
        _match(pdf_hash, r'sha256:[0-9a-f]{64}')
        _basename(basename)
        _integer(expected_locator_version, 0)
        _match(operation_id, r'[A-Za-z0-9_-]{1,128}')
        _match(actor, r'local-uid:[0-9]+')
        _reason(reason)
        parameters = dict(pdf_hash=pdf_hash, basename=basename,
                          expected_locator_version=expected_locator_version, actor=actor, reason=reason)

        def write():
            current = self.connection.execute(
                'SELECT version,available FROM locators WHERE basename=?', (basename,)).fetchone()
            if (current is None and expected_locator_version != 0 or
                    current is not None and (current[1] or current[0] != expected_locator_version)):
                return None, LocatorMismatch('locator version or availability mismatch'), None
            version = 1 if current is None else current[0] + 1
            asset = Asset(uuid.uuid4().hex, pdf_hash)
            locator = Locator(basename, version, asset.asset_id, pdf_hash, True)
            result = OperationResult(operation_id, 'create_asset', asset, None, locator)
            now = datetime.now(timezone.utc).isoformat()
            self.connection.execute('SAVEPOINT create_locator')
            self.connection.execute('INSERT INTO assets VALUES (?,?,?)', (asset.asset_id, pdf_hash, now))
            if current is None:
                self.connection.execute('INSERT INTO locators VALUES (?,?,?,?,1)',
                                        (basename, version, asset.asset_id, pdf_hash))
            else:
                cursor = self.connection.execute('UPDATE locators SET version=?,asset_id=?,pdf_hash=?,available=1 WHERE basename=? AND version=?',
                                        (version, asset.asset_id, pdf_hash, basename, expected_locator_version))
                if cursor.rowcount != 1:
                    self.connection.execute('ROLLBACK TO create_locator')
                    self.connection.execute('RELEASE create_locator')
                    return None, LocatorMismatch('locator version mismatch'), None
            self.connection.execute('RELEASE create_locator')
            self.connection.execute('INSERT INTO locator_history VALUES (?,?,?,?,1,?)',
                                    (basename, version, asset.asset_id, pdf_hash, operation_id))
            return result, None, None

        return self._run_transaction(action='create_asset', parameters=parameters,
                                     operation_id=operation_id, write=write)

    def read_operation(self, operation_id):
        _match(operation_id, r'[A-Za-z0-9_-]{1,128}')
        try:
            row = self.connection.execute('SELECT request_json,action,outcome,result_json,error_code,error_message FROM operations WHERE operation_id=?', (operation_id,)).fetchone()
            if row is None:
                return None
            request, action, outcome, result_json, error_code, error_message = row
            decoded = json.loads(request)
            if (not isinstance(decoded, dict) or decoded.get('action') != action or
                    json.dumps(decoded, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False) != request):
                raise ValueError('invalid request')
            if outcome == 'success' and result_json is not None and error_code is None and error_message is None:
                result = _decode_result(result_json)
                if result.operation_id != operation_id or result.action != action:
                    raise ValueError('invalid result')
                return StoredOperation(request, action, result, None)
            if outcome == 'rejected' and result_json is None and error_code is not None and error_message is not None:
                return StoredOperation(request, action, None, _error_from_code(error_code, error_message))
            raise ValueError('invalid outcome')
        except (sqlite3.Error, ValueError, TypeError, KeyError, ValidationError) as exc:
            raise StorageError('metadata storage unavailable') from exc

    def list_audit(self, *, operation_id=None):
        if operation_id is not None:
            _match(operation_id, r'[A-Za-z0-9_-]{1,128}')
        try:
            sql = 'SELECT event_id,operation_id,action,outcome,error_code,asset_id,pdf_hash,before_revision,after_revision,actor,reason,occurred_at FROM audit'
            rows = self.connection.execute(sql + (' WHERE operation_id=?' if operation_id is not None else '') + ' ORDER BY event_id',
                                           (operation_id,) if operation_id is not None else ())
            return tuple(AuditEvent(*row) for row in rows)
        except sqlite3.Error as exc:
            raise StorageError('metadata storage unavailable') from exc

    def confirm(self, *, asset_id, claim, expected_revision, expected_hash, operation_id, actor, reason, expected_locator=None):
        _match(asset_id, r'[0-9a-f]{32}')
        if not isinstance(claim, Claim):
            raise ValidationError('invalid claim')
        claim = Claim(claim.company_ref, claim.report_type, claim.period_start, claim.period_end,
                      claim.period_kind, claim.disclosure_date)
        _integer(expected_revision, 0)
        _match(expected_hash, r'sha256:[0-9a-f]{64}')
        _match(operation_id, r'[A-Za-z0-9_-]{1,128}')
        _match(actor, r'local-uid:[0-9]+')
        _reason(reason)
        if expected_locator is not None:
            if not isinstance(expected_locator, tuple) or len(expected_locator) != 2:
                raise ValidationError('invalid locator')
            _basename(expected_locator[0])
            _integer(expected_locator[1], 0)
        parameters = dict(asset_id=asset_id, claim=claim, expected_revision=expected_revision,
                          expected_hash=expected_hash, actor=actor, reason=reason,
                          expected_locator=expected_locator)

        def write():
            row = self.connection.execute('SELECT asset_id,pdf_hash FROM assets WHERE asset_id=?',
                                          (asset_id,)).fetchone()
            if row is None:
                return None, UnknownAsset('unknown asset'), None
            asset = Asset(*row)
            revision = self.connection.execute(
                'SELECT COALESCE(MAX(revision),0) FROM revisions WHERE asset_id=?', (asset_id,)).fetchone()[0]
            audit_context = (asset.asset_id, asset.pdf_hash, revision or None, revision or None)
            if expected_locator is not None:
                location = self.connection.execute(
                    'SELECT version,asset_id,pdf_hash,available FROM locators WHERE basename=?',
                    (expected_locator[0],)).fetchone()
                if location != (expected_locator[1], asset_id, asset.pdf_hash, 1):
                    return None, LocatorMismatch('locator mismatch'), audit_context
            if revision != expected_revision:
                return None, StaleRevision('revision mismatch'), audit_context
            if asset.pdf_hash != expected_hash:
                return None, HashMismatch('hash mismatch'), audit_context
            if self.connection.execute('SELECT 1 FROM hash_state WHERE pdf_hash=?', (asset.pdf_hash,)).fetchone():
                return None, HashConflict('hash blocked'), audit_context
            identity = asdict(claim)
            del identity['disclosure_date']
            identity_json = json.dumps(identity, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
            existing = self.connection.execute('SELECT identity_json FROM hash_identities WHERE pdf_hash=?',
                                               (asset.pdf_hash,)).fetchone()
            if existing is not None and existing[0] != identity_json:
                self.connection.execute('INSERT OR IGNORE INTO hash_state VALUES (?,1,?)', (asset.pdf_hash, operation_id))
                return None, HashConflict('hash identity conflict'), audit_context
            now = datetime.now(timezone.utc).isoformat()
            next_revision = revision + 1
            declaration = Declaration(asset_id, next_revision, 'confirmed', asset.pdf_hash, claim,
                                      actor, 'user_declaration', reason, now, revision or None)
            self.connection.execute('INSERT INTO revisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (asset_id, next_revision, 1, 'confirmed', asset.pdf_hash, claim.company_ref,
                 claim.report_type, claim.period_start, claim.period_end, claim.period_kind,
                 claim.disclosure_date, actor, 'user_declaration', reason, now, revision or None))
            if existing is None:
                self.connection.execute('INSERT INTO hash_identities VALUES (?,?,?,?)',
                                        (asset.pdf_hash, identity_json, asset_id, next_revision))
            return OperationResult(operation_id, 'confirm', asset, declaration, None), None, None

        return self._run_transaction(action='confirm', parameters=parameters,
                                     operation_id=operation_id, write=write)

    def revoke(self, *, asset_id, expected_revision, expected_hash, operation_id, actor, reason):
        _match(asset_id, r'[0-9a-f]{32}')
        _integer(expected_revision, 0)
        _match(expected_hash, r'sha256:[0-9a-f]{64}')
        _match(operation_id, r'[A-Za-z0-9_-]{1,128}')
        _match(actor, r'local-uid:[0-9]+')
        _reason(reason)
        parameters = dict(asset_id=asset_id, expected_revision=expected_revision,
                          expected_hash=expected_hash, actor=actor, reason=reason)

        def write():
            row = self.connection.execute('SELECT asset_id,pdf_hash FROM assets WHERE asset_id=?',
                                          (asset_id,)).fetchone()
            if row is None:
                return None, UnknownAsset('unknown asset'), None
            asset = Asset(*row)
            current = self.get(asset_id)
            revision = current.revision if current else 0
            context = (asset_id, asset.pdf_hash, revision or None, revision or None)
            if revision != expected_revision:
                return None, StaleRevision('revision mismatch'), context
            if asset.pdf_hash != expected_hash:
                return None, HashMismatch('hash mismatch'), context
            if current is None or current.status != 'confirmed':
                return None, ValidationError('asset is not confirmed'), context
            declaration = Declaration(asset_id, revision + 1, 'revoked', asset.pdf_hash,
                                      current.claim, actor, 'user_declaration', reason,
                                      current.confirmed_at, revision)
            c = current.claim
            self.connection.execute('INSERT INTO revisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (asset_id, revision + 1, 1, 'revoked', asset.pdf_hash, c.company_ref,
                 c.report_type, c.period_start, c.period_end, c.period_kind, c.disclosure_date,
                 actor, 'user_declaration', reason, current.confirmed_at, revision))
            return OperationResult(operation_id, 'revoke', asset, declaration, None), None, None

        return self._run_transaction(action='revoke', parameters=parameters,
                                     operation_id=operation_id, write=write)

    def get_asset(self, asset_id):
        _match(asset_id, r'[0-9a-f]{32}')
        try:
            row = self.connection.execute('SELECT asset_id,pdf_hash FROM assets WHERE asset_id=?', (asset_id,)).fetchone()
            return None if row is None else Asset(*row)
        except sqlite3.Error as exc:
            raise StorageError('metadata storage unavailable') from exc

    @staticmethod
    def _declaration(row):
        return Declaration(row[0], row[1], row[2], row[3], Claim(*row[4:10]), *row[10:])

    def get(self, asset_id):
        _match(asset_id, r'[0-9a-f]{32}')
        try:
            row = self.connection.execute(
                'SELECT asset_id,revision,status,pdf_hash,company_ref,report_type,period_start,period_end,period_kind,disclosure_date,actor,source,reason,confirmed_at,supersedes_revision FROM revisions WHERE asset_id=? ORDER BY revision DESC LIMIT 1', (asset_id,)).fetchone()
            return None if row is None else self._declaration(row)
        except sqlite3.Error as exc:
            raise StorageError('metadata storage unavailable') from exc

    def list_revisions(self, asset_id):
        _match(asset_id, r'[0-9a-f]{32}')
        try:
            rows = self.connection.execute(
                'SELECT asset_id,revision,status,pdf_hash,company_ref,report_type,period_start,period_end,period_kind,disclosure_date,actor,source,reason,confirmed_at,supersedes_revision FROM revisions WHERE asset_id=? ORDER BY revision', (asset_id,))
            return tuple(self._declaration(row) for row in rows)
        except sqlite3.Error as exc:
            raise StorageError('metadata storage unavailable') from exc

    def is_hash_blocked(self, pdf_hash):
        _match(pdf_hash, r'sha256:[0-9a-f]{64}')
        try:
            return self.connection.execute('SELECT 1 FROM hash_state WHERE pdf_hash=?', (pdf_hash,)).fetchone() is not None
        except sqlite3.Error as exc:
            raise StorageError('metadata storage unavailable') from exc

    def require_confirmed(self, asset_id):
        _match(asset_id, r'[0-9a-f]{32}')
        try:
            row = self.connection.execute(
                'SELECT EXISTS(SELECT 1 FROM hash_state h WHERE h.pdf_hash=a.pdf_hash), '
                'r.asset_id,r.revision,r.status,r.pdf_hash,r.company_ref,r.report_type,'
                'r.period_start,r.period_end,r.period_kind,r.disclosure_date,r.actor,r.source,'
                'r.reason,r.confirmed_at,r.supersedes_revision '
                'FROM assets a LEFT JOIN revisions r ON r.asset_id=a.asset_id AND '
                'r.revision=(SELECT MAX(revision) FROM revisions WHERE asset_id=a.asset_id) '
                'WHERE a.asset_id=?', (asset_id,)).fetchone()
        except sqlite3.Error as exc:
            raise StorageError('metadata storage unavailable') from exc
        if row is None:
            raise UnknownAsset('unknown asset')
        if row[0]:
            raise HashConflict('hash blocked')
        if row[1] is None or row[3] != 'confirmed':
            raise ValidationError('asset is not confirmed')
        return self._declaration(row[1:])

    def rebind_locator(self, *, asset_id, new_basename, expected_hash, expected_revision, expected_locator_version, operation_id, actor, reason):
        _match(asset_id, r'[0-9a-f]{32}')
        _basename(new_basename)
        _match(expected_hash, r'sha256:[0-9a-f]{64}')
        _integer(expected_revision, 0)
        _integer(expected_locator_version, 0)
        _match(operation_id, r'[A-Za-z0-9_-]{1,128}')
        _match(actor, r'local-uid:[0-9]+')
        _reason(reason)
        parameters = dict(asset_id=asset_id, new_basename=new_basename, expected_hash=expected_hash,
                          expected_revision=expected_revision, expected_locator_version=expected_locator_version,
                          actor=actor, reason=reason)

        def write():
            asset = self.get_asset(asset_id)
            if asset is None:
                return None, UnknownAsset('unknown asset'), None
            declaration = self.get(asset_id)
            revision = declaration.revision if declaration else 0
            context = (asset_id, asset.pdf_hash, revision or None, revision or None)
            if revision != expected_revision:
                return None, StaleRevision('revision mismatch'), context
            if asset.pdf_hash != expected_hash:
                return None, HashMismatch('hash mismatch'), context
            if self.is_hash_blocked(asset.pdf_hash):
                return None, HashConflict('hash blocked'), context
            current = self.connection.execute('SELECT version,available FROM locators WHERE basename=?', (new_basename,)).fetchone()
            if (current is None and expected_locator_version != 0 or
                    current is not None and (current[1] or current[0] != expected_locator_version)):
                return None, LocatorMismatch('locator version or availability mismatch'), context
            version = expected_locator_version + 1
            if current is None:
                self.connection.execute('INSERT INTO locators VALUES (?,?,?,?,1)', (new_basename, version, asset_id, asset.pdf_hash))
            else:
                cursor = self.connection.execute('UPDATE locators SET version=?,asset_id=?,pdf_hash=?,available=1 WHERE basename=? AND version=?',
                                                 (version, asset_id, asset.pdf_hash, new_basename, expected_locator_version))
                if cursor.rowcount != 1:
                    return None, LocatorMismatch('locator version mismatch'), context
            self.connection.execute('INSERT INTO locator_history VALUES (?,?,?,?,1,?)', (new_basename, version, asset_id, asset.pdf_hash, operation_id))
            locator = Locator(new_basename, version, asset_id, asset.pdf_hash, True)
            return OperationResult(operation_id, 'rebind_locator', asset, declaration, locator), None, context

        return self._run_transaction(action='rebind_locator', parameters=parameters, operation_id=operation_id, write=write)

    def mark_unavailable(self, *, basename, expected_locator_version, operation_id, actor, reason):
        _basename(basename)
        _integer(expected_locator_version, 0)
        _match(operation_id, r'[A-Za-z0-9_-]{1,128}')
        _match(actor, r'local-uid:[0-9]+')
        _reason(reason)
        parameters = dict(basename=basename, expected_locator_version=expected_locator_version, actor=actor, reason=reason)

        def write():
            current = self.get_locator(basename)
            if current is None or not current.available or current.version != expected_locator_version:
                return None, LocatorMismatch('locator version or availability mismatch'), None
            asset = Asset(current.asset_id, current.pdf_hash)
            declaration = self.get(asset.asset_id)
            revision = declaration.revision if declaration else None
            context = (asset.asset_id, asset.pdf_hash, revision, revision)
            version = current.version + 1
            cursor = self.connection.execute('UPDATE locators SET version=?,available=0 WHERE basename=? AND version=?',
                                             (version, basename, expected_locator_version))
            if cursor.rowcount != 1:
                return None, LocatorMismatch('locator version mismatch'), context
            self.connection.execute('INSERT INTO locator_history VALUES (?,?,?,?,0,?)', (basename, version, asset.asset_id, asset.pdf_hash, operation_id))
            locator = Locator(basename, version, asset.asset_id, asset.pdf_hash, False)
            return OperationResult(operation_id, 'mark_unavailable', asset, declaration, locator), None, context

        return self._run_transaction(action='mark_unavailable', parameters=parameters, operation_id=operation_id, write=write)

    def get_locator(self, basename):
        _basename(basename)
        try:
            row = self.connection.execute('SELECT basename,version,asset_id,pdf_hash,available FROM locators WHERE basename=?', (basename,)).fetchone()
            return None if row is None else Locator(*row[:4], bool(row[4]))
        except sqlite3.Error as exc:
            raise StorageError('metadata storage unavailable') from exc

    def list_locators(self, asset_id):
        _match(asset_id, r'[0-9a-f]{32}')
        try:
            rows = self.connection.execute('SELECT basename,version,asset_id,pdf_hash,available FROM locators WHERE asset_id=? ORDER BY basename', (asset_id,))
            return tuple(Locator(*row[:4], bool(row[4])) for row in rows)
        except sqlite3.Error as exc:
            raise StorageError('metadata storage unavailable') from exc
