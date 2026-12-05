from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI

from app.api import health
from app.api.v1 import routes
from app.core.config import get_settings
from app.core.db import open_pool
from app.core.errors import register_error_handlers
from app.core.observability import add_cors, add_request_middleware, setup_logging


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.pool = open_pool(get_settings().database_url)  # once, not per request
    # Load the champion in the background so the first forecast and /model-info do not wait for MLflow.
    import threading
    threading.Thread(target=routes.champion, args=(get_settings(),), daemon=True).start()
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
