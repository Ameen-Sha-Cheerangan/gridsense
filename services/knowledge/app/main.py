from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI

from app.api import health
from app.api.v1 import routes
from app.core.config import get_settings
from app.core.db import open_pool
from app.core.errors import register_error_handlers
from app.core.llm import from_settings
from app.core.observability import add_cors, add_request_middleware, setup_logging
from app.rag.grounded import GroundedGenerator
from app.rag.library import Library
from app.repositories import documents as repo


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    app.state.pool = pool = open_pool(settings.database_url)  # once, not per request

    def fetch_uploads():
        with pool.connection(timeout=5) as conn:
            return repo.uploads(conn)

    # The index is built here, once, in the background: /ready says when it is complete (app/rag/library.py).
    app.state.library = Library(version=settings.model_version)
    app.state.library.start(settings.docs_dir, fetch_uploads)
    # Grounded answers with a language model; with no key every call is "provider down" and answers quote passages.
    app.state.generator = GroundedGenerator(from_settings(settings))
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
