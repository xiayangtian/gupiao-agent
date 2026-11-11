"""Durable model-call reservation primitive; NOT an authorization boundary.

Only the research assembly may supply authority-derived identities, input digests
and limits. This module alone never invokes a model or grants send permission.
"""
from __future__ import annotations
import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from webapp.research_models import ResearchAnalysis
from webapp.research_source_authority import ResearchSourceIdentity
from webapp.source_call_ledger import SQLiteSourceCallLedger

RESEARCH_MODEL_CALL_LIMIT = 4
_DIGEST = re.compile(r'^[0-9a-f]{64}$')
_ID = re.compile(r'^[A-Za-z0-9_-]{1,128}$')
_SECRET = re.compile(r'(?i)(?:\bsk-[A-Za-z0-9_-]{16,}|\bbearer\s+[^\s,;]+|data:[^,]{0,120};base64,)')

class ModelResultUnavailable(ValueError):
    """The durable call completed but its process-local result is gone."""


@dataclass(frozen=True)
class ModelClaim:
    disposition: str
    call_key: str
    call_id: str


def _payload(value):
    if not isinstance(value, dict) or set(value) != {'answer', 'analysis'}:
        raise ValueError('invalid model result')
    if not isinstance(value['answer'], str) or not value['answer'].strip():
        raise ValueError('invalid model result')
    if not isinstance(value['analysis'], dict):
        raise ValueError('invalid model result')
    analysis = ResearchAnalysis.from_dict(value['analysis'])
    if analysis.to_dict() != value['analysis']:
        raise ValueError('noncanonical model result')
    text = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))
    if len(text.encode('utf-8')) > 65536 or _SECRET.search(text):
        raise ValueError('unsafe model result')
    return text


