"""FastAPI dependencies: database session and the authenticated caller."""

from __future__ import annotations

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.auth.service import AuthContext, resolve_token
from app.commerce.errors import CommerceError
from app.config import get_settings
from app.db import get_db

REST_TOKEN_KINDS = ("session", "personal", "eval")


def bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip() or None
    return None


def optional_auth(request: Request, db: Session = Depends(get_db)) -> AuthContext | None:
    """The browser sends the session cookie; scripts (the eval runner) may send a bearer token."""
    token = request.cookies.get(get_settings().session_cookie_name)
    if token:
        ctx = resolve_token(db, token, ("session",))
        if ctx:
            return ctx
    return resolve_token(db, bearer_token(request), REST_TOKEN_KINDS)


def require_auth(ctx: AuthContext | None = Depends(optional_auth)) -> AuthContext:
    if ctx is None:
        raise CommerceError("UNAUTHENTICATED", "Please sign in.", http_status=401)
    return ctx
