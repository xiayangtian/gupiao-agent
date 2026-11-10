"""Research-only source dispatch; callers must not checkpoint tool arguments."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Callable

from webapp.agent_graph.tools import ControlledToolRegistry, ToolExecutionResult, ToolSpec, _validate_value
from webapp.chat_models import ToolPolicy
from webapp.source_adapters import SourceAccess
from webapp.source_runtime import SourceCall, SourceRuntime


class ResearchControlledSources:
    """Legacy, untrusted ToolSpec-based dispatch; not a research broker entry point.

    Caller-provided executors cannot establish fixed-adapter provenance. Cached
    ledger results are not trusted research bindings. This compatibility facade
    must not be used by the research source broker.
    """

    def __init__(self, *, policy: ToolPolicy, runtime: SourceRuntime,
                 specs: Sequence[ToolSpec], scope_guard: Any, access: SourceAccess,
                 resolver: Callable[[str], str | None] | None) -> None:
        if not isinstance(policy, ToolPolicy) or policy.intent != "research_task":
            raise ValueError("research tool policy required")
        if not isinstance(runtime, SourceRuntime) or runtime.ledger is None:
            raise ValueError("research source calls require a durable ledger")
        if not isinstance(access, SourceAccess) or runtime.budget.limits()["total"] > policy.max_calls:
            raise ValueError("research source access or budget is invalid")
        if not callable(getattr(scope_guard, "_bind_web_query_to_scope", None)) or not callable(
            getattr(scope_guard, "_tool_arguments_within_scope", None)
        ):
            raise ValueError("research scope guard is required")
        for spec in specs:
            if not isinstance(spec, ToolSpec) or spec.runtime_managed or not (
                (spec.name == "web_search" and spec.provider == "web"
                 and spec.operation == "web_search" and spec.category == "web")
                or (spec.name != "web_search" and spec.provider == "mcp"
                    and spec.operation == spec.name and spec.category == "market")
            ):
                raise ValueError("invalid research source specification")
        self._registry = ControlledToolRegistry(policy=policy, available_specs=specs, source_runtime=runtime)
        self._specs = {spec.name: spec for spec in specs if spec.name in policy.allowed_tools
                       and getattr(policy.source_policy, {'web': 'web', 'market': 'market_data'}[spec.category])
                       and getattr(runtime.scope.source_policy, {'web': 'web', 'market': 'market_data'}[spec.category])}
        self._guard = scope_guard
        self._resolver = resolver
        self._access = access

    def execute(self, name: str, arguments: Any) -> ToolExecutionResult:
        spec = self._specs.get(name)
        if spec is None:
            return ToolExecutionResult(str(name)[:64], "unavailable", "not_authorized", "工具调用失败：未授权")
        if not isinstance(arguments, Mapping) or not _validate_value(arguments, spec.parameters):
            return ToolExecutionResult(name, "unavailable", "invalid_arguments", "工具调用失败：参数不符合服务端 schema")
        args = dict(arguments)
        try:
            if name == "web_search":
                args = self._guard._bind_web_query_to_scope(args, self._registry.source_runtime.scope, self._resolver)
            if args is None or not self._guard._tool_arguments_within_scope(
                args, self._registry.source_runtime.scope, self._resolver,
            ):
                return ToolExecutionResult(name, "unavailable", "out_of_scope", "工具调用失败：超出范围")
        except Exception:
            return ToolExecutionResult(name, "unavailable", "out_of_scope", "工具调用失败：超出范围")
        if not self._access.permits(SourceCall(spec.provider, spec.operation, spec.category, args)):
            return ToolExecutionResult(name, "unavailable", "not_authorized", "工具调用失败：未授权")
        return self._registry.execute(name, args)
