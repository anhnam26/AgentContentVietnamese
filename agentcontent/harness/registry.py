"""Tool registry: declare tools once, expose JSON schemas to the model, validate its arguments."""

from dataclasses import dataclass, field
import json
from typing import Any, Callable

SIDE_EFFECTS = ("read", "write", "external")


@dataclass
class ToolResult:
    ok: bool
    content: str
    data: Any = None              # structured payload kept for code (phase gates, artifacts)
    artifacts: list = field(default_factory=list)
    duration: float = 0.0

    @classmethod
    def coerce(cls, value):
        if isinstance(value, ToolResult):
            return value
        if isinstance(value, str):
            return cls(True, value)
        return cls(True, json.dumps(value, ensure_ascii=False, indent=1), data=value)


class ToolError(Exception):
    """Raise inside a tool for an expected failure; the message is shown to the model."""


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    handler: Callable
    side_effect: str = "read"

    def spec(self):
        return {"name": self.name, "description": self.description, "parameters": self.parameters}


class ToolRegistry:
    def __init__(self):
        self._tools = {}

    def register(self, tool):
        if tool.side_effect not in SIDE_EFFECTS:
            raise ValueError(f"side_effect không hợp lệ: {tool.side_effect}")
        if tool.name in self._tools:
            raise ValueError(f"Tool trùng tên: {tool.name}")
        self._tools[tool.name] = tool
        return tool

    def tool(self, name, description, parameters=None, side_effect="read"):
        """Decorator: @registry.tool("web_search", "...", {...schema...})."""
        def decorate(handler):
            self.register(Tool(name, description, parameters or {"type": "object", "properties": {}},
                               handler, side_effect))
            return handler
        return decorate

    def get(self, name):
        return self._tools.get(name)

    def names(self):
        return list(self._tools)

    def specs(self, names=None):
        selected = self._tools if names is None else {n: self._tools[n] for n in names if n in self._tools}
        return [tool.spec() for tool in selected.values()]

    def __contains__(self, name):
        return name in self._tools


# -- minimal JSON-schema validation --------------------------------------------------------------
# Small models often send "5" for 5 or a single string for a list; coerce those instead of failing.

TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool,
         "array": list, "object": dict}


def _coerce(value, expected):
    if expected == "integer" and isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value)
    if expected == "number" and isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return value
    if expected == "array" and isinstance(value, (str, dict)):
        return [value]
    if expected == "boolean" and isinstance(value, str) and value.lower() in {"true", "false"}:
        return value.lower() == "true"
    if expected == "string" and isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return value


def validate(schema, value, path="arguments"):
    """Return (coerced_value, [errors])."""
    errors = []
    expected = schema.get("type")
    if expected:
        value = _coerce(value, expected)
        python_type = TYPES.get(expected)
        wrong = python_type and (not isinstance(value, python_type)
                                 or (expected in {"integer", "number"} and isinstance(value, bool)))
        if wrong:
            return value, [f"{path} phải có kiểu {expected}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path} phải là một trong {schema['enum']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path} phải ≥ {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path} phải ≤ {schema['maximum']}")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            errors.append(f"{path} quá ngắn")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path} dài quá {schema['maxLength']} ký tự")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            errors.append(f"{path} cần ít nhất {schema['minItems']} phần tử")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path} tối đa {schema['maxItems']} phần tử")
        if "items" in schema:
            items = []
            for index, item in enumerate(value):
                item, item_errors = validate(schema["items"], item, f"{path}[{index}]")
                items.append(item)
                errors += item_errors
            value = items
    if isinstance(value, dict) and expected == "object":
        properties = schema.get("properties", {})
        value = dict(value)
        for name in schema.get("required", []):
            if name not in value:
                errors.append(f"thiếu {path}.{name}")
        for name, prop in properties.items():
            if name not in value and "default" in prop:
                value[name] = prop["default"]
        for name in list(value):
            if name in properties:
                value[name], prop_errors = validate(properties[name], value[name], f"{path}.{name}")
                errors += prop_errors
            elif schema.get("additionalProperties") is False:
                value.pop(name)  # tolerate extra keys from small models, drop them silently
    return value, errors
