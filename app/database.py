"""Database engine, session management, and health check."""

from __future__ import annotations

import ssl
from typing import Generator
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import load_settings
from app.logging_config import logger


class Base(DeclarativeBase):
    """Base ORM class."""


def _normalize_database_url(raw_url: str) -> tuple[str, dict]:
    """Normalize PostgreSQL URLs for pure-Python pg8000 and handle SSL."""
    if raw_url.startswith("sqlite"):
        return raw_url, {"check_same_thread": False}

    url = raw_url
    if url.startswith("postgres://"):
        url = "postgresql+pg8000://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+pg8000://" + url[len("postgresql://") :]
    elif url.startswith("postgresql+psycopg"):
        url = "postgresql+pg8000://" + url.split("://", 1)[1]

    parsed = urlparse(url)
    query_params = dict(parse_qsl(parsed.query))
    sslmode = query_params.pop("sslmode", "").lower()

    # pg8000 does not accept sslmode/channel_binding as URL query parameters
    query_params.pop("channel_binding", None)
    clean_url = urlunparse(parsed._replace(query=urlencode(query_params)))

    connect_args: dict = {}
    hostname = (parsed.hostname or "").lower()
    if sslmode in {"require", "verify-ca", "verify-full"} or any(
        host in hostname for host in ("supabase.co", "supabase.com", "neon.tech")
    ):
        ctx = ssl.create_default_context()
        if sslmode == "require":
            # Managed poolers sometimes use certificates whose chain differs from system CA
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        connect_args["ssl_context"] = ctx

    return clean_url, connect_args


settings = load_settings()
_db_url, _connect_args = _normalize_database_url(settings.database_url)

engine = create_engine(
    _db_url,
    connect_args=_connect_args,
    pool_pre_ping=True,
    future=True,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def check_db_health() -> tuple[bool, str | None]:
    """Execute a lightweight query to confirm database connectivity."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True, None
    except Exception as exc:
        logger.error("Health check database failure: %s", exc)
        return False, "Database connection failed"
