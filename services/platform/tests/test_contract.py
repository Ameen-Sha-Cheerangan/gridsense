"""Contract test (brief Figure 7, pass gate 5) against contracts/api/<service>.yaml.

1. Every path, method and query parameter in the contract is served. Services may add endpoints, never drop or
   rename one.
2. Every operation in the contract has at least one example, and every JSON example matches its own schema.
3. Response bodies match the contract: each main success response (called through the fake database) and the
   error envelope {code, message, request_id}. Every property the contract lists must be present and of the stated
   type; extra properties are allowed (changes are additive). So renaming or dropping a response field fails here.

This file is the same in every service. The calls that produce each response are in tests/contract_calls.py.
"""
import re
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from app.main import app
from tests.contract_calls import CALLS, ERRORS, PUBLIC

HERE = Path(__file__).resolve()
CONTRACT = HERE.parents[3] / "contracts" / "api" / f"{HERE.parents[1].name}.yaml"   # services/<name>/tests
SPEC = yaml.safe_load(CONTRACT.read_text(encoding="utf-8")) if CONTRACT.exists() else {}
METHODS = {"get", "post", "put", "patch", "delete"}
pytestmark = pytest.mark.skipif(not SPEC, reason="no contract for this service")


def norm(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "{}", path)          # parameter names may differ, positions may not


def operations(spec: dict) -> dict:
    out = {}
    for path, item in spec.get("paths", {}).items():
        for method, op in item.items():
            if method in METHODS:
                params = {p["name"] for p in op.get("parameters", []) + item.get("parameters", [])
                          if isinstance(p, dict) and p.get("in") == "query"}
                out[(norm(path), method)] = params
    return out


def api_operations() -> list[tuple[str, str]]:
    """(method, path) of every /api/ operation in the contract."""
    return sorted((m, p) for p, item in SPEC.get("paths", {}).items() for m in item
                  if m in METHODS and p.startswith("/api/"))


def resolve(schema: dict) -> dict:
    while "$ref" in schema:
        node = SPEC
        for part in schema["$ref"].lstrip("#/").split("/"):
            node = node[part]
        schema = node
    return schema


