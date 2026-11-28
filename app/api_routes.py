"""JSON REST API endpoints enforcing Core A, Core B, and Part 1 rules."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile, status
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.auth import (
    authenticate_user,
    clear_session_cookie,
    create_session_token,
    ensure_can_create_po,
    ensure_can_view_po,
    get_current_user,
    set_session_cookie,
)
from app.config import load_settings
from app.database import check_db_health, get_db
from app.logging_config import logger
from app.models import User
from app.pdf_parser import extract_po_from_pdf
from app.schemas import ApproveRequest, LoginRequest, POUpsertRequest, RejectRequest, serialize_po, serialize_user
from app.services import (
    approve_po,
    create_manual_po,
    create_po_from_pdf,
    get_po_or_404,
    list_visible_pos,
    open_po_for_view,
    reject_po,
    submit_po,
    update_po_draft,
)
from app.storage import StorageError, StorageService

router = APIRouter()


def get_storage() -> StorageService:
    return StorageService()


@router.get("/health")
def health_check():
    """Core B /health endpoint: verifies app + database reachability."""
    settings = load_settings()
    ok, err = check_db_health()
    if not ok:
        return Response(
            content=f'{{"status":"error","database":"unreachable","detail":"{err}"}}',
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            media_type="application/json",
        )
    return {
        "status": "ok",
        "database": "connected",
        "storage_backend": settings.storage_backend,
    }


@router.post("/api/auth/login")
def api_login(payload: LoginRequest, response: Response, db: Session = Depends(get_db)):
    identifier = payload.resolved_identifier()
    user = authenticate_user(db, identifier, payload.password)
    if user is None:
        logger.warning("Failed login attempt for identifier=%s", identifier)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username/email or password.",
        )
    token = create_session_token(user)
    set_session_cookie(response, token)
    logger.info("User logged in username=%s", user.username)
    return {"user": serialize_user(user), "token": token}


@router.post("/api/auth/logout")
def api_logout(response: Response):
    clear_session_cookie(response)
    return {"ok": True}


@router.get("/api/auth/me")
def api_me(current_user: User = Depends(get_current_user)):
    return {"user": serialize_user(current_user)}


@router.get("/api/pos")
def api_list_pos(
    status_filter: str | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    pos = list_visible_pos(db, current_user, status_filter=status_filter)
    return {"items": [serialize_po(po) for po in pos]}


@router.post("/api/pos/upload", status_code=status.HTTP_201_CREATED)
async def api_upload_po(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: StorageService = Depends(get_storage),
):
    ensure_can_create_po(current_user)
    settings = load_settings()

    pdf_bytes = await file.read()
    if not pdf_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")
    if len(pdf_bytes) > settings.max_pdf_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="PDF file exceeds the 5 MB limit.",
        )

    try:
        extracted = extract_po_from_pdf(pdf_bytes)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    po, report = create_po_from_pdf(
        db,
        current_user,
        pdf_bytes=pdf_bytes,
        filename=file.filename or "po.pdf",
        extracted=extracted,
        storage=storage,
    )
    return {
        "po": serialize_po(po, include_details=True),
        "validation": {
            "is_valid_for_submit": report.is_valid_for_submit,
            "field_errors": report.field_errors,
            "line_errors": report.line_errors,
            "checks": report.checks,
        },
    }


@router.post("/api/pos", status_code=status.HTTP_201_CREATED)
def api_create_manual_po(
    payload: POUpsertRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    po, report = create_manual_po(db, current_user, payload)
    return {
        "po": serialize_po(po, include_details=True),
        "validation": {
            "is_valid_for_submit": report.is_valid_for_submit,
            "field_errors": report.field_errors,
            "line_errors": report.line_errors,
            "checks": report.checks,
        },
    }


@router.get("/api/pos/{po_id}")
def api_get_po(
    po_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    po, report = open_po_for_view(db, current_user, po_id)
    return {
        "po": serialize_po(po, include_details=True),
        "validation": {
            "is_valid_for_submit": report.is_valid_for_submit,
            "field_errors": report.field_errors,
            "line_errors": report.line_errors,
            "checks": report.checks,
        },
    }


@router.put("/api/pos/{po_id}")
def api_update_po(
    po_id: int,
    payload: POUpsertRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    po, report = update_po_draft(db, current_user, po_id, payload)
    return {
        "po": serialize_po(po, include_details=True),
        "validation": {
            "is_valid_for_submit": report.is_valid_for_submit,
            "field_errors": report.field_errors,
            "line_errors": report.line_errors,
            "checks": report.checks,
        },
    }


@router.post("/api/pos/{po_id}/submit")
def api_submit_po(
    po_id: int,
    payload: POUpsertRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    po, report = submit_po(db, current_user, po_id, payload=payload)
    return {
        "po": serialize_po(po, include_details=True),
        "validation": {
            "is_valid_for_submit": report.is_valid_for_submit,
            "field_errors": report.field_errors,
            "line_errors": report.line_errors,
            "checks": report.checks,
        },
    }


@router.post("/api/pos/{po_id}/approve")
def api_approve_po(
    po_id: int,
    payload: ApproveRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    po = approve_po(db, current_user, po_id, remark=payload.remark if payload else None)
    return {"po": serialize_po(po, include_details=True)}


@router.post("/api/pos/{po_id}/reject")
def api_reject_po(
    po_id: int,
    payload: RejectRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    po = reject_po(db, current_user, po_id, reason=payload.reason)
    return {"po": serialize_po(po, include_details=True)}


@router.get("/api/pos/{po_id}/pdf")
def api_download_po_pdf(
    po_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: StorageService = Depends(get_storage),
):
    po = get_po_or_404(db, po_id)
    ensure_can_view_po(current_user, po)
    if not po.pdf_storage_key:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No PDF attached to this Purchase Order.")

    try:
        signed_url, pdf_bytes = storage.get_download_url_or_bytes(po.pdf_storage_key)
    except StorageError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    if signed_url:
        return RedirectResponse(url=signed_url, status_code=status.HTTP_302_FOUND)

    filename = po.pdf_original_filename or f"po-{po.id}.pdf"
    return Response(
        content=pdf_bytes or b"",
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )
