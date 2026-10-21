"""Dependency-safe, cancellable execution for bounded ResearchRun records."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
import hashlib
import json
import math
from threading import Event
import time
from typing import Any, Callable, Mapping

from webapp.chat_models import EvidenceArtifact, Fact, FactConflict, VerificationReport
from webapp.research_gaps import build_gap_request, identify_research_gaps
from webapp.research_models import (
    ResearchAnalysis, ResearchGap, ResearchIteration, ResearchLoopBudgetState,
    ResearchRun, ResearchSourceUsage, ResearchStep, ResearchStepRun,
)
from webapp.research_synthesis import research_artifact_id

StepHandler = Callable[[ResearchStep, ResearchRun], Mapping[str, Any] | None]
GapResolver = Callable[[ResearchGap, ResearchRun], Mapping[str, Any] | None]


@dataclass(frozen=True)
class ResearchLoopBudget:
    max_iterations: int
    max_source_calls: int
    max_elapsed_seconds: float

    def __post_init__(self) -> None:
        for name in ("max_iterations", "max_source_calls"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if (isinstance(self.max_elapsed_seconds, bool)
                or not isinstance(self.max_elapsed_seconds, (int, float))
                or not math.isfinite(float(self.max_elapsed_seconds))
                or self.max_elapsed_seconds < 0):
            raise ValueError("max_elapsed_seconds must be a finite non-negative number")
        object.__setattr__(self, "max_elapsed_seconds", float(self.max_elapsed_seconds))


class ResearchExecutor:
    def __init__(self, handlers: Mapping[str, StepHandler] | None = None, *,
                 persist: Callable[[ResearchRun], None] | None = None,
                 gap_resolver: GapResolver | None = None,
                 loop_budget: ResearchLoopBudget | None = None,
                 source_budget: Any = None) -> None:
        self.handlers = dict(handlers or {})
        self.persist = persist
        self.gap_resolver = gap_resolver
        self.loop_budget = loop_budget
        self.source_budget = source_budget

    def execute(self, run: ResearchRun, *, stop_event: Event, emit: Callable[[dict[str, Any]], None]) -> ResearchRun:
        if run.status == "planned":
            run = run.transition("running")
        elif run.status in {"stopped", "partial", "failed"}:
            # A resumable terminal run can only take the legal resume() path; a
            # plain execute() would hit an illegal terminal transition.
            run = run.resume()
        elif run.status != "running":
            raise ValueError("research run is not executable")
        return self._run(run, stop_event, emit)

    def resume(self, run: ResearchRun, *, stop_event: Event, emit: Callable[[dict[str, Any]], None]) -> ResearchRun:
        return self._run(run.resume(), stop_event, emit)

    def _save(self, run: ResearchRun) -> ResearchRun:
        if self.persist is not None:
            self.persist(run)
        return run

    def _sync_source_usage(self, run: ResearchRun) -> ResearchRun:
        if run.source_usage is None:
            return run
        snapshot = getattr(self.source_budget, "snapshot", None)
        if not callable(snapshot):
            return run
        raw = snapshot()
        if not isinstance(raw, Mapping):
            raise ValueError("source budget snapshot must be an object")
        usage = ResearchSourceUsage(raw.get("total", 0), raw.get("market", 0), raw.get("web", 0))
        prior = run.source_usage
        if (usage.total < prior.total or usage.market < prior.market or usage.web < prior.web):
            raise ValueError("source budget counters regressed")
        if usage != prior:
            run = self._save(replace(run, source_usage=usage))
        return run

    def _effective_loop_budget(self, run: ResearchRun) -> tuple[ResearchRun, ResearchLoopBudgetState] | None:
        if self.gap_resolver is None or self.loop_budget is None:
            return None
        run = self._sync_source_usage(run)
        spent_calls = sum(item.calls_used for item in run.iterations)
        limits_getter = getattr(self.source_budget, "limits", None)
        runtime_total = None
        if callable(limits_getter):
            limits = limits_getter()
            if isinstance(limits, Mapping) and isinstance(limits.get("total"), int):
                runtime_total = limits["total"]
        available_at_start = self.loop_budget.max_source_calls
        if run.source_usage is None:
            # Historical runs have no reliable attempt counter. Keep usage unknown
            # and fail closed for external gap calls instead of reopening capacity.
            available_at_start = 0
        elif runtime_total is not None:
            runtime_remaining = max(0, runtime_total - run.source_usage.total)
            available_at_start = min(available_at_start, runtime_remaining + spent_calls)
        if run.loop_budget_state is None:
            state = ResearchLoopBudgetState(
                self.loop_budget.max_iterations, available_at_start,
                self.loop_budget.max_elapsed_seconds,
            )
        else:
            state = ResearchLoopBudgetState(
                min(run.loop_budget_state.max_iterations, self.loop_budget.max_iterations),
                min(run.loop_budget_state.max_source_calls, self.loop_budget.max_source_calls,
                    available_at_start),
                min(run.loop_budget_state.max_elapsed_seconds, self.loop_budget.max_elapsed_seconds),
            )
        if state != run.loop_budget_state:
            run = self._save(replace(run, loop_budget_state=state))
        return run, state

    @staticmethod
    def _put_gap(run: ResearchRun, gap: ResearchGap, status: str | None = None) -> ResearchRun:
        existing = {item.id: item for item in run.gaps}
        prior = existing.get(gap.id)
        chosen = replace(gap, status=status or (prior.status if prior else gap.status))
        existing[gap.id] = chosen
        return replace(run, gaps=tuple(existing[key] for key in sorted(existing)))

    @staticmethod
    def _update_iteration(run: ResearchRun, iteration: ResearchIteration) -> ResearchRun:
        items = list(run.iterations)
        for index, prior in enumerate(items):
            if prior.number == iteration.number:
                items[index] = iteration
                break
        else:
            items.append(iteration)
        return replace(run, iterations=tuple(sorted(items, key=lambda item: item.number)))

    def _add_iteration_elapsed(self, run: ResearchRun, number: int, elapsed: float) -> ResearchRun:
        prior = next((item for item in run.iterations if item.number == number), None)
        if prior is None or elapsed <= 0:
            return run
        return self._save(self._update_iteration(
            run, replace(prior, elapsed_seconds=prior.elapsed_seconds + float(elapsed)),
        ))

    @staticmethod
    def _request_hash(run: ResearchRun, gap: ResearchGap, source_kind: str) -> str:
        # The resolver contract is deterministic from these bounded server-owned
        # fields; raw provider arguments are never persisted.
        payload = {
            "gap_id": gap.id, "source_kind": source_kind,
            "normalized_request": build_gap_request(run, gap, source_kind),
            "scope": run.plan.scope.to_dict(),
        }
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _verification(result: Mapping[str, Any]) -> VerificationReport | None:
        raw = result.get("verification")
        if not isinstance(raw, Mapping):
            return None
        try:
            return VerificationReport.from_dict(raw)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _ready(run: ResearchRun) -> list[ResearchStep]:
        states = {item.step_id: item.status for item in run.step_runs}
        ready: list[ResearchStep] = []
        for step in run.plan.steps:
            state = states.get(step.id, "pending")
            if state == "completed":
                continue
            if all(states.get(dependency) == "completed" for dependency in step.depends_on):
                ready.append(step)
        return ready

    @staticmethod
    def _event(emit: Callable[[dict[str, Any]], None], step: ResearchStep, status: str, **extra: Any) -> None:
        # The public event name stays stable (``research_step_started``) while the
        # payload status uses the persisted step vocabulary (``running``).
        suffix = "started" if status == "running" else status
        emit({"type": "research_step_" + suffix, "step_id": step.id, "label": step.label, "status": status, **extra})

    def _stop(self, run: ResearchRun, emit: Callable[[dict[str, Any]], None], step: ResearchStep) -> ResearchRun:
        """Cooperatively stop: in-flight step becomes stopped and the run stays resumable."""
        run = self._sync_source_usage(run)
        stopped = ResearchStepRun(step.id, "stopped", input_summary=step.label).transition("stopped")
        run = self._save(run.with_step_run(stopped).stop())
        self._event(emit, step, "stopped", reason="用户已停止研究")
        return run

    @staticmethod
    def _record_ids(records: tuple[dict[str, Any], ...], *, facts: bool) -> tuple[str, ...]:
        ids: list[str] = []
        for item in records:
            if facts:
                value = item.get("id")
                if isinstance(value, str) and value:
                    ids.append(value)
            else:
                try:
                    ids.append(research_artifact_id(EvidenceArtifact.from_dict(item)))
                except (TypeError, ValueError):
                    continue
        return tuple(sorted(set(ids)))

    @staticmethod
    def _existing_evidence_ids(run: ResearchRun) -> tuple[set[str], set[str]]:
        fact_ids: set[str] = set()
        artifact_ids: set[str] = set()
        for step_run in run.step_runs:
            fact_ids.update(ResearchExecutor._record_ids(step_run.facts, facts=True))
            artifact_ids.update(ResearchExecutor._record_ids(step_run.artifacts, facts=False))
        return fact_ids, artifact_ids

    @staticmethod
    def _typed_records(result: Mapping[str, Any], key: str, model: Any) -> tuple[dict[str, Any], ...]:
        raw = result.get(key, ()) or ()
        if not isinstance(raw, (tuple, list)):
            raise ValueError(f"gap {key} must be an array")
        values = []
        for item in raw:
            if isinstance(item, model):
                value = item
            elif isinstance(item, Mapping):
                value = model.from_dict(item)
            else:
                raise ValueError(f"gap {key} contains an invalid record")
            values.append(value.to_dict())
        return tuple(values)

    def _mark_gap(self, run: ResearchRun, gap: ResearchGap, status: str) -> ResearchRun:
        run = self._put_gap(run, gap, status)
        return self._save(run)

    def _add_blocked_iteration(self, run: ResearchRun, gap: ResearchGap, source_kind: str,
                               request_hash: str, reason: str) -> ResearchRun:
        number = max((item.number for item in run.iterations), default=0) + 1
        step_id = f"gap_loop_step_{number}"
        iteration = ResearchIteration(number, gap.id, step_id, source_kind, request_hash,
                                      (), (), 0, 0.0, "blocked", reason)
        run = self._update_iteration(run, iteration)
        run = self._put_gap(run, gap, "blocked")
        return self._save(run)

    def _answer_gap_loop(self, run: ResearchRun, step: ResearchStep, result: Mapping[str, Any],
                         stop_event: Event) -> tuple[ResearchRun, Mapping[str, Any]]:
        budget_info = self._effective_loop_budget(run)
        if budget_info is None:
            return run, result
        run, budget = budget_info
        loop_started = time.monotonic()
        elapsed_before_loop = sum(item.elapsed_seconds for item in run.iterations)
        candidate = result
        while True:
            report = self._verification(candidate)
            if report is None:
                return run, candidate
            gaps = identify_research_gaps(run, report)
            before_gap_state = run
            active_ids = {gap.id for gap in gaps}
            for prior in run.gaps:
                if prior.id not in active_ids and prior.status in {"open", "authorized"}:
                    run = self._put_gap(run, prior, "resolved")
                    for iteration in run.iterations:
                        if iteration.gap_id == prior.id and iteration.decision == "continue":
                            run = self._update_iteration(run, replace(
                                iteration, decision="resolved", stop_reason="",
                            ))
            for gap in gaps:
                run = self._put_gap(run, gap, "open")
            if run != before_gap_state:
                run = self._save(run)
            if not gaps:
                return run, candidate

            gap = gaps[0]
            source_kind = gap.allowed_source_kinds[0]
            request_hash = self._request_hash(run, gap, source_kind)
            prior = next((item for item in reversed(run.iterations)
                          if (item.gap_id, item.source_kind, item.request_hash)
                          == (gap.id, source_kind, request_hash)), None)
            if prior is not None:
                if prior.decision == "started":
                    prior_step = next((item for item in run.step_runs if item.step_id == prior.step_id), None)
                    if prior_step is None or prior_step.status != "completed":
                        if prior_step is not None and prior_step.status == "running":
                            run = run.with_step_run(prior_step.transition("stopped", error="interrupted_unknown_outcome"))
                        run = self._update_iteration(run, replace(
                            prior, decision="stopped", stop_reason="interrupted_unknown_outcome",
                        ))
                        run = self._put_gap(run, gap, "blocked")
                        return self._save(run), candidate
                    prior = replace(prior, decision="continue", stop_reason="")
                    run = self._update_iteration(run, prior)
                if prior.decision not in {"continue", "started"}:
                    run = self._put_gap(run, gap, "blocked" if prior.decision in {"blocked", "failed", "stopped"} else "no_gain")
                    return self._save(run), candidate
                # The current candidate already consumed this persisted result; do not
                # dispatch the same canonical request again when the gap remains.
                stopped = replace(prior, decision="no_gain", stop_reason="no_gain")
                run = self._update_iteration(run, stopped)
                run = self._put_gap(run, gap, "no_gain")
                return self._save(run), candidate

            used_calls = sum(item.calls_used for item in run.iterations)
            elapsed_now = time.monotonic() - loop_started
            if (len(run.iterations) >= budget.max_iterations
                    or used_calls >= budget.max_source_calls and source_kind != "local_pdf"
                    or elapsed_before_loop + elapsed_now >= budget.max_elapsed_seconds
                    or stop_event.is_set()):
                reason = "cancelled_before_dispatch" if stop_event.is_set() else "budget_exhausted"
                return self._add_blocked_iteration(run, gap, source_kind, request_hash, reason), candidate

            number = max((item.number for item in run.iterations), default=0) + 1
            plan_ids = {item.id for item in run.plan.steps}
            while f"gap_loop_step_{number}" in plan_ids or any(item.step_id == f"gap_loop_step_{number}" for item in run.step_runs):
                number += 1
            step_id = f"gap_loop_step_{number}"
            iteration = ResearchIteration(
                number, gap.id, step_id, source_kind, request_hash, (), (), 0, 0.0, "started",
            )
            run = self._update_iteration(run, iteration)
            run = self._put_gap(run, gap, "authorized")
            running = ResearchStepRun(step_id, "running", input_summary="按授权来源补充证据").transition("running")
            run = self._save(run.with_step_run(running))
            selected_gap = replace(gap, allowed_source_kinds=(source_kind,), status="authorized")
            if stop_event.is_set():
                stopped = replace(iteration, decision="stopped", stop_reason="cancelled_before_dispatch")
                run = self._update_iteration(run, stopped)
                run = run.with_step_run(running.transition("stopped", error="cancelled_before_dispatch"))
                run = self._put_gap(run, gap, "blocked")
                return self._save(run), candidate

            before_calls = run.source_usage.total
            call_started = time.monotonic()
            try:
                raw = self.gap_resolver(selected_gap, run) or {}
                if not isinstance(raw, Mapping):
                    raise ValueError("gap resolver must return an object")
                run = self._sync_source_usage(run)
                source_usage_delta = max(0, run.source_usage.total - before_calls)
                calls_used = (max(source_usage_delta, raw.get("calls_used", 0))
                              if source_kind == "local_pdf"
                              else source_usage_delta if callable(getattr(self.source_budget, "snapshot", None))
                              else raw.get("calls_used", 0))
                if isinstance(calls_used, bool) or not isinstance(calls_used, int) or calls_used < 0:
                    raise ValueError("gap source call count is invalid")
                artifacts = self._typed_records(raw, "artifacts", EvidenceArtifact)
                facts = self._typed_records(raw, "facts", Fact)
                conflicts = self._typed_records(raw, "conflicts", FactConflict)
            except Exception:
                run = self._sync_source_usage(run)
                calls_used = (1 if source_kind == "local_pdf" else
                              max(0, run.source_usage.total - before_calls))
                failed = replace(iteration, calls_used=calls_used,
                                 elapsed_seconds=time.monotonic() - call_started,
                                 decision="failed", stop_reason="source_failed")
                run = self._update_iteration(run, failed)
                run = run.with_step_run(ResearchStepRun(
                    step_id, "failed", input_summary="按授权来源补充证据",
                    error="gap_resolution_failed",
                ).transition("failed", error="gap_resolution_failed"))
                run = self._put_gap(run, gap, "blocked")
                return self._save(run), candidate

            if raw.get("status") in ("unsupported", "unavailable"):
                blocked = replace(iteration, calls_used=calls_used,
                                  elapsed_seconds=time.monotonic() - call_started,
                                  decision="blocked", stop_reason="source_unavailable")
                run = self._update_iteration(run, blocked)
                run = run.with_step_run(ResearchStepRun(
                    step_id, "skipped", input_summary="按授权来源补充证据",
                    error="source_unavailable",
                ).transition("skipped", error="source_unavailable"))
                run = self._put_gap(run, gap, "blocked")
                return self._save(run), candidate

            fact_ids, artifact_ids = self._existing_evidence_ids(run)
            new_fact_ids = tuple(item.get("id", "") for item in facts
                                 if item.get("id") and item.get("id") not in fact_ids)
            new_artifact_ids = tuple(
                artifact_id for item in artifacts
                if (artifact_id := research_artifact_id(EvidenceArtifact.from_dict(item))) not in artifact_ids
            )
            elapsed = time.monotonic() - call_started
            decision = "continue" if new_fact_ids or new_artifact_ids else "no_gain"
            stop_reason = "" if decision == "continue" else "no_gain"
            completed_step = ResearchStepRun(
                step_id, "completed", input_summary="按授权来源补充证据",
                result_summary="已保存新的范围内证据" if decision == "continue" else "未取得新增证据",
                artifacts=artifacts, facts=facts, conflicts=conflicts,
            )
            iteration = replace(iteration, new_fact_ids=tuple(sorted(set(new_fact_ids))),
                                new_artifact_ids=tuple(sorted(set(new_artifact_ids))),
                                calls_used=calls_used, elapsed_seconds=elapsed,
                                decision=decision, stop_reason=stop_reason)
            run = self._update_iteration(run, iteration).with_step_run(completed_step)
            run = self._put_gap(run, gap, "authorized" if decision == "continue" else "no_gain")
            run = self._save(run)
            if decision == "no_gain" or stop_event.is_set():
                return run, candidate
            synthesis_started = time.monotonic()
            try:
                candidate = self._call(step, run)
            finally:
                run = self._add_iteration_elapsed(run, iteration.number,
                                                  time.monotonic() - synthesis_started)
            run = self._sync_source_usage(run)

    def _run(self, run: ResearchRun, stop_event: Event, emit: Callable[[dict[str, Any]], None]) -> ResearchRun:
        while True:
            ready = self._ready(run)
            if not ready:
                completed_ids = {item.step_id for item in run.step_runs if item.status == "completed"}
                if all(step.id in completed_ids for step in run.plan.steps):
                    return self._save(run.transition("verifying"))
                return self._save(run.transition("failed"))
            if stop_event.is_set():
                return self._stop(run, emit, ready[0])

            # Only independent external retrieval can overlap. All normalization,
            # comparison, verification and answer work remains ordered.
            parallel = [step for step in ready if step.kind in {"retrieve", "tool"}]
            batch = parallel if parallel else [ready[0]]
            if len(batch) == 1:
                run, terminal = self._execute_one(run, batch[0], stop_event, emit)
                if terminal:
                    return run
                continue
            with ThreadPoolExecutor(max_workers=min(3, len(batch)), thread_name_prefix="research-step") as pool:
                # Running state is also persisted before an external call starts so
                # a restart cannot mistake it for an untouched step.
                for step in batch:
                    running = ResearchStepRun(step.id, "running", input_summary=step.label).transition("running")
                    run = self._save(run.with_step_run(running))
                    self._event(emit, step, "running")
                futures = {pool.submit(self._call, step, run): step for step in batch}
                failure: tuple[ResearchStep, str] | None = None
                for future in as_completed(futures):
                    step = futures[future]
                    if stop_event.is_set():
                        for pending in futures:
                            pending.cancel()
                        return self._stop(run, emit, step)
                    try:
                        result = future.result()
                        run = self._sync_source_usage(run)
                    except Exception as exc:
                        run = self._sync_source_usage(run)
                        # Persist the failed step immediately, but keep collecting:
                        # a sibling may already have produced reusable evidence.
                        if failure is None:
                            failure = (step, str(exc))
                            failed = ResearchStepRun(step.id, "failed", input_summary=step.label, error=str(exc)).transition("failed", error=str(exc))
                            run = self._save(run.with_step_run(failed).transition("failed"))
                            self._event(emit, step, "failed", reason="该步骤未完成")
                    else:
                        run = self._complete(run, step, result, emit)
                if failure is not None:
                    return run

    def _execute_one(self, run: ResearchRun, step: ResearchStep, stop_event: Event, emit: Callable[[dict[str, Any]], None]) -> tuple[ResearchRun, bool]:
        if stop_event.is_set():
            return self._stop(run, emit, step), True
        running = ResearchStepRun(step.id, "running", input_summary=step.label).transition("running")
        run = self._save(run.with_step_run(running))
        self._event(emit, step, "running")
        try:
            gap_iteration = next((item for item in reversed(run.iterations)
                                  if item.decision in {"continue", "started"}
                                  and any(step_run.step_id == item.step_id and step_run.status == "completed"
                                          for step_run in run.step_runs)), None) if step.kind == "answer" else None
            synthesis_started = time.monotonic()
            try:
                result = self._call(step, run)
            finally:
                if gap_iteration is not None:
                    run = self._add_iteration_elapsed(run, gap_iteration.number,
                                                      time.monotonic() - synthesis_started)
            run = self._sync_source_usage(run)
            if step.kind == "answer":
                run, result = self._answer_gap_loop(run, step, result, stop_event)
                report = self._verification(result)
                if report is not None and report.status == "blocked" and not stop_event.is_set():
                    raise ValueError("research answer verification blocked")
        except Exception as exc:
            run = self._sync_source_usage(run)
            return self._fail(run, step, str(exc), emit), True
        if stop_event.is_set():
            return self._stop(run, emit, step), True
        return self._complete(run, step, result, emit), False

    def _call(self, step: ResearchStep, run: ResearchRun) -> Mapping[str, Any]:
        handler = self.handlers.get(step.kind)
        if handler is None:
            raise ValueError(f"research step {step.id} has no production handler")
        # A plan does not persist raw tool arguments/provider freshness metadata.
        # Therefore caching is deliberately disabled unless a future controlled tool
        # contract supplies provider + tool_name + canonical arguments + as_of_date.
        result = handler(step, run) or {}
        if not isinstance(result, Mapping):
            raise ValueError("research step handler must return an object")
        if "analysis" in result:
            raw_analysis = result["analysis"]
            if isinstance(raw_analysis, ResearchAnalysis):
                analysis = raw_analysis
            elif isinstance(raw_analysis, Mapping):
                analysis = ResearchAnalysis.from_dict(raw_analysis)
            else:
                raise ValueError("research analysis output must be an object")
            return {**result, "analysis": analysis}
        return result

    def _complete(self, run: ResearchRun, step: ResearchStep, result: Mapping[str, Any], emit: Callable[[dict[str, Any]], None]) -> ResearchRun:
        completed = ResearchStepRun(
            step.id, "completed", input_summary=str(result.get("input_summary", step.label)),
            result_summary=str(result.get("answer", result.get("result_summary", ""))),
            artifacts=tuple(result.get("artifacts", ())), facts=tuple(result.get("facts", ())),
            conflicts=tuple(result.get("conflicts", ())), verification=result.get("verification"),
            analysis=result.get("analysis"),
        )
        run = self._save(run.with_step_run(completed))
        self._event(emit, step, "completed", evidence_count=len(completed.artifacts) + len(completed.facts))
        return run

    def _fail(self, run: ResearchRun, step: ResearchStep, error: str, emit: Callable[[dict[str, Any]], None]) -> ResearchRun:
        run = self._sync_source_usage(run)
        failed = ResearchStepRun(step.id, "failed", input_summary=step.label, error=error).transition("failed", error=error)
        run = self._save(run.with_step_run(failed).transition("failed"))
        self._event(emit, step, "failed", reason="该步骤未完成")
        return run
