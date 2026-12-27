"""Request and response models for the REST API."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.commerce.rules import normalize_diet

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ProfileIn(BaseModel):
    city: str = Field(min_length=2, max_length=40)
    address_line: str = Field(default="", max_length=255)
    diet: str = Field(description="veg | eggetarian | nonveg | jain")
    allergens: list[str] = Field(default_factory=list, max_length=20)
    default_budget: int | None = Field(default=500, gt=0, le=100_000)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)


class RegisterIn(ProfileIn):
    email: str = Field(max_length=255)
    password: str = Field(min_length=8, max_length=200)
    display_name: str = Field(default="", max_length=80)

    @field_validator("email")
    @classmethod
    def _check_email(cls, value: str) -> str:
        if not _EMAIL.match(value.strip()):
            raise ValueError("invalid email address")
        return value.strip().lower()


class LoginIn(BaseModel):
    email: str = Field(max_length=255)
    password: str = Field(max_length=200)


class ProfileOut(BaseModel):
    city: str
    address_line: str
    lat: float
    lng: float
    location_is_approximate: bool
    diet: str
    allergens: list[str]
    unverifiable_allergens: list[str]
    default_budget: int | None


class UserOut(BaseModel):
    id: str
    email: str | None
    display_name: str
    kind: str
    profile: ProfileOut | None


class EvalTokenIn(BaseModel):
    """Exact contract from the brief: {"diet", "allergens", "city", "budget"}."""

    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    allergens: list[str] = Field(default_factory=list, max_length=20)
    city: str = Field(min_length=2, max_length=40)
    budget: int | None = Field(default=None, gt=0, le=100_000)

    @field_validator("diet", mode="before")
    @classmethod
    def _other_spellings(cls, value: Any) -> Any:
        """"Non-Veg" and "vegetarian" are clear. Any other word is refused, because a guessed diet is not safe."""
        return (normalize_diet(value) or value) if isinstance(value, str) else value

    @field_validator("allergens", mode="before")
    @classmethod
    def _none_given(cls, value: Any) -> Any:
        return [] if value is None else value


class EvalTokenOut(BaseModel):
    token: str


class TokenCreateIn(BaseModel):
    label: str = Field(default="My assistant", max_length=80)


class TokenOut(BaseModel):
    id: str
    label: str
    created_at: str | None
    last_used_at: str | None
    revoked_at: str | None
    token: str | None = None  # only returned once, at creation


class ChatIn(BaseModel):
    message: str = Field(default="", max_length=2000)
    conversation_id: str | None = None
    # Buttons are handled in code, without the model. `pending_id` names the question that was on the screen ("" for none), so
    # an old button or a late "yes" can't answer a newer question. A button without it does nothing.
    action: Literal["confirm", "decline"] | None = None
    pending_id: str | None = Field(default=None, max_length=20)
    # Any unique text per message. If the answer got lost, send the same message with the same id: it is not worked on twice.
    client_message_id: str | None = Field(default=None, min_length=8, max_length=64)
