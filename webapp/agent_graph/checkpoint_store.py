"""Lifecycle-managed SQLite checkpointer for this single-process local app."""

from __future__ import annotations

import os
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver

from webapp.source_call_ledger import SQLiteSourceCallLedger

_DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "chat_agent_checkpoints.sqlite3"
_ENV_DB_PATH = "CHAT_AGENT_CHECKPOINT_DB_PATH"


class GraphCheckpointStore:
    """Own one thread-safe SqliteSaver connection for the application lifespan.

    The current FastAPI chat worker executes graph runs in worker threads. The
    synchronous saver shares a ``check_same_thread=False`` connection protected
    by SqliteSaver's lock. SQLite is only for this single-machine service; hosted
    or multi-process deployments need a production checkpointer.
    """

    def __init__(self, db_path: Path, manager: AbstractContextManager[SqliteSaver], saver: SqliteSaver):
        self.db_path = db_path
        self._manager = manager
        self.checkpointer = saver
        self.source_call_ledger = SQLiteSourceCallLedger(saver.conn, saver.lock)
        self._closed = False

    @classmethod
    def open(cls, db_path: str | os.PathLike[str] | None = None) -> "GraphCheckpointStore":
        configured = db_path
        if configured is None:
            configured = os.environ.get(_ENV_DB_PATH) or _DEFAULT_DB_PATH
        if not isinstance(configured, (str, os.PathLike)) or not str(configured).strip():
            raise ValueError("checkpoint database path must be a non-empty path")
        raw_path = Path(configured).expanduser()
        if str(raw_path) == ":memory:":
            raise ValueError("checkpoint database path must be persistent, not :memory:")
        path = raw_path.resolve()
        if path.exists() and path.is_dir():
            raise ValueError("checkpoint database path must name a file")
        path.parent.mkdir(parents=True, exist_ok=True)

        manager = SqliteSaver.from_conn_string(str(path))
        saver = manager.__enter__()
        store = cls(path, manager, saver)
        try:
            saver.setup()
            saver.conn.execute("PRAGMA busy_timeout=5000")
            saver.conn.commit()
            store.source_call_ledger.setup()
        except BaseException as exc:
            manager.__exit__(type(exc), exc, exc.__traceback__)
            raise
        return store

    def setup(self) -> None:
        """Ensure the checkpoint schema exists; safe to call more than once."""
        if self._closed:
            raise RuntimeError("checkpoint store is closed")
        self.checkpointer.setup()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._manager.__exit__(None, None, None)

    def __enter__(self) -> "GraphCheckpointStore":
        if self._closed:
            raise RuntimeError("checkpoint store is closed")
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()
