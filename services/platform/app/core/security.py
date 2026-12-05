"""JWT issuing and checking. Other services copy require_role() and verify tokens with the same JWT_SECRET."""
import hmac
from datetime import datetime, timedelta, timezone
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import Settings, get_settings

ROLES = ("operator", "engineer", "planner", "admin")
_bearer = HTTPBearer(auto_error=False)


def authenticate(username: str, password: str, settings: Settings) -> str | None:
    """Return the user's role if the credentials are valid."""
    role = settings.users().get(username)
    if role and hmac.compare_digest(password.encode(), settings.demo_password.encode()):
        return role
    return None


def issue_token(username: str, role: str, settings: Settings) -> tuple[str, int]:
    ttl = settings.jwt_ttl_minutes * 60
    now = datetime.now(timezone.utc)
    claims = {"sub": username, "role": role, "iat": now, "exp": now + timedelta(seconds=ttl)}
    return jwt.encode(claims, settings.jwt_secret, algorithm="HS256"), ttl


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
    """Dependency factory: 401 without a valid token, 403 when the role is not allowed. Admin passes everywhere."""

    def check(user: Annotated[dict, Depends(current_user)]) -> dict:
        if user["role"] != "admin" and user["role"] not in allowed:
            raise HTTPException(403, f"role '{user['role']}' may not do this")
        return user

    return check
