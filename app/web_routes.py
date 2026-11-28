"""Server-rendered HTML web UI routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.auth import (
    authenticate_user,
    clear_session_cookie,
    create_session_token,
    ensure_can_create_po,
    get_current_user,
    get_optional_user,
    set_session_cookie,
)
from app.config import load_settings
from app.database import get_db
from app.logging_config import logger
from app.models import User
from app.pdf_parser import extract_po_from_pdf
from app.schemas import LineItemPayload, POUpsertRequest, serialize_po
from app.services import (
    approve_po,
    create_manual_po,
    create_po_from_pdf,
    list_visible_pos,
    open_po_for_view,
    reject_po,
    submit_po,
    update_po_draft,
)
from app.storage import StorageService

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")


def _extract_form_upsert(form_data: Any) -> POUpsertRequest:
    skus = form_data.getlist("item_sku")
    descs = form_data.getlist("item_description")
    qtys = form_data.getlist("item_quantity")
    prices = form_data.getlist("item_unit_price")
    totals = form_data.getlist("item_line_total")

    row_count = max(len(skus), len(descs), len(qtys), len(prices), len(totals), 0)
    items: list[LineItemPayload] = []
    for idx in range(row_count):
        items.append(
            LineItemPayload(
                sku=str(skus[idx] if idx < len(skus) else ""),
                description=str(descs[idx] if idx < len(descs) else ""),
                quantity=str(qtys[idx] if idx < len(qtys) else ""),
                unit_price=str(prices[idx] if idx < len(prices) else ""),
                line_total=str(totals[idx] if idx < len(totals) else ""),
            )
        )

    return POUpsertRequest(
        po_number=str(form_data.get("po_number") or ""),
        po_date=str(form_data.get("po_date") or ""),
        vendor_name=str(form_data.get("vendor_name") or ""),
        document_total=str(form_data.get("document_total") or ""),
        line_items=items,
    )


def _render_dashboard(
    request: Request,
    db: Session,
    user: User,
    *,
    status_filter: str | None = None,
    error_message: str | None = None,
    success_message: str | None = None,
    status_code: int = 200,
):
    pos = list_visible_pos(db, user, status_filter=status_filter)
    serialized = [serialize_po(po) for po in pos]
    pending_for_me = [
        p for p in serialized if user.is_approver and p["status"] == "SUBMITTED" and p["creator_id"] != user.id
    ]
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "user": user,
            "pos": serialized,
            "pending_count": len(pending_for_me),
            "status_filter": (status_filter or "ALL").upper(),
            "error_message": error_message,
            "success_message": success_message,
        },
        status_code=status_code,
    )


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, user: User | None = Depends(get_optional_user)):
    if user is not None:
        return RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"error": None, "identifier": ""},
    )


@router.post("/login")
def login_submit(
    request: Request,
    identifier: str = Form(""),
    password: str = Form(""),
    db: Session = Depends(get_db),
):
    user = authenticate_user(db, identifier, password)
    if user is None:
        logger.warning("Failed web login attempt identifier=%s", identifier.strip())
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "Invalid username/email or password.", "identifier": identifier},
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    token = create_session_token(user)
    response = RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
    set_session_cookie(response, token)
    logger.info("Web login succeeded username=%s", user.username)
    return response


@router.post("/logout")
def logout_submit():
    response = RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)
    clear_session_cookie(response)
    return response


@router.get("/", response_class=HTMLResponse)
def dashboard_page(
    request: Request,
    status_filter: str | None = None,
    user: User | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    if user is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)
    return _render_dashboard(request, db, user, status_filter=status_filter)


@router.post("/upload")
async def web_upload_pdf(
    request: Request,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ensure_can_create_po(current_user)
    settings = load_settings()
    pdf_bytes = await file.read()

    if not pdf_bytes:
        return _render_dashboard(
            request,
            db,
            current_user,
            error_message="Please select a PDF file to upload.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    if len(pdf_bytes) > settings.max_pdf_bytes:
        return _render_dashboard(
            request,
            db,
            current_user,
            error_message="Uploaded file exceeds the 5 MB maximum limit.",
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        )

    try:
        extracted = extract_po_from_pdf(pdf_bytes)
    except ValueError as exc:
        return _render_dashboard(
            request,
            db,
            current_user,
            error_message=str(exc),
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    try:
        po, _ = create_po_from_pdf(
            db,
            current_user,
            pdf_bytes=pdf_bytes,
            filename=file.filename or "po.pdf",
            extracted=extracted,
            storage=StorageService(),
        )
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else "Could not process PDF."
        return _render_dashboard(
            request,
            db,
            current_user,
            error_message=detail,
            status_code=exc.status_code,
        )

    return RedirectResponse(url=f"/pos/{po.id}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/pos/new")
def web_create_manual_po(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ensure_can_create_po(current_user)
    po, _ = create_manual_po(
        db,
        current_user,
        POUpsertRequest(extraction_method="manual", extraction_note="Created manually without PDF"),
    )
    return RedirectResponse(url=f"/pos/{po.id}", status_code=status.HTTP_303_SEE_OTHER)


def _render_po_detail(
    request: Request,
    db: Session,
    user: User,
    po_id: int,
    *,
    override_form: POUpsertRequest | None = None,
    field_errors: dict[str, str] | None = None,
    line_errors: dict[int, dict[str, str]] | None = None,
    checks: list[dict[str, str]] | None = None,
    banner_error: str | None = None,
    banner_success: str | None = None,
    status_code: int = 200,
):
    po, report = open_po_for_view(db, user, po_id)
    po_data = serialize_po(po, include_details=True)

    if override_form is not None:
        po_data["po_number"] = override_form.po_number or ""
        po_data["po_date"] = override_form.po_date or ""
        po_data["vendor_name"] = override_form.vendor_name or ""
        po_data["document_total"] = str(override_form.document_total or "")
        po_data["line_items"] = [
            {
                "sku": li.sku,
                "description": li.description,
                "quantity": str(li.quantity),
                "unit_price": str(li.unit_price),
                "line_total": str(li.line_total),
            }
            for li in override_form.line_items
        ]

    can_edit = user.is_creator and po.creator_id == user.id and po.status in {"DRAFT", "REJECTED"}
    can_decide = user.is_approver and po.status == "SUBMITTED" and po.creator_id != user.id
    is_own_submitted = user.is_approver and po.status == "SUBMITTED" and po.creator_id == user.id

    is_fresh_manual = (
        po.extraction_method == "manual"
        and po.status == "DRAFT"
        and len(po.actions) <= 1
        and override_form is None
        and not banner_error
        and not banner_success
        and not po.po_number
        and not po.po_date
        and not po.vendor_name
        and not po.document_total_paise
        and not po.line_items
    )

    effective_field_errors = {} if is_fresh_manual else (field_errors if field_errors is not None else report.field_errors)
    effective_line_errors = {} if is_fresh_manual else (line_errors if line_errors is not None else report.line_errors)

    return templates.TemplateResponse(
        request=request,
        name="po_detail.html",
        context={
            "user": user,
            "po": po_data,
            "can_edit": can_edit,
            "can_decide": can_decide,
            "is_own_submitted": is_own_submitted,
            "is_fresh_manual": is_fresh_manual,
            "field_errors": effective_field_errors,
            "line_errors": effective_line_errors,
            "checks": checks if checks is not None else report.checks,
            "banner_error": banner_error,
            "banner_success": banner_success,
        },
        status_code=status_code,
    )


@router.get("/pos/{po_id}", response_class=HTMLResponse)
def web_po_detail(
    request: Request,
    po_id: int,
    saved: int | None = None,
    submitted: int | None = None,
    decided: str | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    banner_success = None
    if saved:
        banner_success = "Draft saved."
    elif submitted:
        banner_success = "Purchase Order submitted for Finance approval."
    elif decided == "approved":
        banner_success = "Purchase Order approved."
    elif decided == "rejected":
        banner_success = "Purchase Order rejected and returned to creator."

    return _render_po_detail(request, db, current_user, po_id, banner_success=banner_success)


@router.post("/pos/{po_id}/save")
async def web_save_po(
    request: Request,
    po_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    form_data = await request.form()
    payload = _extract_form_upsert(form_data)
    try:
        update_po_draft(db, current_user, po_id, payload)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else "Could not save draft."
        return _render_po_detail(
            request,
            db,
            current_user,
            po_id,
            override_form=payload,
            banner_error=detail,
            status_code=exc.status_code,
        )
    return RedirectResponse(url=f"/pos/{po_id}?saved=1", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/pos/{po_id}/submit")
async def web_submit_po(
    request: Request,
    po_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    form_data = await request.form()
    payload = _extract_form_upsert(form_data)
    try:
        submit_po(db, current_user, po_id, payload=payload)
    except HTTPException as exc:
        if isinstance(exc.detail, dict):
            return _render_po_detail(
                request,
                db,
                current_user,
                po_id,
                override_form=payload,
                field_errors=exc.detail.get("field_errors", {}),
                line_errors={int(k): v for k, v in exc.detail.get("line_errors", {}).items()},
                checks=exc.detail.get("checks", []),
                banner_error=exc.detail.get("message", "Validation failed. Please fix highlighted fields."),
                status_code=exc.status_code,
            )
        detail = exc.detail if isinstance(exc.detail, str) else "Unable to submit PO."
        return _render_po_detail(
            request,
            db,
            current_user,
            po_id,
            override_form=payload,
            banner_error=detail,
            status_code=exc.status_code,
        )
    return RedirectResponse(url=f"/pos/{po_id}?submitted=1", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/pos/{po_id}/approve")
def web_approve_po(
    request: Request,
    po_id: int,
    remark: str = Form(""),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        approve_po(db, current_user, po_id, remark=remark)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else "Cannot approve PO."
        return _render_po_detail(
            request,
            db,
            current_user,
            po_id,
            banner_error=detail,
            status_code=exc.status_code,
        )
    return RedirectResponse(url=f"/pos/{po_id}?decided=approved", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/pos/{po_id}/reject")
def web_reject_po(
    request: Request,
    po_id: int,
    reason: str = Form(""),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        reject_po(db, current_user, po_id, reason=reason)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else "Cannot reject PO."
        return _render_po_detail(
            request,
            db,
            current_user,
            po_id,
            banner_error=detail,
            status_code=exc.status_code,
        )
    return RedirectResponse(url=f"/pos/{po_id}?decided=rejected", status_code=status.HTTP_303_SEE_OTHER)
