"""Durable per-run source-call idempotency and budget ledger."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from threading import RLock
from typing import Any, Literal


_DISPOSITION = Literal["reserved", "cached", "unknown", "budget_exhausted"]
_SECRET_RE = re.compile(r"(?i)(?:\bbearer\s+[^\s,;]+|\bsk-[A-Za-z0-9_-]{16,}\b)")
_DATA_URL_RE = re.compile(r"(?i)data:[^,]{0,120};base64,[A-Za-z0-9+/=]+")


@dataclass(frozen=True)
class SourceCallClaim:
    disposition: _DISPOSITION
    key: str
    call_id: str
    status: str = ""
    content: str = ""
    error_code: str = ""
    as_of: str = ""


class SQLiteSourceCallLedger:
    """Share the checkpoint SQLite connection/lock; store hashes and bounded output only."""

    RESEARCH_BINDING_MAX_BYTES = 65536

    def __init__(self, connection: sqlite3.Connection, lock: Any):
        if not isinstance(connection, sqlite3.Connection):
            raise ValueError("connection must be a SQLite connection")
        if not hasattr(lock, "__enter__") or not hasattr(lock, "__exit__"):
            raise ValueError("lock must be a context manager")
        self._connection = connection
        self._lock = lock

    def setup(self) -> None:
        with self._lock:
            self._connection.execute(
                """CREATE TABLE IF NOT EXISTS agent_source_call_ledger (
                    run_id TEXT NOT NULL,
                    call_key TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    category TEXT NOT NULL,
                    status TEXT NOT NULL,
                    call_id TEXT NOT NULL,
                    content TEXT NOT NULL DEFAULT '',
                    error_code TEXT NOT NULL DEFAULT '',
                    as_of TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (run_id, call_key)
                )"""
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_source_calls_run_category "
                "ON agent_source_call_ledger(run_id, category)"
            )
            self._connection.execute('''CREATE TABLE IF NOT EXISTS research_source_bindings (
                session_id TEXT NOT NULL, research_run_id TEXT NOT NULL, graph_run_id TEXT NOT NULL,
                call_id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY (graph_run_id, call_id))''')
            self._connection.execute('''CREATE TABLE IF NOT EXISTS research_source_reservations (
                graph_run_id TEXT NOT NULL, call_key TEXT NOT NULL, call_id TEXT NOT NULL,
                session_id TEXT NOT NULL, research_run_id TEXT NOT NULL,
                adapter_id TEXT NOT NULL, adapter_version TEXT NOT NULL, normalizer_version TEXT NOT NULL,
                payload_digest TEXT, PRIMARY KEY (graph_run_id, call_key))''')
            self._connection.execute('''CREATE TABLE IF NOT EXISTS research_deepseek_dispatch_permissions (
                graph_run_id TEXT NOT NULL, call_key TEXT NOT NULL, consumed INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (graph_run_id, call_key), CHECK (consumed IN (0, 1)))''')
            self._connection.execute('''CREATE TABLE IF NOT EXISTS research_versioned_bindings (
                graph_run_id TEXT NOT NULL, call_id TEXT NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY (graph_run_id, call_id))''')
            self._connection.execute('''CREATE TABLE IF NOT EXISTS research_session_deletions (
                session_id TEXT PRIMARY KEY NOT NULL, phase TEXT NOT NULL)''')
            self._connection.execute('''CREATE TABLE IF NOT EXISTS research_model_reservations (
                session_id TEXT NOT NULL, research_run_id TEXT NOT NULL, graph_run_id TEXT NOT NULL,
                call_key TEXT NOT NULL, call_id TEXT NOT NULL, input_digest TEXT NOT NULL,
                operation TEXT NOT NULL, status TEXT NOT NULL, step_id TEXT NOT NULL,
                PRIMARY KEY(graph_run_id, call_key), UNIQUE(graph_run_id, call_id),
                UNIQUE(graph_run_id, step_id, operation))''')
            self._connection.execute('''CREATE TABLE IF NOT EXISTS research_model_results (
                graph_run_id TEXT NOT NULL, call_id TEXT NOT NULL, payload TEXT NOT NULL,
                payload_digest TEXT NOT NULL, PRIMARY KEY(graph_run_id, call_id))''')
            self._connection.execute('''CREATE TABLE IF NOT EXISTS research_model_run_limits (
                graph_run_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, research_run_id TEXT NOT NULL,
                max_calls INTEGER NOT NULL)''')
            self._connection.execute('''CREATE TABLE IF NOT EXISTS research_model_send_permissions (
                graph_run_id TEXT NOT NULL, call_key TEXT NOT NULL, consumed INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(graph_run_id, call_key), CHECK(consumed IN (0,1)))''')
            self._connection.commit()

    @staticmethod
    def _fingerprint(scope: Mapping[str, Any], call: Any) -> str:
        payload = {
            "scope": dict(scope),
            "provider": call.provider,
            "operation": call.operation,
            "category": call.category,
            "arguments": dict(call.arguments),
        }
        serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    def usage(self, run_id: str) -> dict[str, int]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT category, COUNT(*) FROM agent_source_call_ledger "
                "WHERE run_id = ? AND category IN ('market', 'web') GROUP BY category",
                (run_id,),
            ).fetchall()
        usage = {"total": 0, "market": 0, "web": 0}
        for category, count in rows:
            usage[category] = int(count)
            usage["total"] += int(count)
        return usage

    def claim(self, *, run_id: str, scope: Mapping[str, Any], call: Any,
              limits: Mapping[str, int]) -> SourceCallClaim:
        return self._claim(run_id=run_id, scope=scope, call=call, limits=limits, research=None)

    def _claim(
        self, *, run_id: str, scope: Mapping[str, Any], call: Any,
        limits: Mapping[str, int], research: tuple[str, ...] | None,
    ) -> SourceCallClaim:
        if not isinstance(run_id, str) or not run_id or len(run_id) > 128:
            raise ValueError("run_id must be a bounded string")
        if not isinstance(scope, Mapping) or call.category not in {"local", "market", "web"}:
            raise ValueError("source call identity is invalid")
        key = self._fingerprint(scope, call)
        call_id = "source-" + hashlib.sha256(f"{run_id}:{key}".encode()).hexdigest()[:24]
        with self._lock:
            connection = self._connection
            connection.execute("BEGIN IMMEDIATE")
            try:
                if research is not None:
                    self._reject_deleting(connection, research[0])
                existing = connection.execute(
                    "SELECT status, call_id, content, error_code, as_of FROM agent_source_call_ledger "
                    "WHERE run_id = ? AND call_key = ?",
                    (run_id, key),
                ).fetchone()
                if existing:
                    connection.commit()
                    status, saved_call_id, content, error_code, as_of = existing
                    if status == "started":
                        return SourceCallClaim("unknown", key, saved_call_id)
                    return SourceCallClaim("cached", key, saved_call_id, status, content, error_code, as_of)

                if call.category != "local":
                    rows = connection.execute(
                        "SELECT category, COUNT(*) FROM agent_source_call_ledger "
                        "WHERE run_id = ? AND category IN ('market', 'web') GROUP BY category",
                        (run_id,),
                    ).fetchall()
                    usage = {"total": 0, "market": 0, "web": 0}
                    for category, count in rows:
                        usage[category] = int(count)
                        usage["total"] += int(count)
                    if (usage["total"] >= limits.get("total", 0)
                            or usage[call.category] >= limits.get(call.category, 0)):
                        connection.commit()
                        return SourceCallClaim("budget_exhausted", key, call_id)

                connection.execute(
                    "INSERT INTO agent_source_call_ledger "
                    "(run_id, call_key, provider, operation, category, status, call_id) "
                    "VALUES (?, ?, ?, ?, ?, 'started', ?)",
                    (run_id, key, call.provider, call.operation, call.category, call_id),
                )
                if research is not None:
                    connection.execute(
                        'INSERT INTO research_source_reservations '
                        '(graph_run_id, call_key, call_id, session_id, research_run_id, adapter_id, adapter_version, normalizer_version) '
                        'VALUES (?, ?, ?, ?, ?, ?, ?, ?)', (run_id, key, call_id, *research))
                    if (research[2:] == ('web.deepseek.search.v1', '1', '1')
                            and call.provider == 'deepseek' and call.operation == 'web.deepseek.search.v1'
                            and call.category == 'web'):
                        connection.execute('INSERT INTO research_deepseek_dispatch_permissions (graph_run_id, call_key) VALUES (?, ?)', (run_id, key))
                connection.commit()
                return SourceCallClaim("reserved", key, call_id)
            except BaseException:
                connection.rollback()
                raise

    def complete(self, *, run_id: str, claim: SourceCallClaim, result: Any) -> None:
        content = result.content if isinstance(result.content, str) else ""
        content = _SECRET_RE.sub("[redacted credential]", content)
        content = _DATA_URL_RE.sub("[redacted data URL]", content)[:4_000]
        error_code = result.error_code if isinstance(result.error_code, str) else "source_failed"
        as_of = result.as_of if isinstance(result.as_of, str) else ""
        with self._lock:
            cursor = self._connection.execute(
                "UPDATE agent_source_call_ledger SET status = ?, content = ?, error_code = ?, as_of = ?, "
                "updated_at = CURRENT_TIMESTAMP WHERE run_id = ? AND call_key = ? AND status = 'started' "
                "AND NOT EXISTS (SELECT 1 FROM research_source_reservations r "
                "WHERE r.graph_run_id = agent_source_call_ledger.run_id "
                "AND r.call_key = agent_source_call_ledger.call_key)",
                (result.status, content, error_code, as_of, run_id, claim.key),
            )
            self._connection.commit()
        if cursor.rowcount != 1:
            raise RuntimeError("source call ledger reservation is missing")

    @staticmethod
    def _binding_ids(session_id: str, research_run_id: str, graph_run_id: str, call_id: str) -> tuple[str, ...]:
        ids = (session_id, research_run_id, graph_run_id, call_id)
        if any(not isinstance(value, str) or not value.strip() or len(value) > 128 for value in ids):
            raise ValueError('invalid research binding identity')
        return ids

    @staticmethod
    def _reject_deleting(connection: sqlite3.Connection, session_id: str) -> None:
        if connection.execute('SELECT 1 FROM research_session_deletions WHERE session_id=?', (session_id,)).fetchone():
            raise ValueError('session_deleting')

    def store_research_binding(self, *, session_id: str, research_run_id: str,
                               graph_run_id: str, call_id: str, payload: str) -> None:
        """Legacy untrusted storage only; never upgrades to a versioned binding."""
        ids = self._binding_ids(session_id, research_run_id, graph_run_id, call_id)
        if not isinstance(payload, str) or len(payload) > 1_000_000:
            raise ValueError('invalid research binding payload')
        try:
            value = json.loads(payload)
        except (ValueError, RecursionError) as exc:
            raise ValueError('invalid research binding payload') from exc
        if not isinstance(value, dict):
            raise ValueError('research binding payload must be an object')
        with self._lock:
            c = self._connection
            c.execute('BEGIN IMMEDIATE')
            try:
                self._reject_deleting(c, session_id)
                rows = c.execute('SELECT status FROM agent_source_call_ledger WHERE run_id=? AND call_id=?', (graph_run_id, call_id)).fetchall()
                if rows != [('success',)]:
                    raise ValueError('research source call is not a unique successful call')
                existing = c.execute('SELECT session_id, research_run_id, payload FROM research_source_bindings WHERE graph_run_id=? AND call_id=?', (graph_run_id, call_id)).fetchone()
                if existing is None:
                    c.execute('INSERT INTO research_source_bindings VALUES (?, ?, ?, ?, ?)', (*ids, payload))
                elif existing != (session_id, research_run_id, payload):
                    raise ValueError('research binding conflicts with existing record')
                c.commit()
            except BaseException:
                c.rollback()
                raise

    def load_research_binding(self, *, session_id: str, research_run_id: str,
                              graph_run_id: str, call_id: str) -> str:
        """Read legacy storage only; payload is not an authorization or source proof."""
        ids = self._binding_ids(session_id, research_run_id, graph_run_id, call_id)
        with self._lock:
            self._reject_deleting(self._connection, session_id)
            rows = self._connection.execute(
                "SELECT b.payload FROM research_source_bindings b JOIN agent_source_call_ledger l "
                "ON l.run_id=b.graph_run_id AND l.call_id=b.call_id WHERE b.session_id=? "
                "AND b.research_run_id=? AND b.graph_run_id=? AND b.call_id=? AND l.status='success'", ids).fetchall()
        if len(rows) != 1:
            raise ValueError('research binding unavailable')
        return rows[0][0]

    def mark_session_deleting(self, session_id: str) -> None:
        """Caller must hold the ChatStore lifecycle lock before entering SQLite."""
        self._binding_ids(session_id, 'pending', 'pending', 'pending')
        with self._lock:
            c = self._connection
            c.execute('BEGIN IMMEDIATE')
            try:
                c.execute("INSERT OR IGNORE INTO research_session_deletions VALUES (?, 'deleting')", (session_id,))
                c.commit()
            except BaseException:
                c.rollback()
                raise

    def is_session_deleting(self, session_id: str) -> bool:
        self._binding_ids(session_id, 'pending', 'pending', 'pending')
        with self._lock:
            return self._connection.execute('SELECT 1 FROM research_session_deletions WHERE session_id=?', (session_id,)).fetchone() is not None

    def pending_session_deletions(self) -> list[str]:
        with self._lock:
            rows = self._connection.execute('SELECT session_id, phase FROM research_session_deletions').fetchall()
            for session_id, phase in rows:
                self._binding_ids(session_id, 'pending', 'pending', 'pending')
                if phase != 'deleting':
                    raise ValueError('invalid deletion marker')
            return [row[0] for row in rows]

    def delete_versioned_research_bindings(self, session_id: str) -> None:
        self._binding_ids(session_id, 'pending', 'pending', 'pending')
        with self._lock:
            c = self._connection
            c.execute('BEGIN IMMEDIATE')
            try:
                if c.execute('SELECT phase FROM research_session_deletions WHERE session_id=?', (session_id,)).fetchone() != ('deleting',):
                    raise ValueError('invalid deletion marker')
                c.execute('DELETE FROM research_versioned_bindings WHERE (graph_run_id, call_id) IN (SELECT graph_run_id, call_id FROM research_source_reservations WHERE session_id=?)', (session_id,))
                c.execute('DELETE FROM research_source_bindings WHERE session_id=?', (session_id,))
                c.execute('DELETE FROM research_model_results WHERE (graph_run_id, call_id) IN (SELECT graph_run_id, call_id FROM research_model_reservations WHERE session_id=?)', (session_id,))
                c.execute('DELETE FROM research_model_send_permissions WHERE (graph_run_id, call_key) IN (SELECT graph_run_id, call_key FROM research_model_reservations WHERE session_id=?)', (session_id,))
                c.execute('DELETE FROM research_model_reservations WHERE session_id=?', (session_id,))
                c.execute('DELETE FROM research_model_run_limits WHERE session_id=?', (session_id,))
                c.commit()
            except BaseException:
                c.rollback()
                raise

    def reserve_research_call(self, *, session_id: str, research_run_id: str, graph_run_id: str,
                              scope: Mapping[str, Any], call: Any, limits: Mapping[str, int],
                              adapter_id: str, adapter_version: str, normalizer_version: str) -> SourceCallClaim:
        self._binding_ids(session_id, research_run_id, graph_run_id, 'pending')
        labels = (adapter_id, adapter_version, normalizer_version)
        if any(not isinstance(x, str) or not x.strip() or len(x) > 128 for x in labels):
            raise ValueError('invalid adapter metadata')
        return self._claim(run_id=graph_run_id, scope=scope, call=call, limits=limits,
                           research=(session_id, research_run_id, *labels))

    def consume_research_dispatch_permission(self, *, session_id: str, research_run_id: str,
                                             graph_run_id: str, claim: SourceCallClaim) -> bool:
        """One-shot storage guard, not source authorization or proof of sending."""
        if type(claim) is not SourceCallClaim or claim.disposition != 'reserved':
            return False
        self._binding_ids(session_id, research_run_id, graph_run_id, claim.call_id)
        with self._lock:
            c = self._connection
            c.execute('BEGIN IMMEDIATE')
            try:
                cursor = c.execute('''UPDATE research_deepseek_dispatch_permissions SET consumed=1
                    WHERE graph_run_id=? AND call_key=? AND consumed=0
                    AND EXISTS (SELECT 1 FROM research_source_reservations r
                        JOIN agent_source_call_ledger l ON l.run_id=r.graph_run_id
                            AND l.call_key=r.call_key AND l.call_id=r.call_id
                        WHERE r.graph_run_id=? AND r.call_key=? AND r.call_id=?
                            AND r.session_id=? AND r.research_run_id=?
                            AND r.adapter_id='web.deepseek.search.v1' AND r.adapter_version='1'
                            AND r.normalizer_version='1' AND l.status='started'
                            AND l.provider='deepseek' AND l.operation='web.deepseek.search.v1'
                            AND l.category='web')
                    AND NOT EXISTS (SELECT 1 FROM research_session_deletions WHERE session_id=?)''',
                    (graph_run_id, claim.key, graph_run_id, claim.key, claim.call_id,
                     session_id, research_run_id, session_id))
                c.commit()
                return cursor.rowcount == 1
            except BaseException:
                c.rollback()
                raise

    @staticmethod
    def _research_json(value: Any) -> str:
        try:
            return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
        except (ValueError, TypeError, RecursionError) as exc:
            raise ValueError('invalid research payload') from exc

    @classmethod
    def research_payload_digest(cls, envelope: dict) -> str:
        payload = {key: value for key, value in envelope.items() if key != 'payload_digest'}
        return hashlib.sha256(cls._research_json(payload).encode('utf-8')).hexdigest()

    @classmethod
    def research_envelope_bytes(cls, envelope: dict) -> int:
        return len(cls._research_json(envelope).encode('utf-8'))

    @classmethod
    def _validate_research_envelope(cls, envelope: Any) -> str:
        fields = {'schema_version', 'session_id', 'research_run_id', 'graph_run_id', 'call_id', 'call_key',
                  'adapter_id', 'adapter_version', 'normalizer_version', 'scope_fingerprint', 'policy_fingerprint',
                  'history_fingerprint', 'authorization_refs', 'effective_scope_fingerprint', 'fetched_at',
                  'evidence', 'facts', 'payload_digest'}
        if not isinstance(envelope, dict) or type(envelope.get('schema_version')) is not int:
            raise ValueError('invalid research envelope')
        version = envelope['schema_version']
        if version in (2, 3):
            fields |= {'source_rows', 'locators'}
            if version == 3:
                fields.add('question_fingerprint')
            if not isinstance(envelope.get('source_rows'), list) or not isinstance(envelope.get('locators'), list):
                raise ValueError('invalid research projection')
        elif version != 1:
            raise ValueError('invalid research envelope')
        if set(envelope) != fields:
            raise ValueError('invalid research envelope')
        cls._binding_ids(*(envelope[key] for key in ('session_id', 'research_run_id', 'graph_run_id', 'call_id')))
        fingerprints = ('call_key', 'scope_fingerprint', 'policy_fingerprint', 'history_fingerprint',
                        'effective_scope_fingerprint', 'payload_digest')
        if version == 3:
            fingerprints += ('question_fingerprint',)
        for key in fingerprints:
            if not isinstance(envelope[key], str) or not re.fullmatch(r'[0-9a-f]{64}', envelope[key]):
                raise ValueError('invalid fingerprint')
        for key in ('adapter_id', 'adapter_version', 'normalizer_version', 'fetched_at'):
            if not isinstance(envelope[key], str) or not envelope[key].strip() or len(envelope[key]) > 128:
                raise ValueError('invalid metadata')
        if any(not isinstance(envelope[key], list) for key in ('authorization_refs', 'evidence', 'facts')):
            raise ValueError('invalid product')
        if envelope['authorization_refs']:
            raise ValueError('authorization references not yet supported')
        payload = cls._research_json(envelope)
        if len(payload.encode('utf-8')) > cls.RESEARCH_BINDING_MAX_BYTES or cls.research_payload_digest(envelope) != envelope['payload_digest']:
            raise ValueError('invalid research payload digest or size')
        return payload

    def complete_research_call(self, *, graph_run_id: str, claim: SourceCallClaim, payload_digest: str) -> None:
        if not isinstance(payload_digest, str) or not re.fullmatch(r'[0-9a-f]{64}', payload_digest):
            raise ValueError('invalid digest')
        with self._lock:
            c = self._connection
            c.execute('BEGIN IMMEDIATE')
            try:
                rows = c.execute('SELECT call_id, session_id FROM research_source_reservations WHERE graph_run_id=? AND call_key=?', (graph_run_id, claim.key)).fetchall()
                if len(rows) != 1 or rows[0][0] != claim.call_id:
                    raise ValueError('reservation unavailable')
                self._reject_deleting(c, rows[0][1])
                cursor = c.execute("UPDATE agent_source_call_ledger SET status='success', updated_at=CURRENT_TIMESTAMP WHERE run_id=? AND call_key=? AND call_id=? AND status='started'", (graph_run_id, claim.key, claim.call_id))
                if cursor.rowcount != 1:
                    raise ValueError('reservation unavailable')
                c.execute('UPDATE research_source_reservations SET payload_digest=? WHERE graph_run_id=? AND call_key=?', (payload_digest, graph_run_id, claim.key))
                c.commit()
            except BaseException:
                c.rollback()
                raise

    def _check_research_record(self, c: sqlite3.Connection, envelope: dict) -> None:
        rows = c.execute('SELECT l.call_key, l.call_id, l.status, r.session_id, r.research_run_id, r.adapter_id, r.adapter_version, r.normalizer_version, r.payload_digest FROM agent_source_call_ledger l JOIN research_source_reservations r ON r.graph_run_id=l.run_id AND r.call_key=l.call_key WHERE l.run_id=? AND l.call_id=?', (envelope['graph_run_id'], envelope['call_id'])).fetchall()
        expected = tuple(envelope[k] for k in ('call_key', 'call_id')) + ('success',) + tuple(envelope[k] for k in ('session_id', 'research_run_id', 'adapter_id', 'adapter_version', 'normalizer_version', 'payload_digest'))
        if rows != [expected] or c.execute('SELECT count(*) FROM agent_source_call_ledger WHERE run_id=? AND call_id=?', (envelope['graph_run_id'], envelope['call_id'])).fetchone() != (1,):
            raise ValueError('research reservation unavailable')

    def store_versioned_research_binding(self, envelope: dict) -> None:
        """Persist consistency only, not source authenticity or authorization."""
        payload = self._validate_research_envelope(envelope)
        with self._lock:
            c = self._connection
            c.execute('BEGIN IMMEDIATE')
            try:
                self._reject_deleting(c, envelope['session_id'])
                self._check_research_record(c, envelope)
                key = (envelope['graph_run_id'], envelope['call_id'])
                existing = c.execute('SELECT payload FROM research_versioned_bindings WHERE graph_run_id=? AND call_id=?', key).fetchone()
                if existing is None:
                    c.execute('INSERT INTO research_versioned_bindings VALUES (?, ?, ?)', (*key, payload))
                elif existing != (payload,):
                    raise ValueError('research binding conflict')
                c.commit()
            except BaseException:
                c.rollback()
                raise

    def load_versioned_research_binding(self, *, session_id: str, research_run_id: str, graph_run_id: str, call_id: str) -> dict:
        self._binding_ids(session_id, research_run_id, graph_run_id, call_id)
        with self._lock:
            c = self._connection
            c.execute('BEGIN IMMEDIATE')
            try:
                self._reject_deleting(c, session_id)
                row = c.execute('SELECT payload FROM research_versioned_bindings WHERE graph_run_id=? AND call_id=?', (graph_run_id, call_id)).fetchone()
                if row is None:
                    raise ValueError('research binding unavailable')
                envelope = json.loads(row[0])
                payload = self._validate_research_envelope(envelope)
                if payload != row[0] or tuple(envelope[k] for k in ('session_id', 'research_run_id', 'graph_run_id', 'call_id')) != (session_id, research_run_id, graph_run_id, call_id):
                    raise ValueError('research binding identity mismatch')
                self._check_research_record(c, envelope)
                c.commit()
                return envelope
            except BaseException:
                c.rollback()
                raise
