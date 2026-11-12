"""Database-only publication authority; this does not validate sealed index files."""
from datetime import datetime, timezone
import re
import sqlite3

from . import trusted_metadata_models as d1
from . import trusted_index_models as m

_ERRORS={cls.__name__:cls for cls in (m.NotConfirmed,m.RevisionMismatch,m.HashMismatch,
    m.LocatorMismatch,m.ParentMismatch,m.GenerationExists)}


def _operation_id(value):
    if type(value) is not str or re.fullmatch(r'[A-Za-z0-9_-]{1,128}',value) is None:
        raise m.IndexValidationError('invalid operation id')


def _asset(value):
    if type(value) is not str or re.fullmatch(r'[0-9a-f]{32}',value) is None:
        raise m.IndexValidationError('invalid identity')


class IndexAuthority:
    def __init__(self, store):
        self.store=store
        self.connection=store.connection
        try:
            if self.connection.execute('PRAGMA user_version').fetchone() != (2,):
                raise m.IndexSchemaError('v2 required')
        except sqlite3.Error as exc:
            raise m.IndexStorageError('authority unavailable') from exc

    def _decode(self,row):
        sequence, operation_id, asset, pdf_hash, revision, generation, parent, descriptor, blob, text, occurred = row
        try:
            request=m.decode_request(text)
            if (type(sequence) is not int or sequence < 1 or not isinstance(occurred,str) or not occurred or
                (asset,pdf_hash,revision,generation,parent,descriptor,blob) !=
                (request.asset_id,request.pdf_hash,request.metadata_revision,request.generation,
                 request.expected_parent_generation,request.descriptor_digest,request.source_blob_digest)):
                raise m.IndexStorageError('invalid publication')
            _operation_id(operation_id)
            return m.Publication(sequence,operation_id,request,occurred)
        except m.IndexValidationError as exc:
            raise m.IndexStorageError('invalid publication') from exc

    def read_operation(self, operation_id):
        _operation_id(operation_id)
        try:
            row=self.connection.execute('SELECT request_json,outcome,error_code FROM d3_operations WHERE operation_id=?',(operation_id,)).fetchone()
            if row is None: return None
            text,outcome,error=row
            request=m.decode_request(text)
            rows=self.connection.execute('SELECT sequence,operation_id,asset_id,pdf_hash,metadata_revision,generation,parent_generation,descriptor_digest,source_blob_digest,request_json,occurred_at FROM d3_publications WHERE operation_id=?',(operation_id,)).fetchall()
            if outcome=='success' and error is None and len(rows)==1:
                publication=self._decode(rows[0])
                if publication.request != request: raise m.IndexStorageError('invalid operation')
                return m.PublishOperation(request,publication,None)
            if outcome=='rejected' and error in _ERRORS and not rows:
                return m.PublishOperation(request,None,error)
            raise m.IndexStorageError('invalid operation')
        except (sqlite3.Error,m.IndexValidationError) as exc:
            raise m.IndexStorageError('authority unavailable') from exc

    def latest_publication(self, asset_id):
        _asset(asset_id)
        try:
            row=self.connection.execute('SELECT sequence,operation_id,asset_id,pdf_hash,metadata_revision,generation,parent_generation,descriptor_digest,source_blob_digest,request_json,occurred_at FROM d3_publications WHERE asset_id=? ORDER BY sequence DESC LIMIT 1',(asset_id,)).fetchone()
            if row is None: return None
            publication=self._decode(row)
            operation=self.read_operation(publication.operation_id)
            if operation is None or operation.publication != publication:
                raise m.IndexStorageError('invalid operation')
            return publication
        except sqlite3.Error as exc:
            raise m.IndexStorageError('authority unavailable') from exc

    def _current_guard(self,request):
        try:
            declaration=self.store.require_confirmed(request.asset_id)
        except (d1.UnknownAsset,d1.ValidationError,d1.HashConflict):
            raise m.NotConfirmed('not confirmed') from None
        except d1.StorageError as exc:
            raise m.IndexStorageError('authority unavailable') from exc
        if declaration.pdf_hash != request.pdf_hash: raise m.HashMismatch('hash mismatch')
        if declaration.revision != request.metadata_revision: raise m.RevisionMismatch('revision mismatch')
        try:
            locator=self.store.get_locator(request.basename)
        except d1.StorageError as exc:
            raise m.IndexStorageError('authority unavailable') from exc
        if (locator is None or not locator.available or locator.asset_id != request.asset_id or
            locator.pdf_hash != request.pdf_hash or locator.version != request.locator_version):
            raise m.LocatorMismatch('locator mismatch')

    def record_publication(self, request, *, operation_id):
        """Record database authorization only; callers must separately verify files."""
        if getattr(self.store,'_readonly',False): raise m.IndexStorageError('read only')
        _operation_id(operation_id)
        text=m.encode_request(request)
        if self.connection.in_transaction: raise m.IndexStorageError('nested transaction')
        pending_error=None; result=None
        try:
            self.connection.execute('BEGIN IMMEDIATE')
            existing=self.read_operation(operation_id)
            now=datetime.now(timezone.utc).isoformat()
            if existing is not None:
                if existing.request != request:
                    self.connection.execute('INSERT INTO d3_audit(operation_id,outcome,error_code,actor,reason,occurred_at) VALUES (?,?,?,?,?,?)',
                        (operation_id,'operation_id_reuse','OperationIdReuse',request.actor,request.reason,now))
                    pending_error=m.OperationIdReuse('operation id reused')
                elif existing.error_code is not None:
                    pending_error=_ERRORS[existing.error_code](existing.error_code)
                else:
                    result=existing.publication
            else:
                try:
                    self._current_guard(request)
                    previous=self.latest_publication(request.asset_id)
                    if (previous.request.generation if previous else None) != request.expected_parent_generation:
                        raise m.ParentMismatch('parent mismatch')
                    if self.connection.execute('SELECT 1 FROM d3_publications WHERE generation=?',(request.generation,)).fetchone():
                        raise m.GenerationExists('generation exists')
                except tuple(_ERRORS.values()) as exc:
                    pending_error=exc
                if pending_error is None:
                    self.connection.execute('INSERT INTO d3_operations VALUES (?,?,?,?)',(operation_id,text,'success',None))
                    cursor=self.connection.execute('INSERT INTO d3_publications(operation_id,asset_id,pdf_hash,metadata_revision,generation,parent_generation,descriptor_digest,source_blob_digest,request_json,occurred_at) VALUES (?,?,?,?,?,?,?,?,?,?)',
                        (operation_id,request.asset_id,request.pdf_hash,request.metadata_revision,request.generation,
                         request.expected_parent_generation,request.descriptor_digest,request.source_blob_digest,text,now))
                    result=m.Publication(cursor.lastrowid,operation_id,request,now)
                    outcome='success'; code=None
                else:
                    outcome='rejected'; code=type(pending_error).__name__
                    self.connection.execute('INSERT INTO d3_operations VALUES (?,?,?,?)',(operation_id,text,outcome,code))
                self.connection.execute('INSERT INTO d3_audit(operation_id,outcome,error_code,actor,reason,occurred_at) VALUES (?,?,?,?,?,?)',
                    (operation_id,outcome,code,request.actor,request.reason,now))
            self.connection.execute('COMMIT')
        except (sqlite3.Error,d1.StorageError) as exc:
            if self.connection.in_transaction: self.connection.execute('ROLLBACK')
            raise m.IndexStorageError('authority unavailable') from exc
        except BaseException:
            if self.connection.in_transaction: self.connection.execute('ROLLBACK')
            raise
        if pending_error is not None: raise pending_error
        return result

    def require_current(self, asset_id, *, generation):
        _asset(asset_id); _asset(generation)
        if self.connection.in_transaction: raise m.IndexStorageError('nested transaction')
        try:
            self.connection.execute('BEGIN')
            publication=self.latest_publication(asset_id)
            if publication is None or publication.request.generation != generation:
                raise m.NotConfirmed('publication unavailable')
            self._current_guard(publication.request)
            self.connection.execute('COMMIT')
            return publication
        except sqlite3.Error as exc:
            if self.connection.in_transaction: self.connection.execute('ROLLBACK')
            raise m.IndexStorageError('authority unavailable') from exc
        except BaseException:
            if self.connection.in_transaction: self.connection.execute('ROLLBACK')
            raise