TYPES = {"object": lambda v: isinstance(v, dict), "array": lambda v: isinstance(v, list),
         "string": lambda v: isinstance(v, str), "boolean": lambda v: isinstance(v, bool),
         "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
         "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)}


def mismatches(value, schema: dict, where: str = "body") -> list[str]:
    """Differences between a JSON value and an OpenAPI 3.0 schema. Every listed property must be present."""
    schema = resolve(schema)
    if value is None:
        return [] if schema.get("nullable") else [f"{where} is null, which the contract does not allow"]
    kind = schema.get("type")
    if kind and not TYPES[kind](value):
        return [f"{where} should be {kind}, got {type(value).__name__} {value!r:.60}"]
    out = []
    if "enum" in schema and value not in schema["enum"]:
        out.append(f"{where} is {value!r}, not one of {schema['enum']}")
    if schema.get("format") == "date-time" and isinstance(value, str):
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            out.append(f"{where} is not a date-time: {value!r}")
    if isinstance(value, dict):
        for name, sub in schema.get("properties", {}).items():
            if name in value:
                out += mismatches(value[name], sub, f"{where}.{name}")
            else:
                out.append(f"{where}.{name} is missing (renamed or dropped?)")
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            out += mismatches(item, schema["items"], f"{where}[{i}]")
    return out


def empty_lists(value, schema: dict, where: str = "body") -> list[str]:
    """Lists of objects that came back empty: their item schema was never checked, so the call must fill them."""
    schema = resolve(schema)
    if isinstance(value, list) and "items" in schema:
        if not value and resolve(schema["items"]).get("properties"):
            return [where]
        return [w for i, v in enumerate(value) for w in empty_lists(v, schema["items"], f"{where}[{i}]")]
    if isinstance(value, dict):
        return [w for k, sub in schema.get("properties", {}).items() if k in value
                for w in empty_lists(value[k], sub, f"{where}.{k}")]
    return []


def success_schema(method: str, path: str) -> tuple[list[str], dict | None]:
    """The 2xx status codes the contract lists for an operation, and the JSON schema of the first one."""
    responses = SPEC["paths"][path][method]["responses"]
    codes = sorted(str(c) for c in responses if str(c).startswith("2"))
    media = responses[codes[0]].get("content", {}).get("application/json", {}) if codes else {}
    return codes, media.get("schema")


def assert_envelope(r, status: int):
    assert r.status_code == status, f"expected {status}, got {r.status_code}: {r.text[:300]}"
    problems = mismatches(r.json(), SPEC["components"]["schemas"]["Error"])
    assert not problems, f"error body does not match the envelope in {CONTRACT.name}: {problems}"
    assert r.json()["request_id"] == r.headers["X-Request-ID"], "request_id must be the request's id"


def test_service_implements_its_contract():
    promised = operations(SPEC)
    served = operations(app.openapi())
    missing = [f"{m.upper()} {p}" for (p, m) in promised if (p, m) not in served]
    assert not missing, f"endpoints in {CONTRACT.name} but not served: {missing}"
    params = {f"{m.upper()} {p}": sorted(q - served[(p, m)]) for (p, m), q in promised.items() if q - served[(p, m)]}
    assert not params, f"query parameters in the contract but not accepted: {params}"


def test_every_operation_has_an_example_that_matches_its_schema():
    no_example, wrong = [], []
    for path, item in SPEC["paths"].items():
        for method, op in item.items():
            if method not in METHODS:
                continue
            media = [m for r in op["responses"].values() for m in (r.get("content") or {}).values()]
            media += list(op.get("requestBody", {}).get("content", {}).values())
            if not any("example" in m or "examples" in m for m in media):
                no_example.append(f"{method.upper()} {path}")
            for m in media:
                examples = [m["example"]] if "example" in m else [e["value"] for e in m.get("examples", {}).values()]
                for ex in examples:
                    if "schema" in m:
                        wrong += [f"{method.upper()} {path}: {p}" for p in mismatches(ex, m["schema"], "example")]
    assert not no_example, f"operations without an example in {CONTRACT.name}: {no_example}"
    assert not wrong, "examples that do not match their schema:\n" + "\n".join(wrong)


def test_error_schema_is_the_shared_envelope():
    error = SPEC["components"]["schemas"]["Error"]
    assert set(error["required"]) == {"code", "message", "request_id"}
    assert "example" in error and not mismatches(error["example"], error)


def test_every_success_response_is_checked():
    """Each /api/ operation with a JSON success body has a call in contract_calls.py."""
    with_body = {op for op in api_operations() if success_schema(*op)[1]}
    assert with_body == set(CALLS), f"add or remove calls in contract_calls.py: {sorted(with_body ^ set(CALLS))}"


@pytest.mark.parametrize("method,path", sorted(CALLS))
def test_success_body_matches_contract(request, method, path):
    calls = CALLS[(method, path)]                  # one call, or a list when an operation has several kinds of body
    codes, schema = success_schema(method, path)
    never_filled = None
    for call in calls if isinstance(calls, list) else [calls]:
        r = call(request)
        assert str(r.status_code) in codes, f"{method.upper()} {path} answered {r.status_code}: {r.text[:300]}"
        problems = mismatches(r.json(), schema)
        assert not problems, f"{method.upper()} {path} does not match {CONTRACT.name}:\n" + "\n".join(problems)
        empty = set(empty_lists(r.json(), schema))
        never_filled = empty if never_filled is None else never_filled & empty
    assert not never_filled, f"{method.upper()} {path}: no call filled these lists, so their items were never checked: {sorted(never_filled)}"


@pytest.mark.parametrize("method,path", api_operations())
def test_no_token_gives_the_error_envelope(client, method, path):
    url = re.sub(r"\{[^}]+\}", "X1", path)
    r = client.request(method.upper(), url, **({"json": {}} if method != "get" else {}))
    assert_envelope(r, 422 if path in PUBLIC else 401)    # a public route rejects the empty body instead


@pytest.mark.parametrize("case", sorted(ERRORS))
def test_error_body_is_the_envelope(request, case):
    status, call = ERRORS[case]
    assert_envelope(call(request), status)
