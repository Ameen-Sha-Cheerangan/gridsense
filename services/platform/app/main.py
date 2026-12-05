from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI

from app.api import health
from app.api.v1 import auth, platform
from app.core.config import get_settings
from app.core.db import open_pool
from app.core.errors import register_error_handlers
from app.core.observability import add_cors, add_request_middleware, setup_logging


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.pool = open_pool(get_settings().database_url)  # once, not per request
    yield
    app.state.pool.close()


def create_app() -> FastAPI:
    setup_logging()
    settings = get_settings()
    app = FastAPI(title="GridSense Platform Service", version=settings.service_version, lifespan=lifespan)
    register_error_handlers(app)
    add_request_middleware(app)
    add_cors(app)
    v1 = APIRouter(prefix="/api/v1")
    v1.include_router(auth.router)
    v1.include_router(platform.router)
    app.include_router(v1)
    app.include_router(health.router)
    return app


app = create_app()
