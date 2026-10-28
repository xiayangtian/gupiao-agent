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

    def claim(
        self, *, run_id: str, scope: Mapping[str, Any], call: Any,
        limits: Mapping[str, int],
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
                "updated_at = CURRENT_TIMESTAMP WHERE run_id = ? AND call_key = ? AND status = 'started'",
                (result.status, content, error_code, as_of, run_id, claim.key),
            )
            self._connection.commit()
        if cursor.rowcount != 1:
            raise RuntimeError("source call ledger reservation is missing")
