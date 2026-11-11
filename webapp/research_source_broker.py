"""Trusted research source boundary: fixed catalog, durable authority and bindings.

One application write process and the trusted startup assembly are required. The
broker is the only research entry point that may start a source call or write an
authoritative binding; it is not connected to the research routes yet, so this
module cannot by itself prove that production research is protected.

`restore` revalidates fresh authorization and the fixed adapter derivation;
legacy envelopes without a derivation projection remain unavailable. Arguments
stay in this call's memory; only the fixed adapter's bounded projection is persisted.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any

from financial_report_fetcher.rag.qa import RagQA
from webapp.chat_models import EvidenceArtifact, Fact
from webapp.chat_store import ChatStore
from webapp.research_source_adapters import DirectSourceProduct, _DeepSeekAdapter, _TavilyAdapter, _DispatchRejected, build_production_research_source_catalog, derive_tavily_product
from webapp.research_source_authority import (
    ResearchAuthoritySnapshot, ResearchSourceAuthority, ResearchSourceIdentity,
    SupplementAuthorizationUnavailable,
)
from webapp.research_source_deletion import ResearchSourceAssembly
from webapp.source_call_ledger import SQLiteSourceCallLedger, SourceCallClaim
from webapp.source_runtime import SourceCall
from webapp.search_usage_store import SearchUsageStore
from webapp.research_deepseek_transaction import _ResearchDeepSeekTransaction, _QuotaFailure


_RESTORE_UNAVAILABLE_CODE = "research_source_restore_unavailable"

_DISPOSITION_CODES = {
    "budget_exhausted": "budget_exhausted",
    "unknown": "interrupted_unknown_outcome",
    "cached": _RESTORE_UNAVAILABLE_CODE,
}

# The fixed catalog currently holds only approved web operations. Other
# provider/operation families need their own direct-derivation design first.
_SUPPORTED_CATEGORY = "web"

# Only this module can hand out the assembly token; callers get the fixed catalog.
_broker_token = object()


class ResearchSourceError(ValueError):
    """Fixed failure codes for the trusted research source boundary."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ResearchSourceResult:
    """Trusted product of one broker call; `call_id` is the stored binding reference."""

    call_id: str
    operation_id: str
    fetched_at: str
    evidence: tuple[EvidenceArtifact, ...]
    facts: tuple[Fact, ...]


