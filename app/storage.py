"""Object storage abstraction for original PO PDFs (Supabase Storage + local dev fallback)."""

from __future__ import annotations

import uuid
from pathlib import Path
from urllib.parse import quote

import httpx

from app.config import Settings, load_settings
from app.logging_config import logger


class StorageError(RuntimeError):
    """Raised when reading or writing a PDF in object storage fails."""


class StorageService:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or load_settings()
        self.local_root = Path("local_storage")

    def upload_pdf(self, pdf_bytes: bytes, original_filename: str, creator_id: int) -> str:
        """Store original PDF bytes and return the object storage key."""
        safe_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in (original_filename or "po.pdf"))
        if not safe_name.lower().endswith(".pdf"):
            safe_name += ".pdf"
        storage_key = f"creator-{creator_id}/{uuid.uuid4().hex}_{safe_name}"

        if self.settings.storage_backend == "supabase":
            self._upload_supabase(storage_key, pdf_bytes)
        else:
            self._upload_local(storage_key, pdf_bytes)

        logger.info("Stored PDF object key=%s size=%d backend=%s", storage_key, len(pdf_bytes), self.settings.storage_backend)
        return storage_key

    def get_download_url_or_bytes(self, storage_key: str) -> tuple[str | None, bytes | None]:
        """
        Return either (signed_url, None) for Supabase private buckets
        or (None, pdf_bytes) for local dev storage.
        """
        if self.settings.storage_backend == "supabase":
            return self._create_supabase_signed_url(storage_key), None
        return None, self._read_local(storage_key)

    def _upload_local(self, storage_key: str, pdf_bytes: bytes) -> None:
        target = (self.local_root / storage_key).resolve()
        if not str(target).startswith(str(self.local_root.resolve())):
            raise StorageError("Invalid storage key path")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(pdf_bytes)

    def _read_local(self, storage_key: str) -> bytes:
        target = (self.local_root / storage_key).resolve()
        if not str(target).startswith(str(self.local_root.resolve())) or not target.is_file():
            raise StorageError("Stored PDF file not found")
        return target.read_bytes()

    def _supabase_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.settings.supabase_service_role_key}",
            "apikey": self.settings.supabase_service_role_key,
        }

    def _upload_supabase(self, storage_key: str, pdf_bytes: bytes) -> None:
        encoded_key = quote(storage_key, safe="/")
        url = f"{self.settings.supabase_url}/storage/v1/object/{self.settings.supabase_storage_bucket}/{encoded_key}"
        headers = {
            **self._supabase_headers(),
            "Content-Type": "application/pdf",
            "x-upsert": "false",
        }
        try:
            with httpx.Client(timeout=20.0) as client:
                resp = client.post(url, content=pdf_bytes, headers=headers)
            if resp.status_code not in (200, 201):
                logger.error("Supabase upload failed status=%s body=%s", resp.status_code, resp.text[:300])
                raise StorageError("Failed to upload PDF to object storage")
        except httpx.HTTPError as exc:
            logger.error("Supabase upload network error: %s", exc)
            raise StorageError("Object storage is temporarily unreachable") from exc

    def _create_supabase_signed_url(self, storage_key: str, expires_in: int = 300) -> str:
        encoded_key = quote(storage_key, safe="/")
        url = f"{self.settings.supabase_url}/storage/v1/object/sign/{self.settings.supabase_storage_bucket}/{encoded_key}"
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.post(url, json={"expiresIn": expires_in}, headers=self._supabase_headers())
            if resp.status_code != 200:
                logger.error("Supabase sign failed status=%s body=%s", resp.status_code, resp.text[:300])
                raise StorageError("Failed to generate signed URL for PDF")
            signed_path = resp.json().get("signedURL", "")
            if not signed_path:
                raise StorageError("Supabase returned empty signed URL")
            if signed_path.startswith("http"):
                return signed_path
            if not signed_path.startswith("/storage/v1"):
                signed_path = "/storage/v1" + signed_path
            return f"{self.settings.supabase_url}{signed_path}"
        except httpx.HTTPError as exc:
            logger.error("Supabase signed URL network error: %s", exc)
            raise StorageError("Object storage is temporarily unreachable") from exc
