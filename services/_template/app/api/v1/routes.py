"""Replace this example with your squad's endpoints from contracts/api/<service>.yaml."""
from typing import Annotated

from fastapi import APIRouter, Depends

from app.core.config import Settings, get_settings
from app.core.db import get_conn
from app.core.security import require_role

router = APIRouter(tags=["example"])


@router.get("/example")
def example(user: Annotated[dict, Depends(require_role("operator"))],
            settings: Annotated[Settings, Depends(get_settings)],
            conn=Depends(get_conn)):
    feeders = conn.execute("SELECT count(*) AS n FROM feeders").fetchone()["n"]
    return {"hello": user["username"], "feeders": feeders, "model_version": settings.model_version}
