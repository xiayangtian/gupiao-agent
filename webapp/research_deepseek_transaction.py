"""Unwired research quota state machine; not an adapter or source authentication.

The trusted future assembly must first commit its research started claim and must
itself own the transport observation. A claim or this private class alone does
not establish that provenance. No production operation imports this module.
"""
import threading

from webapp.search_usage_store import SearchUsageStore
from webapp.source_call_ledger import SourceCallClaim


class _QuotaFailure(Exception):
    def __init__(self):
        super().__init__("quota_unavailable")


class _ResearchDeepSeekTransaction:
    def __init__(self, claim: SourceCallClaim, store: SearchUsageStore):
        if type(claim) is not SourceCallClaim or claim.disposition != "reserved" or type(store) is not SearchUsageStore:
            raise _QuotaFailure()
        self._store = store
        self._state = "started"
        self._slot = None
        self._lock = threading.Lock()

    def reserve(self):
        with self._lock:
            if self._state != "started":
                raise _QuotaFailure()
            self._state = "unknown"
        try:
            slot = self._store.reserve_deepseek_slot()
        except Exception:
            raise _QuotaFailure() from None
        if not slot:
            raise _QuotaFailure()
        with self._lock:
            self._slot = slot
            self._state = "reserved"

    def dispatched(self):
        with self._lock:
            if self._state != "reserved":
                raise _QuotaFailure()
            self._state = "dispatched"

    def known_unsent(self):
        with self._lock:
            if self._state != "reserved":
                raise _QuotaFailure()
            self._state = "unknown"
        self._finish(False)

    def observe_valid_results(self, results):
        # Only a future fixed adapter may supply this observation. Invalid or
        # empty responses remain unknown, not a caller-selected refund.
        with self._lock:
            if self._state != "dispatched" or type(results) is not list or not results:
                raise _QuotaFailure()
            self._state = "unknown"
        self._finish(True)

    def _finish(self, success):
        try:
            finished = self._store.finish_deepseek_slot(self._slot, billable_success=success)
        except Exception:
            raise _QuotaFailure() from None
        if not finished:
            raise _QuotaFailure()
        with self._lock:
            self._state = "finished"
