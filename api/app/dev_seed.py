"""Create the local dev user in a fresh SQLite database.

    python -m app.dev_seed

Creates admin@example.com with a confirmed email. Sign in as it with the Local
login button on the login page (POST /auth/dev-login, local only). The account is
an admin only when ADMIN_EMAILS in api/.env includes it. Safe to run again: an
existing user is left alone. Refuses to run outside a local SQLite database.
"""

from datetime import datetime, timezone

from .config import settings
from .db import SessionLocal, database_url
from .models import UserModel

DEV_EMAIL = "admin@example.com"


def main() -> None:
    if settings.app_env.lower() == "production" or not database_url.startswith("sqlite"):
        raise SystemExit("dev_seed only runs against a local SQLite database")

    with SessionLocal() as db:
        if db.query(UserModel).filter(UserModel.email == DEV_EMAIL).first():
            print(f"{DEV_EMAIL} already exists")
            return
        user = UserModel(
            email=DEV_EMAIL,
            name="Local Dev",
            role="user",
            email_verified_at=datetime.now(timezone.utc),
        )
        db.add(user)
        db.commit()
    admin = "admin" if DEV_EMAIL in settings.admin_emails else "not admin (add it to ADMIN_EMAILS)"
    print(f"created {DEV_EMAIL}, {admin}")


if __name__ == "__main__":
    main()
