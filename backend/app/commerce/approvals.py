"""Pending approvals: budget overrides and high-value confirmations.

An approval is a server-side record the client must echo back after the user says yes.
It is bound to the owner, the exact proposed change (or preview) and the amount, expires after
APPROVAL_TTL_SECONDS, and can be used once. Issuing a new approval of the same kind supersedes
older ones, so a "yes" only ever applies to the question currently on screen.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.commerce.errors import CommerceError
from app.commerce.views import ApprovalRequest
from app.config import get_settings
from app.models import PendingAction
from app.timeutil import iso, utcnow


def supersede(session: Session, user_id: str, kind: str) -> None:
    session.execute(
        update(PendingAction)
        .where(PendingAction.user_id == user_id, PendingAction.kind == kind, PendingAction.status == "pending")
        .values(status="superseded", resolved_at=utcnow())
    )


def create(
    session: Session,
    user_id: str,
    kind: str,
    amount: int,
    *,
    cart_version: int | None = None,
    confirmation_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> PendingAction:
    supersede(session, user_id, kind)
    approval = PendingAction(
        user_id=user_id,
        kind=kind,
        status="pending",
        amount=amount,
        cart_version=cart_version,
        confirmation_id=confirmation_id,
        payload=payload or {},
        expires_at=utcnow() + timedelta(seconds=get_settings().approval_ttl_seconds),
    )
    session.add(approval)
    session.flush()
    return approval


def find_valid(session: Session, user_id: str, approval_id: str, kind: str) -> PendingAction:
    approval = session.get(PendingAction, approval_id)
    if approval is None or approval.user_id != user_id or approval.kind != kind:
        raise CommerceError("APPROVAL_NOT_FOUND", "No matching pending approval for this user.")
    if approval.status != "pending":
        raise CommerceError(
            "APPROVAL_NOT_FOUND", f"This approval is {approval.status}; ask the user again.", {"status": approval.status}
        )
    if approval.expires_at <= utcnow():
        approval.status = "expired"
        approval.resolved_at = utcnow()
        raise CommerceError("APPROVAL_EXPIRED", "The approval expired. Ask the user again.")
    return approval


def consume(approval: PendingAction) -> None:
    approval.status = "consumed"
    approval.resolved_at = utcnow()


def decline(session: Session, user_id: str, approval_id: str) -> bool:
    result = session.execute(
        update(PendingAction)
        .where(PendingAction.id == approval_id, PendingAction.user_id == user_id, PendingAction.status == "pending")
        .values(status="declined", resolved_at=utcnow())
    )
    return result.rowcount == 1


def latest_pending(session: Session, user_id: str, kind: str) -> PendingAction | None:
    return session.scalar(
        select(PendingAction)
        .where(
            PendingAction.user_id == user_id,
            PendingAction.kind == kind,
            PendingAction.status == "pending",
            PendingAction.expires_at > utcnow(),
        )
        .order_by(PendingAction.created_at.desc())
        .limit(1)
    )


def to_request(approval: PendingAction, message: str) -> ApprovalRequest:
    return ApprovalRequest(
        approval_id=approval.id,
        kind=approval.kind,  # type: ignore[arg-type]
        amount=approval.amount,
        expires_at=iso(approval.expires_at) or "",
        message=message,
    )
