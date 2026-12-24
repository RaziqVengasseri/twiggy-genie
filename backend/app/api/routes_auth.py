"""Accounts, profile, personal MCP tokens and the evaluator token contract."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.api.deps import optional_auth, require_auth
from app.api.schemas import (
    EvalTokenIn,
    EvalTokenOut,
    LoginIn,
    ProfileIn,
    ProfileOut,
    RegisterIn,
    TokenCreateIn,
    TokenOut,
    UserOut,
)
from app.auth import service
from app.auth.service import AuthContext, ProfileData
from app.commerce.errors import CommerceError
from app.commerce.rules import unverifiable_allergens
from app.config import get_settings
from app.db import session_scope
from app.models import Profile, User
from app.ratelimit import check_rate_limit, client_key
from app.timeutil import iso

router = APIRouter()


def _profile_out(profile: Profile | None) -> ProfileOut | None:
    if profile is None:
        return None
    return ProfileOut(
        city=profile.city,
        address_line=profile.address_line,
        lat=profile.lat,
        lng=profile.lng,
        location_is_approximate=profile.location_is_approximate,
        diet=profile.diet,
        allergens=list(profile.allergens or []),
        unverifiable_allergens=unverifiable_allergens(list(profile.allergens or [])),
        default_budget=profile.default_budget,
    )


def _user_out(db: Session, user_id: str) -> UserOut:
    user = db.get(User, user_id)
    assert user is not None
    return UserOut(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        kind=user.kind,
        profile=_profile_out(db.get(Profile, user.id)),
    )


def _set_session_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        settings.session_cookie_name,
        token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )


def _profile_data(body: ProfileIn) -> ProfileData:
    return ProfileData(
        city=body.city,
        diet=body.diet,
        allergens=body.allergens,
        default_budget=body.default_budget,
        address_line=body.address_line,
        lat=body.lat,
        lng=body.lng,
    )


@router.post("/api/auth/register", response_model=UserOut, status_code=201)
def register(body: RegisterIn, request: Request, response: Response) -> UserOut:
    with session_scope() as db:
        check_rate_limit(db, "auth", client_key(request), get_settings().rate_limit_auth_per_minute)
        user = service.register_user(
            db, email=body.email, password=body.password, display_name=body.display_name, profile=_profile_data(body)
        )
        token = service.issue_token(
            db, user.id, "session", label="browser", ttl=timedelta(hours=get_settings().session_ttl_hours)
        )
        _set_session_cookie(response, token)
        return _user_out(db, user.id)


@router.post("/api/auth/login", response_model=UserOut)
def login(body: LoginIn, request: Request, response: Response) -> UserOut:
    with session_scope() as db:
        check_rate_limit(db, "auth", client_key(request), get_settings().rate_limit_auth_per_minute)
        user = service.authenticate(db, body.email, body.password)
        if user is None:
            raise CommerceError("INVALID_CREDENTIALS", "Email or password is incorrect.", http_status=401)
        token = service.issue_token(
            db, user.id, "session", label="browser", ttl=timedelta(hours=get_settings().session_ttl_hours)
        )
        _set_session_cookie(response, token)
        return _user_out(db, user.id)


@router.post("/api/auth/logout", status_code=204)
def logout(request: Request, response: Response) -> Response:
    with session_scope() as db:
        settings = get_settings()
        token = request.cookies.get(settings.session_cookie_name)
        if token:
            service.revoke_token_by_value(db, token)
        response.delete_cookie(settings.session_cookie_name, path="/")
        response.status_code = 204
        return response


@router.get("/api/auth/me", response_model=UserOut)
def me(ctx: AuthContext = Depends(require_auth)) -> UserOut:
    with session_scope() as db:
        return _user_out(db, ctx.user_id)


@router.get("/api/auth/status")
def auth_status(ctx: AuthContext | None = Depends(optional_auth)) -> dict:
    return {"authenticated": ctx is not None}


@router.put("/api/profile", response_model=UserOut)
def update_profile(body: ProfileIn, ctx: AuthContext = Depends(require_auth)) -> UserOut:
    with session_scope() as db:
        service.update_profile(db, ctx.user_id, _profile_data(body))
        return _user_out(db, ctx.user_id)


# --------------------------------------------------------------------------- personal MCP tokens


@router.get("/api/tokens", response_model=list[TokenOut])
def list_tokens(ctx: AuthContext = Depends(require_auth)) -> list[TokenOut]:
    with session_scope() as db:
        return [
            TokenOut(
                id=t.id,
                label=t.label,
                created_at=iso(t.created_at),
                last_used_at=iso(t.last_used_at),
                revoked_at=iso(t.revoked_at),
            )
            for t in service.list_personal_tokens(db, ctx.user_id)
        ]


@router.post("/api/tokens", response_model=TokenOut, status_code=201)
def create_token(body: TokenCreateIn, ctx: AuthContext = Depends(require_auth)) -> TokenOut:
    if ctx.token_kind != "session":
        raise CommerceError("FORBIDDEN", "Personal tokens can only be created from a signed-in browser.", http_status=403)
    with session_scope() as db:
        token = service.issue_token(db, ctx.user_id, "personal", label=body.label)
        created = service.list_personal_tokens(db, ctx.user_id)[0]
        return TokenOut(id=created.id, label=created.label, created_at=iso(created.created_at), last_used_at=None,
                        revoked_at=None, token=token)


@router.delete("/api/tokens/{token_id}", status_code=204)
def revoke_token(token_id: str, ctx: AuthContext = Depends(require_auth)) -> Response:
    with session_scope() as db:
        if not service.revoke_personal_token(db, ctx.user_id, token_id):
            raise CommerceError("TOKEN_NOT_FOUND", "No such active token.", http_status=404)
        return Response(status_code=204)


# --------------------------------------------------------------------------- evaluator contract


@router.post("/api/eval/token", response_model=EvalTokenOut)
def eval_token(body: EvalTokenIn, request: Request) -> EvalTokenOut:
    """Contract: create a fresh user with this profile and return {"token": "..."} for /mcp."""
    with session_scope() as db:
        check_rate_limit(db, "eval_token", client_key(request), get_settings().rate_limit_eval_token_per_minute)
        token = service.create_eval_user(
            db, diet=body.diet, allergens=body.allergens, city=body.city, budget=body.budget
        )
        return EvalTokenOut(token=token)
