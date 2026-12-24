"""The facts about a user that every rule needs, loaded once per operation."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.commerce.errors import CommerceError
from app.models import Profile


@dataclass(frozen=True)
class UserContext:
    user_id: str
    city: str
    diet: str
    allergens: tuple[str, ...]
    default_budget: int | None
    lat: float
    lng: float
    address_line: str

    @property
    def address_fingerprint(self) -> str:
        return f"{self.address_line}|{self.city}|{self.lat:.5f}|{self.lng:.5f}"


def load_user_context(session: Session, user_id: str) -> UserContext:
    profile = session.get(Profile, user_id)
    if profile is None:
        raise CommerceError("PROFILE_INCOMPLETE", "Set up a delivery profile first.", http_status=409)
    return UserContext(
        user_id=user_id,
        city=profile.city,
        diet=profile.diet,
        allergens=tuple(profile.allergens or ()),
        default_budget=profile.default_budget,
        lat=profile.lat,
        lng=profile.lng,
        address_line=profile.address_line,
    )
