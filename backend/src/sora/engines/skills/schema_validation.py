"""Small, dependency-free JSON Schema validator for skill manifests.

Only the keywords used by SORA's builtin skill manifests are supported:
type, properties, required, additionalProperties, enum, minLength, maxLength,
minimum, maximum, items, minItems and maxItems. Unknown keywords are ignored
so manifests can carry documentation metadata.
"""

from __future__ import annotations

from typing import Any


def _type_matches(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    return True


def validate_instance(instance: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Return human-readable validation errors; an empty list means valid."""
    errors: list[str] = []
    expected_type = schema.get("type")
    if isinstance(expected_type, str):
        if not _type_matches(instance, expected_type):
            return [f"{path}: expected {expected_type}"]
    elif isinstance(expected_type, list):
        if not any(_type_matches(instance, t) for t in expected_type if isinstance(t, str)):
            return [f"{path}: expected one of {expected_type}"]

    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: must be one of {schema['enum']}")

    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < int(schema["minLength"]):
            errors.append(f"{path}: shorter than {schema['minLength']} characters")
        if "maxLength" in schema and len(instance) > int(schema["maxLength"]):
            errors.append(f"{path}: longer than {schema['maxLength']} characters")

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(f"{path}: below minimum {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(f"{path}: above maximum {schema['maximum']}")

    if isinstance(instance, dict):
        properties = schema.get("properties") or {}
        if isinstance(properties, dict):
            for key in schema.get("required") or []:
                if key not in instance:
                    errors.append(f"{path}: missing required property '{key}'")
            if schema.get("additionalProperties") is False:
                for key in instance:
                    if key not in properties:
                        errors.append(f"{path}: unexpected property '{key}'")
            for key, value in instance.items():
                child = properties.get(key)
                if isinstance(child, dict):
                    errors.extend(validate_instance(value, child, f"{path}.{key}"))

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < int(schema["minItems"]):
            errors.append(f"{path}: fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(instance) > int(schema["maxItems"]):
            errors.append(f"{path}: more than {schema['maxItems']} items")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for index, item in enumerate(instance):
                errors.extend(validate_instance(item, item_schema, f"{path}[{index}]"))
    return errors
