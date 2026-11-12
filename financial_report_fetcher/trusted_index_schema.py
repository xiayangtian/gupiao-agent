"""Explicit, offline-only metadata schema upgrade; no automatic migration."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import time

from .trusted_index_models import IndexSchemaError, IndexStorageError

V2_STATEMENTS = (
"""CREATE TABLE d3_operations (
  operation_id TEXT PRIMARY KEY,
  request_json TEXT NOT NULL,
  outcome TEXT NOT NULL CHECK(outcome IN ('success','rejected')),
  error_code TEXT,
  CHECK((outcome='success' AND error_code IS NULL)
     OR (outcome='rejected' AND error_code IS NOT NULL AND error_code IN
       ('NotConfirmed','RevisionMismatch','HashMismatch','LocatorMismatch',
        'ParentMismatch','GenerationExists')))
)""",
"""CREATE TABLE d3_publications (
  sequence INTEGER PRIMARY KEY AUTOINCREMENT,
  operation_id TEXT NOT NULL UNIQUE REFERENCES d3_operations(operation_id)
    DEFERRABLE INITIALLY DEFERRED,
  asset_id TEXT NOT NULL,
  pdf_hash TEXT NOT NULL,
  metadata_revision INTEGER NOT NULL CHECK(metadata_revision>=1),
  generation TEXT NOT NULL UNIQUE,
  parent_generation TEXT REFERENCES d3_publications(generation),
  descriptor_digest TEXT NOT NULL,
  source_blob_digest TEXT NOT NULL CHECK(source_blob_digest=pdf_hash),
  request_json TEXT NOT NULL,
  occurred_at TEXT NOT NULL,
  FOREIGN KEY(asset_id,metadata_revision,pdf_hash)
    REFERENCES revisions(asset_id,revision,pdf_hash)
)""",
"CREATE INDEX d3_publications_asset_sequence ON d3_publications(asset_id,sequence)",
"""CREATE TABLE d3_audit (
  event_id INTEGER PRIMARY KEY AUTOINCREMENT,
  operation_id TEXT NOT NULL REFERENCES d3_operations(operation_id),
  outcome TEXT NOT NULL CHECK(outcome IN ('success','rejected','operation_id_reuse')),
  error_code TEXT,
  actor TEXT NOT NULL,
  reason TEXT NOT NULL,
  occurred_at TEXT NOT NULL
)""",
)
V2_TRIGGERS = tuple(f"CREATE TRIGGER {table}_no_{verb.lower()} BEFORE {verb} ON {table} BEGIN SELECT RAISE(ABORT, 'immutable metadata'); END"
                    for table in ('d3_operations','d3_publications','d3_audit') for verb in ('UPDATE','DELETE'))


def append_schema(connection):
    for statement in (*V2_STATEMENTS,*V2_TRIGGERS):
        connection.execute(statement)


def validate_v2(connection):
    from .trusted_metadata import _initialize
    from .trusted_metadata_models import SchemaError
    if connection.execute('PRAGMA user_version').fetchone() != (2,):
        raise SchemaError('unsupported metadata schema')
    with sqlite3.connect(':memory:') as reference:
        _initialize(reference)
        append_schema(reference)
        expected=reference.execute("SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name").fetchall()
    actual=connection.execute("SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name").fetchall()
    if actual != expected or connection.execute('PRAGMA quick_check').fetchall()!=[('ok',)] or connection.execute('PRAGMA foreign_key_check').fetchall():
        raise SchemaError('invalid metadata schema')


def _safe_parent(path):
    if type(path) is not Path and not isinstance(path, Path):
        raise IndexSchemaError('invalid path')
    if not path.is_absolute() or '..' in path.parts:
        raise IndexSchemaError('invalid path')
    fd=os.open('/',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        for name in path.parent.parts[1:]:
            nxt=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
            os.close(fd); fd=nxt
            s=os.fstat(fd)
            if s.st_uid not in (0,os.geteuid()) or stat.S_IMODE(s.st_mode)&0o022:
                raise IndexSchemaError('unsafe ancestor')
        final=os.fstat(fd)
        if final.st_uid != os.geteuid() or stat.S_IMODE(final.st_mode) != 0o700:
            raise IndexSchemaError('unsafe private parent')
        return fd
    except BaseException:
        os.close(fd)
        raise


def _db_check(fd):
    s=os.fstat(fd)
    if not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid() or s.st_nlink != 1 or stat.S_IMODE(s.st_mode)!=0o600:
        raise IndexSchemaError('unsafe database')
    return s


def _same_entry(parent, name, fd):
    expected=os.fstat(fd)
    actual=os.stat(name,dir_fd=parent,follow_symlinks=False)
    if (expected.st_dev,expected.st_ino,expected.st_mode,expected.st_uid,expected.st_nlink) != (actual.st_dev,actual.st_ino,actual.st_mode,actual.st_uid,actual.st_nlink):
        raise IndexSchemaError('database path changed')


def _content_digest(connection):
    digest=hashlib.sha256()
    names=[r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    for name in names:
        digest.update((name+'\0').encode())
        quoted='"'+name.replace('"','""')+'"'
        for row in connection.execute(f'SELECT * FROM {quoted} ORDER BY rowid'):
            encoded=json.dumps(row,ensure_ascii=True,separators=(',', ':'),allow_nan=False,
                default=lambda value: {'bytes_hex':value.hex()} if isinstance(value,bytes) else str(value)).encode()
            digest.update(len(encoded).to_bytes(8,'big')); digest.update(encoded)
    return digest.digest()


def upgrade_v1_to_v2(db_path: Path, *, backup_path: Path, timeout: float = 5.0) -> None:
    from .trusted_metadata import _validate_schema
    from .trusted_metadata_models import SchemaError
    if not isinstance(db_path,Path) or not isinstance(backup_path,Path) or db_path == backup_path:
        raise IndexSchemaError('invalid paths')
    source_parent=backup_parent=source_fd=backup_fd=None
    source=backup=None
    try:
        source_parent=_safe_parent(db_path); backup_parent=_safe_parent(backup_path)
        source_fd=os.open(db_path.name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=source_parent)
        _db_check(source_fd)
        _same_entry(source_parent,db_path.name,source_fd)
        source=sqlite3.connect(db_path.as_uri()+'?mode=rw',uri=True,timeout=timeout,isolation_level=None)
        source.execute('PRAGMA foreign_keys=ON')
        _validate_schema(source,strict=True)
        backup_fd=os.open(backup_path.name,os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=backup_parent)
        _db_check(backup_fd)
        _same_entry(source_parent,db_path.name,source_fd)
        _same_entry(backup_parent,backup_path.name,backup_fd)
        backup=sqlite3.connect(backup_path.as_uri()+'?mode=rw',uri=True,timeout=timeout,isolation_level=None)
        deadline=time.monotonic()+5.0
        def progress(status, remaining, total):
            if time.monotonic()>deadline:
                raise IndexStorageError('backup timeout')
        source.backup(backup,pages=64,progress=progress,sleep=.05)
        backup.close(); backup=None
        os.fsync(backup_fd); os.fsync(backup_parent)
        backup=sqlite3.connect(backup_path.as_uri()+'?mode=ro',uri=True,timeout=timeout,isolation_level=None)
        backup.execute('PRAGMA query_only=ON'); backup.execute('PRAGMA foreign_keys=ON')
        _validate_schema(backup,strict=True)
        _same_entry(source_parent,db_path.name,source_fd)
        _same_entry(backup_parent,backup_path.name,backup_fd)
        source.execute('BEGIN EXCLUSIVE')
        _validate_schema(source,strict=True)
        if _content_digest(source)!=_content_digest(backup):
            raise IndexSchemaError('source changed after backup')
        append_schema(source)
        source.execute('PRAGMA user_version=2')
        validate_v2(source)
        source.execute('COMMIT')
    except (sqlite3.Error,OSError,SchemaError) as exc:
        raise IndexStorageError('upgrade unavailable') from exc
    finally:
        if source is not None:
            if source.in_transaction: source.execute('ROLLBACK')
            source.close()
        if backup is not None: backup.close()
        for fd in (backup_fd,source_fd,backup_parent,source_parent):
            if fd is not None: os.close(fd)
