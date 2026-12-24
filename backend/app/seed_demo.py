"""Create demo accounts for manual testing (the README's "test logins").

    python -m app.seed_demo

Safe to re-run: existing demo users are left as they are. These are test credentials for this demo
app only; never reuse them anywhere else.
"""

from __future__ import annotations

from sqlalchemy import select

from app.auth.service import ProfileData, register_user
from app.db import session_scope
from app.models import User

DEMO_USERS = [
    ("demo@twiggy.test", "twiggy-demo-1", "Asha (demo)",
     ProfileData(city="Bengaluru", diet="veg", allergens=["peanut"], default_budget=500, address_line="MG Road")),
    ("jain@twiggy.test", "twiggy-demo-2", "Mehul (demo)",
     ProfileData(city="Mumbai", diet="jain", allergens=[], default_budget=400, address_line="Andheri West")),
    ("nonveg@twiggy.test", "twiggy-demo-3", "Farah (demo)",
     ProfileData(city="Hyderabad", diet="nonveg", allergens=["shellfish"], default_budget=800,
                 address_line="Banjara Hills")),
]


def main() -> None:
    with session_scope() as session:
        for email, password, name, profile in DEMO_USERS:
            if session.scalar(select(User.id).where(User.email == email)):
                print(f"exists  {email}")
                continue
            register_user(session, email=email, password=password, display_name=name, profile=profile)
            print(f"created {email}")


if __name__ == "__main__":
    main()
