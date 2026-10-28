"""Policy-filtered model tool schemas backed by the shared SourceRuntime."""

from __future__ import annotations

import copy
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Callable, Literal

from webapp.chat_models import ToolPolicy
from webapp.source_runtime import SourceCall, SourceResult, SourceRuntime

ToolCategory = Literal["local", "market", "web"]
_TOOL_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_SUPPORTED_SCHEMA_TYPES = frozenset({"object", "array", "string", "integer", "number", "boolean"})


def _validate_schema_node(schema: Any, *, root: bool = False) -> None:
    if not isinstance(schema, Mapping) or schema.get("type") not in _SUPPORTED_SCHEMA_TYPES:
        raise ValueError("tool parameter schema contains an unsupported type")
    kind = schema["type"]
    if kind == "object":
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if not isinstance(properties, Mapping) or not isinstance(required, list):
            raise ValueError("tool object schema is malformed")
        if any(not isinstance(key, str) or not key for key in properties):
            raise ValueError("tool property names must be non-empty strings")
        if any(key not in properties for key in required):
            raise ValueError("tool required properties must be declared")
        if schema.get("additionalProperties", False) is not False:
            raise ValueError("tool object schema must forbid additional properties")
        for child in properties.values():
            _validate_schema_node(child)
    elif kind == "array":
        if "items" not in schema:
            raise ValueError("tool array schema requires item schema")
        _validate_schema_node(schema["items"])
    if "enum" in schema and (not isinstance(schema["enum"], list) or not schema["enum"]):
        raise ValueError("tool enum must be a non-empty array")
    for key in ("minLength", "maxLength", "minItems", "maxItems"):
        value = schema.get(key)
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError(f"tool schema {key} must be a non-negative integer")
    for key in ("minimum", "maximum"):
        value = schema.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)):
            raise ValueError(f"tool schema {key} must be finite")
    pattern = schema.get("pattern")
    if pattern is not None:
        if not isinstance(pattern, str) or len(pattern) > 200:
            raise ValueError("tool schema pattern is invalid")
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError("tool schema pattern is invalid") from exc
    if root and kind != "object":
        raise ValueError("tool parameters must be an object schema")


def _matches_type(value: Any, kind: str) -> bool:
    if kind == "object":
        return isinstance(value, Mapping)
    if kind == "array":
        return isinstance(value, list)
    if kind == "string":
        return isinstance(value, str)
    if kind == "boolean":
        return type(value) is bool
    if kind == "integer":
        return type(value) is int
    if kind == "number":
        return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
    return False


def _validate_value(value: Any, schema: Mapping[str, Any]) -> bool:
    kind = schema["type"]
    if not _matches_type(value, kind):
        return False
    if "enum" in schema and value not in schema["enum"]:
        return False
    if kind == "string":
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", 1_000_000):
            return False
        if "pattern" in schema and re.fullmatch(schema["pattern"], value) is None:
            return False
    elif kind in {"integer", "number"}:
        if value < schema.get("minimum", -math.inf) or value > schema.get("maximum", math.inf):
            return False
    elif kind == "array":
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", 1_000):
            return False
        if any(not _validate_value(item, schema["items"]) for item in value):
            return False
    elif kind == "object":
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if set(value) - set(properties) or set(required) - set(value):
            return False
        if any(not _validate_value(item, properties[key]) for key, item in value.items()):
            return False
    return True


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    provider: str
    operation: str
    category: ToolCategory
    parameters: Mapping[str, Any]
    execute: Callable[[dict[str, Any]], SourceResult]
    runtime_managed: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _TOOL_NAME_RE.fullmatch(self.name):
            raise ValueError("tool name is invalid")
        for field_name in ("description", "provider", "operation"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip() or len(value) > 500:
                raise ValueError(f"tool {field_name} is invalid")
        if self.category not in {"local", "market", "web"}:
            raise ValueError("tool category is invalid")
        if not callable(self.execute):
            raise ValueError("tool executor must be callable")
        if type(self.runtime_managed) is not bool:
            raise ValueError("runtime_managed must be a boolean")
        schema = copy.deepcopy(dict(self.parameters)) if isinstance(self.parameters, Mapping) else None
        _validate_schema_node(schema, root=True)
        object.__setattr__(self, "parameters", schema)

    def model_definition(self) -> dict[str, Any]:
        return {"type": "function", "function": {
            "name": self.name,
            "description": self.description,
            "parameters": copy.deepcopy(dict(self.parameters)),
        }}


@dataclass(frozen=True)
class ToolExecutionResult:
    name: str
    status: str
    error_code: str
    content: str
    source_result: SourceResult | None = None


class ControlledToolRegistry:
    """Expose and execute only policy-authorized tools through SourceRuntime."""

    def __init__(
        self,
        *,
        policy: ToolPolicy,
        available_specs: Sequence[ToolSpec],
        source_runtime: SourceRuntime,
        result_max_chars: int = 4_000,
    ) -> None:
        if not isinstance(policy, ToolPolicy):
            raise ValueError("policy must be a ToolPolicy")
        if not isinstance(source_runtime, SourceRuntime):
            raise ValueError("source_runtime must be a SourceRuntime")
        if type(result_max_chars) is not int or not 256 <= result_max_chars <= 20_000:
            raise ValueError("result_max_chars must be between 256 and 20000")
        specs: dict[str, ToolSpec] = {}
        for spec in available_specs:
            if not isinstance(spec, ToolSpec):
                raise ValueError("available_specs must contain ToolSpec values")
            if spec.name in specs:
                raise ValueError("available tool names must be unique")
            specs[spec.name] = spec
        policy_sources = {
            "local": policy.source_policy.local_pdf,
            "market": policy.source_policy.market_data,
            "web": policy.source_policy.web,
        }
        self.policy = policy
        self._specs = {
            name: spec for name, spec in specs.items()
            if name in policy.allowed_tools and policy_sources[spec.category]
        }
        self.source_runtime = source_runtime
        self.result_max_chars = result_max_chars

    @property
    def model_tools(self) -> list[dict[str, Any]]:
        return [spec.model_definition() for spec in self._specs.values()]

    def execute(self, name: str, arguments: Any) -> ToolExecutionResult:
        spec = self._specs.get(name)
        if spec is None:
            return ToolExecutionResult(name=str(name)[:64], status="unavailable",
                                       error_code="not_authorized", content="工具调用失败：未授权")
        if not isinstance(arguments, Mapping) or not _validate_value(arguments, spec.parameters):
            return ToolExecutionResult(name=spec.name, status="unavailable",
                                       error_code="invalid_arguments", content="工具调用失败：参数不符合服务端 schema")
        args = copy.deepcopy(dict(arguments))
        call = SourceCall(spec.provider, spec.operation, spec.category, args)
        try:
            result = spec.execute(args) if spec.runtime_managed else self.source_runtime.call(
                call, lambda: spec.execute(args),
            )
        except Exception:
            result = self.source_runtime.unavailable(call, "source_failed")
        if not isinstance(result, SourceResult):
            result = self.source_runtime.unavailable(call, "unsupported_result")
        if result.status in {"success", "partial"}:
            content = result.content[:self.result_max_chars]
            error_code = ""
        else:
            error_code = result.error_code or "source_failed"
            content = f"工具调用失败：{error_code}"
        return ToolExecutionResult(
            name=spec.name, status=result.status, error_code=error_code,
            content=content, source_result=result,
        )
