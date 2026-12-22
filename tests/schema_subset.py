"""A small JSON Schema (2020-12) validator for the contracts in contracts/.

jsonschema is not a dev dependency, so the contract tests use this subset. It
refuses any keyword it does not implement, so a schema cannot silently grow a
rule these tests would skip.
"""

from __future__ import annotations

import re
from datetime import datetime

ANNOTATIONS = frozenset(
    {"$schema", "$id", "title", "description", "default", "examples", "$defs"}
)
SUPPORTED = ANNOTATIONS | {
    "$ref",
    "anyOf",
    "const",
    "enum",
    "type",
    "required",
    "properties",
    "additionalProperties",
    "items",
    "minItems",
    "maxItems",
    "uniqueItems",
    "pattern",
    "minLength",
    "minimum",
    "maximum",
    "format",
}

_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "null": lambda v: v is None,
}


def errors(value: object, schema: dict, root: dict | None = None, at: str = "$"):
    """Yield one message per violation of ``schema`` by ``value``."""
    root = schema if root is None else root
    unknown = set(schema) - SUPPORTED
    if unknown:
        raise NotImplementedError(f"{at}: unsupported keywords {sorted(unknown)}")
    if "$ref" in schema:
        target = root
        for part in str(schema["$ref"]).removeprefix("#/").split("/"):
            target = target[part]
        yield from errors(value, target, root, at)
    if "anyOf" in schema:
        branches = [list(errors(value, item, root, at)) for item in schema["anyOf"]]
        if all(branches):
            detail = " | ".join("; ".join(branch) for branch in branches)
            yield f"{at}: matches no anyOf branch ({detail})"
    if "const" in schema and value != schema["const"]:
        yield f"{at}: {value!r} != const {schema['const']!r}"
    if "enum" in schema and value not in schema["enum"]:
        yield f"{at}: {value!r} not in {schema['enum']!r}"
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_TYPES[name](value) for name in types):
            yield f"{at}: {type(value).__name__} is not {types}"
            return
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                yield f"{at}: missing required {key!r}"
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            for key in sorted(set(value) - set(properties)):
                yield f"{at}: unexpected key {key!r}"
        for key, child in properties.items():
            if key in value:
                yield from errors(value[key], child, root, f"{at}.{key}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            yield f"{at}: fewer than {schema['minItems']} items"
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            yield f"{at}: more than {schema['maxItems']} items"
        if schema.get("uniqueItems") and len({repr(v) for v in value}) != len(value):
            yield f"{at}: items are not unique"
        if "items" in schema:
            for index, item in enumerate(value):
                yield from errors(item, schema["items"], root, f"{at}[{index}]")
    if isinstance(value, str):
        if "pattern" in schema and not re.search(schema["pattern"], value):
            yield f"{at}: {value!r} does not match {schema['pattern']}"
        if len(value) < schema.get("minLength", 0):
            yield f"{at}: shorter than {schema['minLength']}"
        if schema.get("format") == "date-time":
            try:
                datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                yield f"{at}: {value!r} is not a date-time"
    if _TYPES["number"](value):
        if "minimum" in schema and value < schema["minimum"]:
            yield f"{at}: {value} < {schema['minimum']}"
        if "maximum" in schema and value > schema["maximum"]:
            yield f"{at}: {value} > {schema['maximum']}"


def check(value: object, schema: dict) -> None:
    """Assert ``value`` is valid, listing every violation."""
    found = list(errors(value, schema))
    assert not found, "\n".join(found)
