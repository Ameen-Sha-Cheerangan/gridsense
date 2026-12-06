from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI

from app.api import health
from app.api.v1 import routes
from app.core.config import get_settings
from app.core.db import open_pool
from app.core.errors import register_error_handlers
from app.core.llm import from_settings
from app.core.observability import add_cors, add_request_middleware, setup_logging
from app.core.ratelimit import RateLimiter


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    app.state.pool = open_pool(settings.database_url)  # once, not per request
    # One language-model client for the process, so a cooldown after a 429 or timeouts holds across requests.
    # With no key it is not configured and triage uses the rules (decision record 0013).
    app.state.llm = from_settings(settings)
    # Per-user counts for the rate limits (decision record 0015), kept for the life of the process.
    app.state.limits = {"triage": RateLimiter(settings.rate_limit_triage_per_min),
                        "approve": RateLimiter(settings.rate_limit_approve_per_min)}
    yield
    app.state.pool.close()


def create_app() -> FastAPI:
    setup_logging()
    settings = get_settings()
    app = FastAPI(title=f"GridSense {settings.service_name} service", version=settings.service_version,
                  lifespan=lifespan)
    register_error_handlers(app)
    add_request_middleware(app)
    add_cors(app)
    v1 = APIRouter(prefix="/api/v1")
    v1.include_router(routes.router)
    app.include_router(v1)
    app.include_router(health.router)
    return app


app = create_app()
