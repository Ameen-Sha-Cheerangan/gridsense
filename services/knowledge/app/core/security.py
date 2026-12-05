"""Token checking only. Tokens are issued by the platform service (POST /api/v1/auth/login)
and signed with the shared JWT_SECRET, so every service can verify them on its own."""
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import Settings, get_settings

_bearer = HTTPBearer(auto_error=False)


def current_user(
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    if creds is None:
        raise HTTPException(401, "missing bearer token", headers={"WWW-Authenticate": "Bearer"})
    try:
        claims = jwt.decode(creds.credentials, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(401, "invalid or expired token", headers={"WWW-Authenticate": "Bearer"})
    return {"username": claims["sub"], "role": claims["role"]}


def require_role(*allowed: str):
    """401 without a valid token, 403 when the role is not allowed. Admin passes everywhere."""

    def check(user: Annotated[dict, Depends(current_user)]) -> dict:
        if user["role"] != "admin" and user["role"] not in allowed:
            raise HTTPException(403, f"role '{user['role']}' may not do this")
        return user

    return check
