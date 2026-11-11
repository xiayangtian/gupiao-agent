"""Isolated deletion coordinator; not wired to production routes or broker.

One active writer process and a trusted storage directory are required. A hard
link or path replacement that already exists is refused at assembly time and is
not re-checked afterwards; this is not a defense against arbitrary filesystem
mutation by code in the process.
"""
import os
import threading
from contextlib import contextmanager

from webapp.chat_store import ChatStore
from webapp.source_call_ledger import SQLiteSourceCallLedger


class ResearchSourceDeletionCoordinator:
    def __init__(self, store: ChatStore, ledger: SQLiteSourceCallLedger, *, paths, _token=None):
        if _token is not _coordinator_token:
            raise TypeError("coordinator requires assembly")
        if type(store) is not ChatStore or type(ledger) is not SQLiteSourceCallLedger:
            raise TypeError('concrete stores required')
        self._store = store
        self._ledger = ledger
        self._closed = False
        self._paths = tuple(paths)

    def close(self):
        with self._store.lifecycle_lock():
            self._closed = True

    def _require_open(self):
        if self._closed:
            raise RuntimeError("assembly closed")
        for path in self._paths:
            # Rejected only while assembling: a backup tool may hard-link the durable
            # files afterwards and that must not fail an already trusted deletion.
            _identity(path, reject_links=False)

    def delete(self, session_id: str) -> None:
        with self._store.lifecycle_lock():
            self._require_open()
            self._ledger.mark_session_deleting(session_id)
            self._ledger.delete_versioned_research_bindings(session_id)
            self._store.delete_research_session_projection(session_id)

    def recover(self) -> None:
        with self._store.lifecycle_lock():
            self._require_open()
            for session_id in self._ledger.pending_session_deletions():
                self._ledger.delete_versioned_research_bindings(session_id)
                self._store.delete_research_session_projection(session_id)


# This registry enforces one live assembly per durable store within the one
# supported active writer process; it is not an interprocess lock.
_assembly_lock = threading.RLock()
_assemblies = []
_coordinator_token = object()


def _identity(path, *, reject_links=True):
    path = os.path.realpath(path)
    try:
        info = os.stat(path)
        if reject_links and info.st_nlink != 1:
            raise ValueError("store already assembled or hard-linked")
        return path, (info.st_dev, info.st_ino)
    except FileNotFoundError:
        return path, None


def _overlaps(left, right):
    return left[0] == right[0] or (left[1] is not None and left[1] == right[1])


class ResearchSourceAssembly:
    """Shared, isolated wiring for deletion and guarded future operations."""

    def __init__(self, store: ChatStore, ledger: SQLiteSourceCallLedger):
        if type(store) is not ChatStore or type(ledger) is not SQLiteSourceCallLedger:
            raise TypeError('concrete stores required')
        with ledger._lock:
            rows = ledger._connection.execute('PRAGMA database_list').fetchall()
        database = next((row[2] for row in rows if row[1] == 'main'), '')
        if not database:
            raise ValueError('durable ledger required')
        paths = (store.path, database)
        with _assembly_lock:
            identities = tuple(_identity(path) for path in paths)
            for existing in _assemblies:
                current = tuple(_identity(path, reject_links=False) for path in existing._paths)
                if any(_overlaps(identities[i], old[i])
                       for old in (existing._identities, current) for i in range(2)):
                    raise ValueError('store already assembled')
            self._paths = paths
            self._identities = identities
            self._store = store
            self._ledger = ledger
            self._send_gates = {}
            self._execution_gates = {}
            self._send_gates_lock = threading.Lock()
            self._deletion = ResearchSourceDeletionCoordinator(store, ledger, paths=paths, _token=_coordinator_token)
            _assemblies.append(self)
            try:
                self._deletion.recover()
            except BaseException:
                # A failed startup recovery must stay retryable in this process
                # instead of leaking a lease that hides the real error.
                _assemblies.remove(self)
                raise

    def close(self):
        self._deletion.close()

    @classmethod
    def shared(cls, store: ChatStore, ledger: SQLiteSourceCallLedger) -> "ResearchSourceAssembly":
        """Return the assembly already holding these durable stores, or own a new one.

        Broker and deletion paths must coordinate through one lease and one
        lifecycle lock; a second assembly over the same files is refused.
        """
        with _assembly_lock:
            for existing in _assemblies:
                if existing._store is store and existing._ledger is ledger:
                    return existing
            return cls(store, ledger)

    @property
    def deletion(self):
        return self._deletion

    def require_store(self, store: ChatStore) -> None:
        self._deletion._require_open()
        if store is not self._store:
            raise ValueError('incorrect lifecycle store')

    @contextmanager
    def active_session(self, session_id: str):
        with self._store.lifecycle_lock():
            self._deletion._require_open()
            if self._ledger.is_session_deleting(session_id):
                raise ValueError('session_deleting')
            yield

    def execution_gate(self, identity):
        """Serialize a run without holding the separate physical-send gate."""
        key = (identity.session_id, identity.research_run_id, identity.graph_run_id)
        with self._send_gates_lock:
            return self._execution_gates.setdefault(key, threading.Lock())

    def send_gate(self, identity):
        """Stable per-run gate shared by all brokers using this assembly."""
        key = (identity.session_id, identity.research_run_id, identity.graph_run_id)
        with self._send_gates_lock:
            return self._send_gates.setdefault(key, threading.Lock())
