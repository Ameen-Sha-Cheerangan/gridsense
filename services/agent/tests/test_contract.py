"""Contract test (brief Figure 7): every path, method and query parameter in contracts/api/<service>.yaml
must exist in this service's own OpenAPI. Services may add endpoints; they may not drop or rename one."""
import re
from pathlib import Path

import pytest
import yaml

from app.main import app

HERE = Path(__file__).resolve()
CONTRACT = HERE.parents[3] / "contracts" / "api" / f"{HERE.parents[1].name}.yaml"   # services/<name>/tests
METHODS = {"get", "post", "put", "patch", "delete"}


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


@pytest.mark.skipif(not CONTRACT.exists(), reason="no contract for this service")
def test_service_implements_its_contract():
    promised = operations(yaml.safe_load(CONTRACT.read_text(encoding="utf-8")))
    served = operations(app.openapi())
    missing = [f"{m.upper()} {p}" for (p, m) in promised if (p, m) not in served]
    assert not missing, f"endpoints in {CONTRACT.name} but not served: {missing}"
    params = {f"{m.upper()} {p}": sorted(q - served[(p, m)]) for (p, m), q in promised.items() if q - served[(p, m)]}
    assert not params, f"query parameters in the contract but not accepted: {params}"
