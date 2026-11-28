"""Database initialization and idempotent test-user seeding."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import hash_password
from app.config import load_settings
from app.database import Base, SessionLocal, engine
from app.logging_config import logger
from app.models import User

DEMO_USERS = [
    {
        "username": "creator1",
        "email": "creator1@pepbrands.local",
        "full_name": "Aarav Mehta (Ops Executive 1)",
        "is_creator": True,
        "is_approver": False,
    },
    {
        "username": "creator2",
        "email": "creator2@pepbrands.local",
        "full_name": "Priya Nair (Ops Executive 2)",
        "is_creator": True,
        "is_approver": False,
    },
    {
        "username": "approver1",
        "email": "approver1@pepbrands.local",
        "full_name": "Rohan Kapoor (Finance Manager)",
        "is_creator": False,
        "is_approver": True,
    },
    {
        "username": "lead1",
        "email": "lead1@pepbrands.local",
        "full_name": "Neha Sharma (Operations & Finance Lead)",
        "is_creator": True,
        "is_approver": True,
    },
]


def init_db_and_seed() -> None:
    """Create tables if missing and ensure the four required test users exist."""
    Base.metadata.create_all(bind=engine)
    settings = load_settings()
    password_hash = hash_password(settings.seed_default_password)

    with SessionLocal() as db:
        seed_users(db, password_hash)


def seed_users(db: Session, password_hash: str | None = None) -> None:
    if password_hash is None:
        settings = load_settings()
        password_hash = hash_password(settings.seed_default_password)

    created_count = 0
    for spec in DEMO_USERS:
        existing = db.scalar(select(User).where(User.username == spec["username"]))
        if existing is None:
            db.add(
                User(
                    username=spec["username"],
                    email=spec["email"],
                    full_name=spec["full_name"],
                    password_hash=password_hash,
                    is_creator=spec["is_creator"],
                    is_approver=spec["is_approver"],
                )
            )
            created_count += 1
    if created_count:
        db.commit()
        logger.info("Seeded %d default user accounts", created_count)
