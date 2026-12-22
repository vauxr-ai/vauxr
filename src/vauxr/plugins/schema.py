"""Fail-closed JSON Schema validation for client-declared action parameters.

Validates payloads in core before any client.action.request leaves the gateway,
without requiring optional dev-only packages at runtime.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_MAX_DEPTH = 12


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "null":
        return value is None
    if expected == "boolean":
        return type(value) is bool
    if expected == "integer":
        return type(value) is int
    if expected == "number":
        return type(value) in (int, float)
    if expected == "string":
        return isinstance(value, str)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, Mapping)
    return False


def validate_json_schema(value: Any, schema: Mapping[str, Any], *, _depth: int = 0) -> str | None:
    """Return None if value satisfies schema, or a short error message otherwise."""
    if _depth > _MAX_DEPTH:
        return "Schema nesting depth exceeded"
    if not isinstance(schema, Mapping):
        return "Invalid schema"

    if "const" in schema:
        expected_const = schema["const"]
        if type(value) is not type(expected_const) or value != expected_const:
            return "Value does not match const"

    if "enum" in schema:
        allowed = schema["enum"]
        if not isinstance(allowed, (list, tuple)):
            return "Invalid enum schema"
        if not any(type(value) is type(item) and value == item for item in allowed):
            return "Value is not one of the allowed enum values"

    if "type" in schema:
        expected_type = schema["type"]
        if isinstance(expected_type, str):
            if not _matches_type(value, expected_type):
                return f"Expected type {expected_type}"
        elif isinstance(expected_type, (list, tuple)) and all(isinstance(t, str) for t in expected_type):
            if not any(_matches_type(value, t) for t in expected_type):
                return f"Expected one of types {', '.join(expected_type)}"
        else:
            return "Invalid type constraint"

    if isinstance(value, str):
        min_len = schema.get("minLength")
        max_len = schema.get("maxLength")
        if type(min_len) is int and len(value) < min_len:
            return f"String shorter than minLength {min_len}"
        if type(max_len) is int and len(value) > max_len:
            return f"String exceeds maxLength {max_len}"

    if type(value) in (int, float):
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        if type(minimum) in (int, float) and value < minimum:
            return f"Number below minimum {minimum}"
        if type(maximum) in (int, float) and value > maximum:
            return f"Number exceeds maximum {maximum}"

    if isinstance(value, list):
        min_items = schema.get("minItems")
        max_items = schema.get("maxItems")
        if type(min_items) is int and len(value) < min_items:
            return f"Array shorter than minItems {min_items}"
        if type(max_items) is int and len(value) > max_items:
            return f"Array exceeds maxItems {max_items}"
        items_schema = schema.get("items")
        if isinstance(items_schema, Mapping):
            for idx, item in enumerate(value):
                err = validate_json_schema(item, items_schema, _depth=_depth + 1)
                if err is not None:
                    return f"Item {idx}: {err}"

    if isinstance(value, Mapping):
        required = schema.get("required", ())
        if isinstance(required, (list, tuple)):
            for key in required:
                if not isinstance(key, str) or key not in value:
                    return f"Missing required property {key!r}"
        properties = schema.get("properties")
        props_map = properties if isinstance(properties, Mapping) else {}
        additional = schema.get("additionalProperties", True)
        for key, prop_val in value.items():
            if not isinstance(key, str):
                return "Object keys must be strings"
            if key in props_map and isinstance(props_map[key], Mapping):
                err = validate_json_schema(prop_val, props_map[key], _depth=_depth + 1)
                if err is not None:
                    return f"Property {key!r}: {err}"
            elif additional is False:
                return f"Unexpected property {key!r}"
            elif isinstance(additional, Mapping):
                err = validate_json_schema(prop_val, additional, _depth=_depth + 1)
                if err is not None:
                    return f"Property {key!r}: {err}"

    if "anyOf" in schema and isinstance(schema["anyOf"], (list, tuple)):
        if not any(
            isinstance(sub, Mapping) and validate_json_schema(value, sub, _depth=_depth + 1) is None
            for sub in schema["anyOf"]
        ):
            return "Value did not match anyOf schema"

    if "oneOf" in schema and isinstance(schema["oneOf"], (list, tuple)):
        matches = sum(
            1
            for sub in schema["oneOf"]
            if isinstance(sub, Mapping) and validate_json_schema(value, sub, _depth=_depth + 1) is None
        )
        if matches != 1:
            return "Value did not match exactly one schema in oneOf"

    return None
