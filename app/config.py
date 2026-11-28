"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


def _env_str(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


@dataclass(frozen=True)
class Settings:
    app_env: str
    secret_key: str
    database_url: str
    storage_backend: str
    supabase_url: str
    supabase_service_role_key: str
    supabase_storage_bucket: str
    seed_default_password: str
    max_pdf_bytes: int = 5 * 1024 * 1024  # 5 MB limit per assignment spec

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"


def load_settings() -> Settings:
    app_env = _env_str("APP_ENV", "development")
    secret_key = _env_str("APP_SECRET_KEY")
    if not secret_key:
        if app_env.lower() == "production":
            raise RuntimeError("APP_SECRET_KEY must be set in production")
        # Deterministic dev fallback only outside production
        secret_key = "dev-only-insecure-secret-change-in-production"

    database_url = _env_str("DATABASE_URL")
    if not database_url:
        if app_env.lower() == "production":
            raise RuntimeError("DATABASE_URL must be set in production")
        database_url = "sqlite:///./local_po.db"

    storage_backend = _env_str("STORAGE_BACKEND", "local").lower()
    supabase_url = _env_str("SUPABASE_URL").rstrip("/")
    supabase_service_role_key = _env_str("SUPABASE_SERVICE_ROLE_KEY")
    supabase_storage_bucket = _env_str("SUPABASE_STORAGE_BUCKET", "po-documents")

    if storage_backend == "supabase" and (not supabase_url or not supabase_service_role_key):
        raise RuntimeError(
            "SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set when STORAGE_BACKEND=supabase"
        )

    seed_default_password = _env_str("SEED_DEFAULT_PASSWORD") or "PepBrands@2026"

    return Settings(
        app_env=app_env,
        secret_key=secret_key,
        database_url=database_url,
        storage_backend=storage_backend,
        supabase_url=supabase_url,
        supabase_service_role_key=supabase_service_role_key,
        supabase_storage_bucket=supabase_storage_bucket,
        seed_default_password=seed_default_password,
    )


def generate_request_id() -> str:
    return secrets.token_hex(6)
