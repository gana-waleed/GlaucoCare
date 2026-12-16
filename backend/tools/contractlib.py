"""Read docs/api-contracts/openapi.yaml and check JSON values against its schemas.

Used by tools/check_contract.py (sample files) and by the tests (real API
responses). It needs only PyYAML. The validator covers the JSON Schema
keywords the contract uses: $ref, type, enum, required, properties,
additionalProperties:false, items, oneOf, minimum, maximum, minLength, format.
"""
import os
import re

import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
CONTRACT = os.path.abspath(os.path.join(ROOT, "..", "docs", "api-contracts"))   # the team repo keeps contracts under docs/
SPEC_PATH = os.path.join(CONTRACT, "openapi.yaml")
MOCKS = os.path.join(CONTRACT, "mocks")
METHODS = ("get", "post", "patch", "put", "delete")
KNOWN = {"$ref", "type", "enum", "required", "properties", "additionalProperties", "items", "oneOf",
         "minimum", "maximum", "minLength", "format", "description", "default"}
FORMATS = {
    "uuid": r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    "date-time": r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$",
    "date": r"^\d{4}-\d{2}-\d{2}$",
    "email": r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
    "uri": r"^https?://\S+$",
}
TYPES = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "null": lambda v: v is None,
}


def load():
    with open(SPEC_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def resolve(spec, ref):
    node = spec
    for part in ref.lstrip("#/").split("/"):
        node = node[part]
    return node


def validate(spec, value, schema, path="$"):
    """Return a list of 'path: problem' strings; empty when the value obeys the schema."""
    if "$ref" in schema:
        return validate(spec, value, resolve(spec, schema["$ref"]), path)
    if "oneOf" in schema:
        tries = [validate(spec, value, s, path) for s in schema["oneOf"]]
        passed = sum(1 for t in tries if not t)
        if passed != 1:
            return [f"{path}: matches {passed} of the oneOf branches; first branch says {tries[0][:1]}"]
        return []
    out = []
    t = schema.get("type")
    if t is not None:
        allowed = t if isinstance(t, list) else [t]
        if not any(TYPES[a](value) for a in allowed):
            return [f"{path}: expected {'/'.join(allowed)}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        out.append(f"{path}: {value!r} is not one of {schema['enum']}")
    if value is None:
        return out
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            out.append(f"{path}: shorter than {schema['minLength']} characters")
        pattern = FORMATS.get(schema.get("format", ""))
        if pattern and not re.match(pattern, value):
            out.append(f"{path}: {value!r} is not a valid {schema['format']}")
    if TYPES["number"](value):
        if "minimum" in schema and value < schema["minimum"]:
            out.append(f"{path}: below minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            out.append(f"{path}: above maximum {schema['maximum']}")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                out.append(f"{path}: missing required field '{key}'")
        for key, v in value.items():
            if key in props:
                out += validate(spec, v, props[key], f"{path}.{key}")
            elif schema.get("additionalProperties") is False:
                out.append(f"{path}: field '{key}' is not in the contract")
    if isinstance(value, list) and "items" in schema:
        for i, v in enumerate(value):
            out += validate(spec, v, schema["items"], f"{path}[{i}]")
    return out


def bodies(spec, node):
    """Yield (media type, body) for a request or response node, following a $ref."""
    if "$ref" in node:
        node = resolve(spec, node["$ref"])
    yield from node.get("content", {}).items()


def response_schema(spec, method, route, status):
    """The JSON schema the contract gives for one response, or None when it has no body.

    Raises KeyError when the contract does not list that route, method or status.
    """
    resp = spec["paths"][route][method.lower()]["responses"][str(status)]
    for kind, body in bodies(spec, resp):
        if kind == "application/json":
            return body["schema"]
    return None
