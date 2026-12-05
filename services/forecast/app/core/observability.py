"""Request IDs, structured JSON logs and a minimal metrics counter."""
import json
import logging
import time
import uuid
from collections import Counter

from fastapi import FastAPI, Request

METRICS: Counter = Counter()
LATENCY_MS: Counter = Counter()


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {"ts": self.formatTime(record), "level": record.levelname, "logger": record.name, "msg": record.getMessage()}
        for k in ("request_id", "path", "status", "ms"):
            if hasattr(record, k):
                out[k] = getattr(record, k)
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out)


def setup_logging() -> None:
    h = logging.StreamHandler()
    h.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[h], force=True)


def add_request_middleware(app: FastAPI) -> None:
    log = logging.getLogger("access")

    @app.middleware("http")
    async def request_id(request: Request, call_next):
        rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        request.state.request_id = rid
        t0 = time.perf_counter()
        response = await call_next(request)
        ms = round((time.perf_counter() - t0) * 1000, 1)
        response.headers["X-Request-ID"] = rid
        route = request.scope.get("route")
        path = getattr(route, "path", request.url.path)
        METRICS[(request.method, path, response.status_code)] += 1
        LATENCY_MS[(request.method, path)] += ms
        log.info("request", extra={"request_id": rid, "path": path, "status": response.status_code, "ms": ms})
        return response


def render_metrics(service: str, version: str) -> str:
    """Prometheus text format, without the client library."""
    lines = ["# TYPE http_requests_total counter"]
    for (method, path, status), n in sorted(METRICS.items()):
        lines.append(f'http_requests_total{{service="{service}",method="{method}",path="{path}",status="{status}"}} {n}')
    lines.append("# TYPE http_request_ms_sum counter")
    for (method, path), ms in sorted(LATENCY_MS.items()):
        lines.append(f'http_request_ms_sum{{service="{service}",method="{method}",path="{path}"}} {ms}')
    lines.append(f'service_info{{service="{service}",version="{version}"}} 1')
    return "\n".join(lines) + "\n"


def add_cors(app: FastAPI) -> None:
    """CORS (brief Figure 4, middleware). In the stack the console is served through the same gateway, so the
    browser makes same-origin calls and needs none; CORS_ORIGINS lists extra origins such as the Vite dev server."""
    import os

    from fastapi.middleware.cors import CORSMiddleware

    origins = [o.strip() for o in os.environ.get("CORS_ORIGINS", "http://localhost:5173").split(",") if o.strip()]
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=False,
                       allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
                       expose_headers=["X-Request-ID"])