class ResearchModelLedger:
    def __init__(self, source: SQLiteSourceCallLedger):
        if type(source) is not SQLiteSourceCallLedger:
            raise TypeError('concrete ledger required')
        self._source = source
        with source._lock:
            if not hasattr(source, '_ephemeral_model_results'):
                source._ephemeral_model_results = {}
        self._setup()

    def _setup(self):
        # Explicit model assembly only: ordinary application startup does not
        # create model tables or otherwise modify the existing storage schema.
        with self._source._lock:
            c = self._source._connection
            c.execute('BEGIN IMMEDIATE')
            try:
                expected = {'research_model_reservations', 'research_model_results',
                            'research_model_run_limits', 'research_model_send_permissions'}
                names = {row[0] for row in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'research_model_*'")}
                if names and names != expected:
                    raise ValueError('invalid model storage schema')
                if names and [row[1] for row in c.execute('PRAGMA table_info(research_model_results)')] != ['graph_run_id', 'call_id']:
                    raise ValueError('legacy model result storage requires explicit handling')
                c.execute('''CREATE TABLE IF NOT EXISTS research_model_reservations (
                    session_id TEXT NOT NULL, research_run_id TEXT NOT NULL, graph_run_id TEXT NOT NULL,
                    call_key TEXT NOT NULL, call_id TEXT NOT NULL, input_digest TEXT NOT NULL,
                    operation TEXT NOT NULL, status TEXT NOT NULL, step_id TEXT NOT NULL,
                    PRIMARY KEY(graph_run_id, call_key), UNIQUE(graph_run_id, call_id),
                    UNIQUE(graph_run_id, step_id, operation))''')
                c.execute('''CREATE TABLE IF NOT EXISTS research_model_results (
                    graph_run_id TEXT NOT NULL, call_id TEXT NOT NULL,
                    PRIMARY KEY(graph_run_id, call_id))''')
                c.execute('''CREATE TABLE IF NOT EXISTS research_model_run_limits (
                    graph_run_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, research_run_id TEXT NOT NULL,
                    max_calls INTEGER NOT NULL)''')
                c.execute('''CREATE TABLE IF NOT EXISTS research_model_send_permissions (
                    graph_run_id TEXT NOT NULL, call_key TEXT NOT NULL, consumed INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(graph_run_id, call_key), CHECK(consumed IN (0,1)))''')
                c.commit()
            except BaseException:
                c.rollback()
                raise

    @staticmethod
    def _identity(identity):
        if type(identity) is not ResearchSourceIdentity or any(not isinstance(v, str) or not _ID.fullmatch(v)
            for v in (identity.session_id, identity.research_run_id, identity.graph_run_id)):
            raise ValueError('invalid model identity')

    def reserve(self, identity, *, step_id, operation, input_digest, max_calls):
        self._identity(identity)
        if (not isinstance(step_id, str) or not _ID.fullmatch(step_id) or operation != 'synthesis.v1'
                or not isinstance(input_digest, str) or not _DIGEST.fullmatch(input_digest)
                or type(max_calls) is not int or not 0 <= max_calls <= RESEARCH_MODEL_CALL_LIMIT):
            raise ValueError('invalid model call')
        key = hashlib.sha256(json.dumps([step_id, operation, input_digest], separators=(',', ':')).encode()).hexdigest()
        with self._source._lock:
            c = self._source._connection; c.execute('BEGIN IMMEDIATE')
            try:
                self._source._reject_deleting(c, identity.session_id)
                limit = c.execute('SELECT session_id,research_run_id,max_calls FROM research_model_run_limits WHERE graph_run_id=?', (identity.graph_run_id,)).fetchone()
                if limit is None:
                    c.execute('INSERT INTO research_model_run_limits VALUES (?,?,?,?)', (identity.graph_run_id, identity.session_id, identity.research_run_id, max_calls))
                elif limit[:2] != (identity.session_id, identity.research_run_id) or type(limit[2]) is not int or max_calls > limit[2]:
                    raise ValueError('model budget cannot increase')
                elif max_calls < limit[2]:
                    c.execute('UPDATE research_model_run_limits SET max_calls=? WHERE graph_run_id=?', (max_calls, identity.graph_run_id))
                existing = c.execute('SELECT call_key FROM research_model_reservations WHERE graph_run_id=? AND step_id=? AND operation=?', (identity.graph_run_id, step_id, operation)).fetchone()
                if existing is not None and existing != (key,):
                    raise ValueError('model input changed')
                row = c.execute('SELECT session_id,research_run_id,call_id,status FROM research_model_reservations WHERE graph_run_id=? AND call_key=?', (identity.graph_run_id, key)).fetchone()
                if row:
                    if row[:2] != (identity.session_id, identity.research_run_id) or row[3] not in ('started', 'success'):
                        raise ValueError('model reservation conflict')
                    if row[3] == 'success':
                        saved = c.execute('SELECT call_id FROM research_model_results WHERE graph_run_id=? AND call_id=?', (identity.graph_run_id, row[2])).fetchone()
                        if saved is None:
                            raise ValueError('model result invalid')
                    result = ModelClaim('cached' if row[3] == 'success' and (identity.session_id, identity.graph_run_id, row[2]) in self._source._ephemeral_model_results else 'unknown', key, row[2])
                elif c.execute('SELECT COUNT(*) FROM research_model_reservations WHERE graph_run_id=?', (identity.graph_run_id,)).fetchone()[0] >= max_calls:
                    result = ModelClaim('budget_exhausted', key, '')
                else:
                    call_id = uuid.uuid4().hex
                    c.execute('INSERT INTO research_model_reservations VALUES (?,?,?,?,?,?,?,?,?)',
                              (identity.session_id, identity.research_run_id, identity.graph_run_id, key, call_id, input_digest, operation, 'started', step_id))
                    c.execute('INSERT INTO research_model_send_permissions(graph_run_id,call_key) VALUES (?,?)', (identity.graph_run_id, key))
                    result = ModelClaim('reserved', key, call_id)
                c.commit(); return result
            except BaseException:
                c.rollback(); raise

    def lookup_existing(self, identity, *, step_id, input_digest):
        """Read an existing call identity; never create a reservation."""
        self._identity(identity)
        if (not isinstance(step_id, str) or not _ID.fullmatch(step_id) or
                not isinstance(input_digest, str) or not _DIGEST.fullmatch(input_digest)):
            raise ValueError('invalid model reference')
        with self._source._lock:
            c = self._source._connection
            self._source._reject_deleting(c, identity.session_id)
            row = c.execute('SELECT session_id,research_run_id,call_id,input_digest,status FROM research_model_reservations WHERE graph_run_id=? AND step_id=? AND operation=?',
                            (identity.graph_run_id, step_id, 'synthesis.v1')).fetchone()
            if row is None:
                return None
            if row[:2] != (identity.session_id, identity.research_run_id) or row[3] != input_digest:
                raise ValueError('model input changed')
            if row[4] != 'success':
                raise ValueError('model outcome unknown')
            return row[2]

    def consume_send_permission(self, identity, claim):
        self._identity(identity)
        if type(claim) is not ModelClaim or claim.disposition != 'reserved':
            return False
        with self._source._lock:
            c = self._source._connection; c.execute('BEGIN IMMEDIATE')
            try:
                self._source._reject_deleting(c, identity.session_id)
                cursor = c.execute('''UPDATE research_model_send_permissions SET consumed=1
                    WHERE graph_run_id=? AND call_key=? AND consumed=0 AND EXISTS (
                        SELECT 1 FROM research_model_reservations r WHERE r.graph_run_id=? AND r.call_key=?
                        AND r.call_id=? AND r.session_id=? AND r.research_run_id=? AND r.status='started')''',
                    (identity.graph_run_id, claim.call_key, identity.graph_run_id, claim.call_key,
                     claim.call_id, identity.session_id, identity.research_run_id))
                c.commit(); return cursor.rowcount == 1
            except BaseException:
                c.rollback(); raise

    def complete(self, identity, claim, result):
        self._identity(identity)
        if type(claim) is not ModelClaim or claim.disposition != 'reserved':
            raise ValueError('invalid model claim')
        encoded = _payload(result)
        with self._source._lock:
            c = self._source._connection; c.execute('BEGIN IMMEDIATE')
            try:
                self._source._reject_deleting(c, identity.session_id)
                row = c.execute('SELECT session_id,research_run_id,status FROM research_model_reservations WHERE graph_run_id=? AND call_key=? AND call_id=?', (identity.graph_run_id, claim.call_key, claim.call_id)).fetchone()
                permission = c.execute('SELECT consumed FROM research_model_send_permissions WHERE graph_run_id=? AND call_key=?', (identity.graph_run_id, claim.call_key)).fetchone()
                if row != (identity.session_id, identity.research_run_id, 'started') or permission != (1,):
                    raise ValueError('model reservation unavailable')
                c.execute('INSERT INTO research_model_results VALUES (?,?)', (identity.graph_run_id, claim.call_id))
                c.execute("UPDATE research_model_reservations SET status='success' WHERE graph_run_id=? AND call_key=? AND call_id=?", (identity.graph_run_id, claim.call_key, claim.call_id))
                c.commit()
                cache = self._source._ephemeral_model_results
                while len(cache) >= 128:
                    del cache[next(iter(cache))]
                cache[(identity.session_id, identity.graph_run_id, claim.call_id)] = encoded
            except BaseException:
                c.rollback(); raise

    def restore(self, identity, call_id, *, input_digest):
        self._identity(identity)
        if not isinstance(call_id, str) or not _ID.fullmatch(call_id) or not isinstance(input_digest, str) or not _DIGEST.fullmatch(input_digest):
            raise ValueError('invalid model reference')
        with self._source._lock:
            c = self._source._connection; c.execute('BEGIN IMMEDIATE')
            try:
                self._source._reject_deleting(c, identity.session_id)
                row = c.execute('''SELECT r.session_id,r.research_run_id,r.input_digest,r.operation,r.status
                    FROM research_model_reservations r JOIN research_model_results p ON p.graph_run_id=r.graph_run_id AND p.call_id=r.call_id
                    WHERE r.graph_run_id=? AND r.call_id=?''', (identity.graph_run_id, call_id)).fetchone()
                if row != (identity.session_id, identity.research_run_id, input_digest, 'synthesis.v1', 'success'):
                    raise ValueError('model result unavailable')
                raw = self._source._ephemeral_model_results.get((identity.session_id, identity.graph_run_id, call_id))
                if raw is None:
                    raise ModelResultUnavailable('model result unavailable after restart')
                value = json.loads(raw)
                if _payload(value) != raw:
                    raise ValueError('model result invalid')
                c.commit(); return value
            except BaseException:
                c.rollback(); raise
