from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from app.core.config import Settings, get_settings
from app.core.security import authenticate, current_user, issue_token
from app.schemas.platform import Login, Token, User

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=Token)
def login(body: Login, settings: Annotated[Settings, Depends(get_settings)]) -> Token:
    role = authenticate(body.username, body.password, settings)
    if role is None:
        raise HTTPException(401, "wrong username or password")
    token, ttl = issue_token(body.username, role, settings)
    return Token(access_token=token, expires_in=ttl)


@router.get("/me", response_model=User)
def me(user: Annotated[dict, Depends(current_user)]) -> User:
    return User(**user)