@dataclass(frozen=True)
class _AuthorityFingerprints:
    scope: str
    policy: str
    history: str
    effective_scope: str
    question: str


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _fingerprint(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(encoded.encode("utf-8")).hexdigest()


def _require_identity(identity: Any) -> ResearchSourceIdentity:
    if not isinstance(identity, ResearchSourceIdentity) or not all(
        isinstance(value, str) and value.strip() and len(value) <= 128
        for value in (identity.session_id, identity.research_run_id, identity.graph_run_id)
    ):
        raise ResearchSourceError("authority_invalid")
    return identity


def _fingerprints(snapshot: ResearchAuthoritySnapshot) -> _AuthorityFingerprints:
    try:
        return _AuthorityFingerprints(
            scope=_fingerprint(snapshot.run.plan.scope.to_dict()),
            policy=_fingerprint(snapshot.policy.to_dict()),
            history=snapshot.history_digest,
            effective_scope=_fingerprint(snapshot.scope.to_dict()),
            question=_fingerprint(snapshot.question),
        )
    except (TypeError, ValueError):
        raise ResearchSourceError("authority_invalid") from None


def _call_limits(snapshot: ResearchAuthoritySnapshot) -> dict[str, int]:
    """The frozen policy total bounds every research dispatch of this run."""
    bound = snapshot.policy.max_calls
    return {"total": bound, "web": bound, "market": bound}


class ResearchSourceBroker:
    """One fixed catalog behind the durable authority and the source ledger."""

    def __init__(self, *, store, ledger, catalog, resolver=None, _token=None, _quota_stores=None):
        if _token is not _broker_token:
            raise TypeError("broker requires trusted assembly")
        if type(store) is not ChatStore or type(ledger) is not SQLiteSourceCallLedger:
            raise TypeError("concrete durable stores required")
        if not isinstance(catalog, Mapping) or not catalog:
            raise ValueError("fixed research source catalog required")
        if resolver is not None and not callable(resolver):
            raise ValueError("resolver must be callable")
        for operation_id, descriptor in catalog.items():
            if (not isinstance(operation_id, str)
                    or descriptor.adapter_id != operation_id
                    or descriptor.category != _SUPPORTED_CATEGORY
                    or not isinstance(descriptor.provider, str) or not descriptor.provider.strip()
                    or not isinstance(descriptor.policy_tool, str) or not descriptor.policy_tool.strip()
                    or not all(isinstance(value, str) and value.strip() and len(value) <= 128
                               for value in (descriptor.adapter_version, descriptor.normalizer_version))
                    or not callable(getattr(descriptor, "validate", None))
                    or not callable(getattr(descriptor, "execute", None))):
                raise ValueError("unsupported research operation descriptor")
        self._research_quota = None
        if _quota_stores is not None:
            if (type(_quota_stores) is not tuple or len(_quota_stores) != 2
                    or any(type(item) is not SearchUsageStore for item in _quota_stores)):
                raise ValueError("concrete quota stores required")
            ordinary, research = _quota_stores
            if os.path.realpath(ordinary.path) != os.path.realpath(research.path):
                raise ValueError("quota stores must share the same canonical path")
            self._research_quota = research
        self._ledger = ledger
        self._catalog = dict(catalog)
        self._resolver = resolver
        # The deletion coordinator exposes the one lifecycle lock and the durable
        # deletion marker; a second assembly over the same stores is refused.
        self._assembly = ResearchSourceAssembly.shared(store, ledger)
        self._authority = ResearchSourceAuthority(store)

    def call(self, identity: Any, operation_id: str, arguments: Any) -> ResearchSourceResult:
        """Authorize, reserve, dispatch once, then re-verify before binding.

        The lifecycle lock covers reservation, DeepSeek dispatch authorization,
        and final re-verification plus binding. Send holds only the per-run gate.
        """
        identity = _require_identity(identity)
        descriptor = self._operation(operation_id)
        if not isinstance(arguments, Mapping):
            raise ResearchSourceError("invalid_arguments")
        raw = dict(arguments)
        _check_schema(descriptor, raw)
        fetched_at = _utc_now()
        with self._active(identity.session_id):
            snapshot = self._read_authority(identity)
            fingerprints = self._authorized_fingerprints(snapshot, descriptor)
            bound = self._bind_arguments(snapshot, descriptor, raw)
            claim = self._reserve(identity, snapshot, descriptor, bound)
        transaction = None
        if descriptor.adapter_id == "web.deepseek.search.v1":
            transaction = self._prepare_deepseek_dispatch(identity, claim, descriptor, fingerprints)
        product = self._dispatch(descriptor, bound, fetched_at, transaction,
                                 lambda: self._send_boundary(identity, claim, descriptor, fingerprints, transaction))
        envelope = self._envelope(identity, descriptor, claim, fingerprints, product, fetched_at)
        self._complete(identity, claim, envelope)
        with self._active(identity.session_id):
            if _fingerprints(self._read_authority(identity)) != fingerprints:
                raise ResearchSourceError("authority_invalid")
            self._store_binding(envelope)
        return ResearchSourceResult(claim.call_id, descriptor.adapter_id, fetched_at,
                                    product.evidence, product.facts)

    def lookup_existing(self, identity: Any, operation_id: str, arguments: Any) -> ResearchSourceResult | None:
        """Recover a prior validated call without reserving or dispatching a new one."""
        identity = _require_identity(identity)
        descriptor = self._operation(operation_id)
        if not isinstance(arguments, Mapping):
            raise ResearchSourceError('invalid_arguments')
        raw = dict(arguments)
        _check_schema(descriptor, raw)
        with self._active(identity.session_id):
            snapshot = self._read_authority(identity)
            self._authorized_fingerprints(snapshot, descriptor)
            bound = self._bind_arguments(snapshot, descriptor, raw)
            call = SourceCall(descriptor.provider, descriptor.adapter_id, descriptor.category, bound)
            key = self._ledger._fingerprint(snapshot.scope.to_dict(), call)
            with self._ledger._lock:
                row = self._ledger._connection.execute('''SELECT l.status,l.call_id,r.session_id,r.research_run_id,
                    r.adapter_id,r.adapter_version,r.normalizer_version,r.call_id,l.provider,l.operation,l.category FROM agent_source_call_ledger l
                    LEFT JOIN research_source_reservations r ON r.graph_run_id=l.run_id AND r.call_key=l.call_key
                    WHERE l.run_id=? AND l.call_key=?''', (identity.graph_run_id, key)).fetchone()
            if row is None:
                return None
            if row[2:] != (identity.session_id, identity.research_run_id, descriptor.adapter_id,
                          descriptor.adapter_version, descriptor.normalizer_version, row[1],
                          descriptor.provider, descriptor.adapter_id, descriptor.category):
                raise ResearchSourceError('binding_invalid')
            if row[0] == 'started':
                raise ResearchSourceError('interrupted_unknown_outcome')
            if row[0] != 'success':
                raise ResearchSourceError('binding_invalid')
            return self.restore(identity, row[1])

    def restore(self, identity: Any, call_id: str) -> ResearchSourceResult:
        """Revalidate durable authority and the fixed derivation without dispatch."""
        identity = _require_identity(identity)
        with self._active(identity.session_id):
            snapshot = self._read_authority(identity)
            try:
                envelope = self._ledger.load_versioned_research_binding(
                    session_id=identity.session_id, research_run_id=identity.research_run_id,
                    graph_run_id=identity.graph_run_id, call_id=call_id)
                if envelope['schema_version'] != 3:
                    raise ValueError('legacy binding')
                descriptor = self._operation(envelope['adapter_id'])
                if (descriptor.adapter_version != envelope['adapter_version'] or
                        descriptor.normalizer_version != envelope['normalizer_version']):
                    raise ValueError('unknown version')
                fingerprints = self._authorized_fingerprints(snapshot, descriptor)
                if (envelope['scope_fingerprint'], envelope['policy_fingerprint'],
                    envelope['history_fingerprint'], envelope['effective_scope_fingerprint'], envelope['question_fingerprint']) != (
                    fingerprints.scope, fingerprints.policy, fingerprints.history, fingerprints.effective_scope, fingerprints.question):
                    raise ValueError('authority changed')
                if envelope['facts'] or envelope['authorization_refs']:
                    raise ValueError('unsupported product')
                product = self._verify_projection(descriptor, envelope['source_rows'], envelope['locators'],
                                                  envelope['evidence'], envelope['fetched_at'])
                return ResearchSourceResult(call_id, descriptor.adapter_id, envelope['fetched_at'],
                                            product.evidence, product.facts)
            except ResearchSourceError:
                raise
            except (ValueError, TypeError, KeyError, OverflowError):
                raise ResearchSourceError('binding_invalid') from None

    @staticmethod
    def _verify_projection(descriptor, rows, locators, evidence, fetched_at):
        if (descriptor.adapter_id not in ('web.tavily.search.v1', 'web.deepseek.search.v1') or descriptor.adapter_version != '1'
                or descriptor.normalizer_version != '1' or not isinstance(rows, list)
                or len(rows) > 5 or any(not isinstance(row, dict) or set(row) !=
                    {'url', 'title', 'content', 'published_date'} for row in rows)
                or not isinstance(locators, list) or any(
                    not isinstance(item, (list, tuple)) or len(item) != 2
                    or type(item[0]) is not int or not isinstance(item[1], str)
                    for item in locators) or not isinstance(evidence, list)):
            raise ResearchSourceError('binding_invalid')
        try:
            product = derive_tavily_product(rows, fetched_at=fetched_at)
            if ([list(x) for x in product.locators] != [list(x) for x in locators]
                    or [item.to_dict() for item in product.evidence] != evidence
                    or list(product.source_rows) != rows):
                raise ValueError('projection mismatch')
            return product
        except (ValueError, TypeError):
            raise ResearchSourceError('binding_invalid') from None

    def _operation(self, operation_id: Any):
        descriptor = self._catalog.get(operation_id) if isinstance(operation_id, str) else None
        if descriptor is None:
            raise ResearchSourceError("unsupported_operation")
        return descriptor

    @contextmanager
    def _active(self, session_id: str):
        try:
            with self._assembly.active_session(session_id):
                yield
        except ValueError as exc:
            if str(exc) == "session_deleting":
                raise ResearchSourceError("session_deleting") from None
            raise

    def _read_authority(self, identity: ResearchSourceIdentity) -> ResearchAuthoritySnapshot:
        try:
            return self._authority.read(identity)
        except SupplementAuthorizationUnavailable:
            raise ResearchSourceError('authorization_refs_unavailable') from None
        except ValueError:
            raise ResearchSourceError("authority_invalid") from None

    def _authorized_fingerprints(self, snapshot: ResearchAuthoritySnapshot, descriptor) -> _AuthorityFingerprints:
        if (descriptor.policy_tool not in snapshot.policy.allowed_tools
                or not snapshot.policy.source_policy.web
                or not snapshot.scope.source_policy.web):
            raise ResearchSourceError("authority_invalid")
        fingerprints = _fingerprints(snapshot)
        if fingerprints.scope != fingerprints.effective_scope:
            # The binding schema has no approved authorization-reference structure,
            # so an extended effective scope cannot be recorded honestly.
            raise ResearchSourceError("authorization_refs_unavailable")
        return fingerprints

    def _bind_arguments(self, snapshot: ResearchAuthoritySnapshot, descriptor, arguments: dict) -> dict:
        if snapshot.scope.mode != "whole_corpus" and self._resolver is None:
            # Without the server-owned company resolver a scoped query cannot be
            # proven to stay inside the frozen scope.
            raise ResearchSourceError("authority_invalid")
        # Reuse the one server-owned scope binding rule instead of a second copy.
        bound = RagQA._bind_web_query_to_scope(dict(arguments), snapshot.scope, self._resolver)
        if bound is None:
            raise ResearchSourceError("authority_invalid")
        # The shared guard bounds provider queries by truncating them; a shortened
        # query would silently change its meaning, so refuse it before dispatch.
        if not bound["query"].endswith(arguments["query"]):
            raise ResearchSourceError("invalid_arguments")
        _check_schema(descriptor, bound)
        return bound

    def _reserve(self, identity: ResearchSourceIdentity, snapshot: ResearchAuthoritySnapshot,
                 descriptor, arguments: dict) -> SourceCallClaim:
        call = SourceCall(descriptor.provider, descriptor.adapter_id, descriptor.category, arguments)
        try:
            claim = self._ledger.reserve_research_call(
                session_id=identity.session_id, research_run_id=identity.research_run_id,
                graph_run_id=identity.graph_run_id, scope=snapshot.scope.to_dict(), call=call,
                limits=_call_limits(snapshot), adapter_id=descriptor.adapter_id,
                adapter_version=descriptor.adapter_version,
                normalizer_version=descriptor.normalizer_version,
            )
        except ValueError as exc:
            raise ResearchSourceError(_failure_code(exc, "binding_invalid")) from None
        if claim.disposition != "reserved":
            raise ResearchSourceError(_DISPOSITION_CODES[claim.disposition])
        return claim

    def _prepare_deepseek_dispatch(self, identity, claim, descriptor, fingerprints) -> _ResearchDeepSeekTransaction:
        if self._research_quota is None:
            raise ResearchSourceError("quota_unavailable")
        transaction = _ResearchDeepSeekTransaction(claim, self._research_quota)
        try:
            transaction.reserve()
        except Exception:
            raise ResearchSourceError("quota_unavailable") from None
        return transaction

    @contextmanager
    def _send_boundary(self, identity, claim, descriptor, fingerprints, transaction):
        gate = self._assembly.send_gate(identity)
        with gate:
            try:
                with self._active(identity.session_id):
                    fresh = self._read_authority(identity)
                    if self._authorized_fingerprints(fresh, descriptor) != fingerprints:
                        raise ResearchSourceError("authority_invalid")
                    if transaction is not None and not self._ledger.consume_research_dispatch_permission(
                            session_id=identity.session_id, research_run_id=identity.research_run_id,
                            graph_run_id=identity.graph_run_id, claim=claim):
                        raise ResearchSourceError("quota_unavailable")
            except BaseException as exc:
                if transaction is not None:
                    try:
                        transaction.known_unsent()
                    except _QuotaFailure:
                        pass
                if isinstance(exc, ResearchSourceError):
                    raise _DispatchRejected(exc.code) from None
                raise
            yield

    def request_cancellation(self, identity, stop_event):
        identity = _require_identity(identity)
        self._store_cancel(identity, stop_event)
        return "pending"

    def _store_cancel(self, identity, stop_event):
        self._assembly._store.cancel_research_graph(
            identity.session_id, identity.research_run_id, identity.graph_run_id, stop_event)

    def confirm_cancellation(self, identity, *, timeout=None):
        identity = _require_identity(identity)
        gate = self._assembly.send_gate(identity)
        acquired = gate.acquire() if timeout is None else gate.acquire(timeout=timeout)
        if not acquired:
            return "pending"
        try:
            with self._active(identity.session_id):
                data = self._assembly._store.fresh_authority_data()
                markers, contexts = data.get("research_cancellations"), data.get("graph_run_contexts")
                sessions, runs = data.get("sessions"), data.get("research_runs")
                if not isinstance(markers, dict) or not isinstance(contexts, dict) or not isinstance(sessions, list) or not isinstance(runs, dict):
                    raise ResearchSourceError("authority_invalid")
                marker = markers.get(identity.graph_run_id)
                context = contexts.get(identity.graph_run_id)
                run = runs.get(identity.research_run_id)
                mappings = [key for key, value in contexts.items() if isinstance(value, dict)
                            and value.get("research_run_id") == identity.research_run_id]
                if (marker != {"session_id": identity.session_id, "research_run_id": identity.research_run_id}
                        or len([item for item in sessions if isinstance(item, dict) and item.get("id") == identity.session_id]) != 1
                        or not isinstance(run, dict) or run.get("session_id") != identity.session_id
                        or not isinstance(run.get("run"), dict) or run["run"].get("id") != identity.research_run_id
                        or mappings != [identity.graph_run_id]
                        or not isinstance(context, dict) or context.get("session_id") != identity.session_id):
                    raise ResearchSourceError("authority_invalid")
            return "confirmed"
        finally:
            gate.release()

    def _dispatch(self, descriptor, arguments: dict, fetched_at: str, transaction=None, send_boundary=None) -> DirectSourceProduct:
        # One physical dispatch per reservation; a failure stays an unknown durable
        # attempt, so the same call key is never retried automatically.
        try:
            if type(descriptor) is _DeepSeekAdapter:
                product = descriptor.execute(arguments, fetched_at=fetched_at, transaction=transaction, send_boundary=send_boundary)
            elif type(descriptor) is _TavilyAdapter:
                product = descriptor.execute(arguments, fetched_at=fetched_at, send_boundary=send_boundary)
            else:
                # Trusted synthetic descriptors have no transport seam of their own.
                with send_boundary():
                    if transaction is not None:
                        transaction.dispatched()
                    product = descriptor.execute(arguments, fetched_at=fetched_at)
        except ValueError as exc:
            if transaction is not None and type(descriptor) is _DeepSeekAdapter:
                try:
                    transaction.known_unsent()
                except _QuotaFailure:
                    pass
            raise ResearchSourceError(_failure_code(exc, "source_unknown")) from None
        except Exception:
            if transaction is not None and type(descriptor) is _DeepSeekAdapter:
                try:
                    transaction.known_unsent()
                except _QuotaFailure:
                    pass
            raise ResearchSourceError("source_unknown") from None
        product = _require_direct_product(product)
        self._verify_projection(descriptor, list(product.source_rows), list(product.locators),
                                [item.to_dict() for item in product.evidence], fetched_at)
        return product

    def _envelope(self, identity: ResearchSourceIdentity, descriptor, claim: SourceCallClaim,
                  fingerprints: _AuthorityFingerprints, product: DirectSourceProduct,
                  fetched_at: str) -> dict:
        envelope = {
            "schema_version": 3,
            "session_id": identity.session_id,
            "research_run_id": identity.research_run_id,
            "graph_run_id": identity.graph_run_id,
            "call_id": claim.call_id,
            "call_key": claim.key,
            "adapter_id": descriptor.adapter_id,
            "adapter_version": descriptor.adapter_version,
            "normalizer_version": descriptor.normalizer_version,
            "scope_fingerprint": fingerprints.scope,
            "policy_fingerprint": fingerprints.policy,
            "history_fingerprint": fingerprints.history,
            "authorization_refs": [],
            "effective_scope_fingerprint": fingerprints.effective_scope,
            "question_fingerprint": fingerprints.question,
            "fetched_at": fetched_at,
            "evidence": [artifact.to_dict() for artifact in product.evidence],
            "facts": [],
            "source_rows": list(product.source_rows),
            "locators": [list(locator) for locator in product.locators],
        }
        envelope["payload_digest"] = SQLiteSourceCallLedger.research_payload_digest(envelope)
        try:
            size = SQLiteSourceCallLedger.research_envelope_bytes(envelope)
        except ValueError:
            raise ResearchSourceError("binding_invalid") from None
        if size > SQLiteSourceCallLedger.RESEARCH_BINDING_MAX_BYTES:
            raise ResearchSourceError("evidence_too_large")
        return envelope

    def _complete(self, identity: ResearchSourceIdentity, claim: SourceCallClaim, envelope: dict) -> None:
        # The safe completion stores only the fixed status and the payload digest.
        try:
            self._ledger.complete_research_call(graph_run_id=identity.graph_run_id, claim=claim,
                                                payload_digest=envelope["payload_digest"])
        except ValueError as exc:
            raise ResearchSourceError(_failure_code(exc, "binding_invalid")) from None

    def _store_binding(self, envelope: dict) -> None:
        try:
            self._ledger.store_versioned_research_binding(envelope)
        except ValueError as exc:
            raise ResearchSourceError(_failure_code(exc, "binding_invalid")) from None


def _check_schema(descriptor, arguments: dict) -> None:
    try:
        descriptor.validate(arguments)
    except ValueError:
        raise ResearchSourceError("invalid_arguments") from None


def _require_direct_product(product: Any) -> DirectSourceProduct:
    if not isinstance(product, DirectSourceProduct):
        raise ResearchSourceError("source_unknown")
    if product.facts:
        # No per-operation Fact lineage is approved yet; persisting facts here
        # would claim a derivation that restore cannot replay.
        raise ResearchSourceError("binding_invalid")
    if not isinstance(product.evidence, tuple) or not all(
        isinstance(item, EvidenceArtifact) for item in product.evidence
    ):
        raise ResearchSourceError("source_unknown")
    return product


def _failure_code(exc: ValueError, fallback: str) -> str:
    """Map a delegated failure onto the fixed broker codes without provider text."""
    code = str(exc)
    if code in {"invalid_arguments", "source_unknown", "session_deleting", "authority_invalid"}:
        return code
    return fallback


def build_production_research_source_broker(*, store, ledger, resolver=None) -> ResearchSourceBroker:
    """Assemble the one trusted broker from the application's durable stores.

    The stores come from the trusted startup wiring, the catalog is built here so
    request state cannot register, replace or bypass an adapter, and `resolver`
    is the server-owned company identity resolver of that same wiring.
    """
    if type(store) is not ChatStore or type(ledger) is not SQLiteSourceCallLedger:
        raise TypeError("durable chat store and ledger required")
    return ResearchSourceBroker(store=store, ledger=ledger,
                                catalog=build_production_research_source_catalog(),
                                resolver=resolver, _token=_broker_token)
