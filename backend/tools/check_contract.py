"""Check that docs/api-contracts/openapi.yaml is consistent and that every sample file obeys it.

    python tools/check_contract.py

Exit code 0 means no problems. The validator itself is in contractlib.py.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from contractlib import KNOWN, METHODS, MOCKS, bodies, load, resolve, validate  # noqa: E402

spec = load()
problems = []

# Sample files that no operation points at, and the schema each must obey.
EXTRA = {
    "me_patient.json": "User",
    "me_patient_unlinked.json": "User",
    "analysis_processing.json": "Analysis",
    "analysis_completed_ungradable.json": "Analysis",
    "analysis_completed_abstained.json": "Analysis",
    "analysis_failed.json": "Analysis",
    "report_changes_requested.json": "Report",
    "req_report_decision_changes.json": "ReportDecision",
    "error_report_incomplete.json": "Error",
    "error_already_linked.json": "Error",
    "error_report_changed.json": "Error",
    "error_password_change_required.json": "Error",
    "error_request_too_large.json": "Error",
}


def walk(node, where):
    """Visit every dict in the spec and check that each $ref target exists."""
    if isinstance(node, dict):
        if "$ref" in node:
            try:
                resolve(spec, node["$ref"])
            except (KeyError, TypeError):
                problems.append(f"{where}: $ref {node['$ref']} points nowhere")
        for k, v in node.items():
            walk(v, f"{where}/{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            walk(v, f"{where}[{i}]")


def check_keywords(schema, where):
    if not isinstance(schema, dict):
        return
    for k in schema:
        if k not in KNOWN:
            problems.append(f"{where}: keyword '{k}' is not handled by this checker")
    for k, v in schema.get("properties", {}).items():
        check_keywords(v, f"{where}.{k}")
    check_keywords(schema.get("items"), f"{where}[]")
    for i, s in enumerate(schema.get("oneOf", [])):
        check_keywords(s, f"{where}|{i}")
    for key in schema.get("required", []):
        if key not in schema.get("properties", {}):
            problems.append(f"{where}: required field '{key}' has no definition")


def check_sample(mock, schema, where):
    file = os.path.join(MOCKS, mock)
    if not os.path.exists(file):
        problems.append(f"{where}: sample file {mock} does not exist")
        return 0
    with open(file, encoding="utf-8") as f:
        value = json.load(f)
    problems.extend(f"{mock} ({where}) {p}" for p in validate(spec, value, schema))
    return 1


walk(spec, "#")
for name, schema in spec["components"]["schemas"].items():
    check_keywords(schema, name)

seen, used, checked, operations = {}, set(), 0, 0
for route, item in spec["paths"].items():
    names = set()
    for p in item.get("parameters", []):
        names.add(resolve(spec, p["$ref"])["name"] if "$ref" in p else p["name"])
    for need in re.findall(r"\{(\w+)\}", route):
        if need not in names:
            problems.append(f"{route}: path parameter '{need}' is not declared")
    for method in METHODS:
        op = item.get(method)
        if not op:
            continue
        operations += 1
        label = f"{method.upper()} {route}"
        oid = op.get("operationId")
        if not oid or oid in seen:
            problems.append(f"{label}: operationId missing or repeated ({oid})")
        seen[oid] = label
        if not op.get("tags"):
            problems.append(f"{label}: no tag")
        nodes = [(op.get("requestBody", {}), f"{label} request")]
        nodes += [(resp, f"{label} {code}") for code, resp in op["responses"].items()]
        for node, where in nodes:
            for kind, body in bodies(spec, node):
                if "x-mock" in body:
                    used.add(body["x-mock"])
                    checked += check_sample(body["x-mock"], body["schema"], where)
                elif kind == "application/json":
                    problems.append(f"{where}: JSON body has no x-mock sample")

for mock, name in EXTRA.items():
    used.add(mock)
    checked += check_sample(mock, {"$ref": f"#/components/schemas/{name}"}, name)

for file in sorted(os.listdir(MOCKS)):
    if file.endswith(".json") and file not in used:
        problems.append(f"sample file {file} is not checked against any schema")

problems = list(dict.fromkeys(problems))
print(f"contract {spec['info']['version']}: {operations} operations, {len(spec['components']['schemas'])} schemas, "
      f"{checked} sample checks over {len(used)} files")
if problems:
    print(f"{len(problems)} PROBLEMS")
    for p in problems:
        print(" -", p)
    sys.exit(1)
print("OK: no problems found")
