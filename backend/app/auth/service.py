"""Identity service: accounts, profiles and every kind of token.

Token kinds:
- session  : browser login, sent as an httpOnly cookie.
- personal : created on the "Connect an assistant" page, for Claude Desktop / Cursor / Inspector.
- eval     : created by POST /api/eval/token for automated tests; the user is brand new.
- agent    : short-lived token Genie uses to call /mcp on behalf of the signed-in user.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.security import UNKNOWN_USER_HASH, hash_password, hash_token, needs_new_hash, new_token, verify_password
from app.commerce.errors import CommerceError
from app.commerce.geo import canonical_city, city_centre
from app.commerce.rules import normalize_allergens, normalize_diet
from app.config import get_settings
from app.models import AuthToken, OrderConfirmation, Profile, User
from app.timeutil import utcnow


@dataclass(frozen=True)
class AuthContext:
    user_id: str
    token_kind: str
    token_id: str


@dataclass
class ProfileData:
    city: str
    diet: str
    allergens: list[str]
    default_budget: int | None
    address_line: str = ""
    lat: float | None = None
    lng: float | None = None


# --------------------------------------------------------------------------- profiles


def build_profile_values(session: Session, data: ProfileData) -> dict:
    """Validate and normalise profile input. Raises CommerceError(INVALID_PROFILE) on bad input."""
    city = canonical_city(session, data.city)
    if city is None:
        raise CommerceError("INVALID_PROFILE", f"Twiggy does not deliver in '{data.city}'.", {"field": "city"})
    diet = normalize_diet(data.diet)
    if diet is None:
        raise CommerceError(
            "INVALID_PROFILE", "diet must be one of veg, eggetarian, nonveg, jain", {"field": "diet"}
        )
    if data.default_budget is not None and data.default_budget <= 0:
        raise CommerceError("INVALID_PROFILE", "default budget must be positive", {"field": "default_budget"})
    approximate = data.lat is None or data.lng is None
    if approximate:
        centre = city_centre(session, city)
        assert centre is not None
        lat, lng = centre
    else:
        lat, lng = float(data.lat), float(data.lng)  # type: ignore[arg-type]
    return dict(
        city=city,
        diet=diet,
        allergens=normalize_allergens(data.allergens),
        default_budget=data.default_budget,
        address_line=data.address_line.strip() or f"{city} (city centre)",
        lat=lat,
        lng=lng,
        location_is_approximate=approximate,
    )


def update_profile(session: Session, user_id: str, data: ProfileData) -> Profile:
    values = build_profile_values(session, data)
    profile = session.get(Profile, user_id)
    if profile is None:
        profile = Profile(user_id=user_id, **values)
        session.add(profile)
    else:
        for key, value in values.items():
            setattr(profile, key, value)
    # Address, diet and allergens are bound into previews, so outstanding previews become invalid.
    invalidate_open_confirmations(session, user_id)
    session.flush()
    return profile


def invalidate_open_confirmations(session: Session, user_id: str) -> None:
    session.execute(
        update(OrderConfirmation)
        .where(
            OrderConfirmation.user_id == user_id,
            OrderConfirmation.used_at.is_(None),
            OrderConfirmation.invalidated_at.is_(None),
        )
        .values(invalidated_at=utcnow())
    )


# --------------------------------------------------------------------------- accounts


def register_user(session: Session, *, email: str, password: str, display_name: str, profile: ProfileData) -> User:
    email = email.strip().lower()
    if session.scalar(select(User.id).where(User.email == email)):
        raise CommerceError("EMAIL_TAKEN", "An account with this email already exists.", http_status=409)
    if len(password) < 8:
        raise CommerceError("WEAK_PASSWORD", "Password must be at least 8 characters.")
    values = build_profile_values(session, profile)
    user = User(email=email, password_hash=hash_password(password), display_name=display_name.strip(), kind="customer")
    session.add(user)
    try:
        session.flush()
    except IntegrityError as exc:  # the same address was registered a moment ago, by a double click for example
        raise CommerceError("EMAIL_TAKEN", "An account with this email already exists.", http_status=409) from exc
    session.add(Profile(user_id=user.id, **values))
    session.flush()
    return user


def authenticate(session: Session, email: str, password: str) -> User | None:
    user = session.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None:
        verify_password(password, UNKNOWN_USER_HASH)  # similar timing for unknown emails
        return None
    if not verify_password(password, user.password_hash):
        return None
    if needs_new_hash(user.password_hash):
        user.password_hash = hash_password(password)
    return user


def create_eval_user(
    session: Session, *, diet: str, allergens: list[str], city: str, budget: int | None
) -> str:
    """POST /api/eval/token: a fresh user with exactly this profile, returning a bearer token."""
    user = User(email=None, password_hash=None, display_name="Eval user", kind="eval")
    session.add(user)
    session.flush()
    values = build_profile_values(
        session, ProfileData(city=city, diet=diet, allergens=allergens, default_budget=budget)
    )
    values["address_line"] = f"Evaluation address, {values['city']} (city centre, approximate)"
    session.add(Profile(user_id=user.id, **values))
    ttl = timedelta(hours=get_settings().eval_token_ttl_hours)
    return issue_token(session, user.id, "eval", label="eval", ttl=ttl)


# --------------------------------------------------------------------------- tokens


def issue_token(session: Session, user_id: str, kind: str, *, label: str = "", ttl: timedelta | None = None) -> str:
    token = new_token(kind)
    session.add(
        AuthToken(
            user_id=user_id,
            kind=kind,
            token_hash=hash_token(token),
            label=label[:80],
            expires_at=(utcnow() + ttl) if ttl else None,
        )
    )
    session.flush()
    return token


def resolve_token(session: Session, token: str | None, allowed_kinds: tuple[str, ...]) -> AuthContext | None:
    if not token:
        return None
    row = session.scalar(select(AuthToken).where(AuthToken.token_hash == hash_token(token)))
    now = utcnow()
    if row is None or row.kind not in allowed_kinds or row.revoked_at is not None:
        return None
    if row.expires_at is not None and row.expires_at <= now:
        return None
    if row.last_used_at is None or (now - row.last_used_at).total_seconds() > 60:
        row.last_used_at = now
    return AuthContext(user_id=row.user_id, token_kind=row.kind, token_id=row.id)


def revoke_token_by_value(session: Session, token: str) -> None:
    session.execute(
        update(AuthToken).where(AuthToken.token_hash == hash_token(token)).values(revoked_at=utcnow())
    )


def revoke_personal_token(session: Session, user_id: str, token_id: str) -> bool:
    result = session.execute(
        update(AuthToken)
        .where(
            AuthToken.id == token_id,
            AuthToken.user_id == user_id,
            AuthToken.kind == "personal",
            AuthToken.revoked_at.is_(None),
        )
        .values(revoked_at=utcnow())
    )
    return result.rowcount == 1


def list_personal_tokens(session: Session, user_id: str) -> list[AuthToken]:
    return list(
        session.scalars(
            select(AuthToken)
            .where(AuthToken.user_id == user_id, AuthToken.kind == "personal")
            .order_by(AuthToken.created_at.desc())
        )
    )


def issue_agent_token(session: Session, user_id: str) -> str:
    """Short-lived credential for Genie's MCP client. Old expired agent tokens are cleaned up."""
    now = utcnow()
    session.execute(
        AuthToken.__table__.delete().where(
            AuthToken.user_id == user_id, AuthToken.kind == "agent", AuthToken.expires_at < now
        )
    )
    return issue_token(
        session, user_id, "agent", label="genie", ttl=timedelta(minutes=get_settings().agent_token_ttl_minutes)
    )
