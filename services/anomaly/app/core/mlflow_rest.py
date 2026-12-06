"""Minimal MLflow client over its REST API (no mlflow package: it is large and the image stays small).

Covers what the model lifecycle (brief Figure 6) needs: experiments, runs, params, metrics, one JSON
artifact, registered models, versions and aliases (champion / challenger).
"""
import json
import time

import httpx


class MlflowRest:
    def __init__(self, base_url: str, timeout: float = 10.0):
        self.base = base_url.rstrip("/")
        self.http = httpx.Client(timeout=timeout)

    def _post(self, path: str, body: dict) -> dict:
        r = self.http.post(f"{self.base}/api/2.0/mlflow/{path}", json=body)
        r.raise_for_status()
        return r.json() if r.content else {}

    def _get(self, path: str, params: dict) -> dict:
        r = self.http.get(f"{self.base}/api/2.0/mlflow/{path}", params=params)
        r.raise_for_status()
        return r.json()

    # ---- tracking ----
    def experiment_id(self, name: str) -> str:
        try:
            return self._get("experiments/get-by-name", {"experiment_name": name})["experiment"]["experiment_id"]
        except httpx.HTTPStatusError:
            return self._post("experiments/create", {"name": name})["experiment_id"]

    def start_run(self, experiment: str, run_name: str, tags: dict | None = None) -> dict:
        body = {"experiment_id": self.experiment_id(experiment), "run_name": run_name,
                "start_time": int(time.time() * 1000),
                "tags": [{"key": k, "value": str(v)} for k, v in (tags or {}).items()]}
        return self._post("runs/create", body)["run"]["info"]

    def log(self, run_id: str, params: dict | None = None, metrics: dict | None = None, tags: dict | None = None):
        now = int(time.time() * 1000)
        self._post("runs/log-batch", {
            "run_id": run_id,
            "params": [{"key": k, "value": str(v)[:6000]} for k, v in (params or {}).items()],
            "metrics": [{"key": k, "value": float(v), "timestamp": now, "step": 0}
                        for k, v in (metrics or {}).items() if v is not None],
            "tags": [{"key": k, "value": str(v)} for k, v in (tags or {}).items()]})

    def log_artifact_bytes(self, run_info: dict, path: str, data: bytes,
                           content_type: str = "application/octet-stream") -> str:
        """Upload through the tracking server's artifact proxy (--serve-artifacts). Returns the artifact folder's URI
        (the model version's source)."""
        uri = run_info["artifact_uri"]                          # mlflow-artifacts:/<exp>/<run>/artifacts
        rel = uri.split("mlflow-artifacts:/", 1)[1].lstrip("/") + "/" + path
        r = self.http.put(f"{self.base}/api/2.0/mlflow-artifacts/artifacts/{rel}", content=data,
                          headers={"Content-Type": content_type}, timeout=120.0)
        r.raise_for_status()
        return f"{uri}/{path.rsplit('/', 1)[0]}" if "/" in path else uri

    def log_json_artifact(self, run_info: dict, path: str, obj) -> str:
        return self.log_artifact_bytes(run_info, path, json.dumps(obj, default=str).encode(), "application/json")

    def read_artifact_bytes(self, artifact_uri: str, path: str) -> bytes:
        rel = artifact_uri.split("mlflow-artifacts:/", 1)[1].lstrip("/") + "/" + path
        r = self.http.get(f"{self.base}/api/2.0/mlflow-artifacts/artifacts/{rel}", timeout=120.0)
        r.raise_for_status()
        return r.content

    def read_json_artifact(self, artifact_uri: str, path: str):
        return json.loads(self.read_artifact_bytes(artifact_uri, path))

    def end_run(self, run_id: str, status: str = "FINISHED"):
        self._post("runs/update", {"run_id": run_id, "status": status, "end_time": int(time.time() * 1000)})

    def get_run(self, run_id: str) -> dict:
        return self._get("runs/get", {"run_id": run_id})["run"]

    # ---- registry ----
    def register(self, name: str, source: str, run_id: str, tags: dict | None = None) -> str:
        try:
            self._post("registered-models/create", {"name": name})
        except httpx.HTTPStatusError:
            pass                                                # already exists
        mv = self._post("model-versions/create", {
            "name": name, "source": source, "run_id": run_id,
            "tags": [{"key": k, "value": str(v)} for k, v in (tags or {}).items()]})["model_version"]
        return mv["version"]

    def aliases(self, name: str) -> dict:
        try:
            rm = self._get("registered-models/get", {"name": name})["registered_model"]
        except httpx.HTTPStatusError:
            return {}
        return {a["alias"]: a["version"] for a in rm.get("aliases", [])}

    def set_alias(self, name: str, alias: str, version: str):
        self._post("registered-models/alias", {"name": name, "alias": alias, "version": str(version)})

    def version(self, name: str, version: str) -> dict:
        return self._get("model-versions/get", {"name": name, "version": str(version)})["model_version"]

    def set_model_tag(self, name: str, key: str, value: str):
        self._post("registered-models/set-tag", {"name": name, "key": key, "value": value})

    def model_tags(self, name: str) -> dict:
        rm = self._get("registered-models/get", {"name": name})["registered_model"]
        return {t["key"]: t["value"] for t in rm.get("tags", [])}

    def delete_alias(self, name: str, alias: str):
        r = self.http.request("DELETE", f"{self.base}/api/2.0/mlflow/registered-models/alias",   # MLflow 3 wants a JSON body
                              json={"name": name, "alias": alias})
        if r.status_code not in (200, 404):
            r.raise_for_status()


def register_with_alias(ml: MlflowRest, name: str, run_info: dict, source: str) -> tuple[str, str]:
    """First version becomes champion; later ones become challenger and wait for the model gate."""
    version = ml.register(name, source, run_info["run_id"])
    alias = "challenger" if "champion" in ml.aliases(name) else "champion"
    ml.set_alias(name, alias, version)
    return version, alias


def lineage(conn) -> dict:
    """What a model was trained from (brief Figure 6 gate: training run, data version and code commit recorded):
    the image's commit and the newest successful pipeline load."""
    import os
    row = conn.execute("SELECT run_id FROM pipeline_runs WHERE status = 'success' "
                       "ORDER BY finished DESC NULLS LAST LIMIT 1").fetchone()
    data_version = (row["run_id"] if isinstance(row, dict) else row[0]) if row else "none"
    return {"git_sha": os.environ.get("GIT_SHA", "dev"), "data_version": data_version}
