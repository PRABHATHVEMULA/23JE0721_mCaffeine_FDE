"""Business service layer for Purchase Orders, workflow transitions, and audit logging."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from app.auth import (
    ensure_can_create_po,
    ensure_can_decide_po,
    ensure_can_edit_po,
    ensure_can_submit_po,
    ensure_can_view_po,
)
from app.logging_config import logger
from app.models import POAction, PurchaseOrder, PurchaseOrderLineItem, User
from app.pdf_parser import ExtractedPO
from app.schemas import LineItemPayload, POUpsertRequest
from app.storage import StorageError, StorageService
from app.validation import (
    LineItemInput,
    ValidationReport,
    normalize_po_number,
    parse_decimal_quantity,
    parse_money_to_paise,
    parse_po_date,
    validate_po_data,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _record_action(
    db: Session,
    po_id: int,
    actor: User,
    action: str,
    remark: str | None = None,
) -> None:
    db.add(
        POAction(
            po_id=po_id,
            actor_id=actor.id,
            actor_username=actor.username,
            action=action,
            remark=remark,
            created_at=_utc_now(),
        )
    )


def _payload_to_line_inputs(items: list[LineItemPayload]) -> list[LineItemInput]:
    converted: list[LineItemInput] = []
    for item in items:
        # Skip completely blank placeholder rows from HTML tables
        if (
            not item.sku.strip()
            and not item.description.strip()
            and not str(item.quantity).strip()
            and not str(item.unit_price).strip()
            and not str(item.line_total).strip()
        ):
            continue
        converted.append(
            LineItemInput(
                sku=item.sku.strip(),
                description=item.description.strip(),
                quantity=parse_decimal_quantity(item.quantity),
                unit_price_paise=parse_money_to_paise(item.unit_price),
                line_total_paise=parse_money_to_paise(item.line_total),
                raw_quantity=str(item.quantity).strip(),
                raw_unit_price=str(item.unit_price).strip(),
                raw_line_total=str(item.line_total).strip(),
            )
        )
    return converted


def _po_to_line_inputs(po: PurchaseOrder) -> list[LineItemInput]:
    return [
        LineItemInput(
            sku=li.sku,
            description=li.description,
            quantity=li.quantity,
            unit_price_paise=li.unit_price_paise,
            line_total_paise=li.line_total_paise,
        )
        for li in po.line_items
    ]


def get_po_or_404(db: Session, po_id: int) -> PurchaseOrder:
    db.expire_all()
    stmt = (
        select(PurchaseOrder)
        .options(
            joinedload(PurchaseOrder.creator),
            joinedload(PurchaseOrder.approver),
            joinedload(PurchaseOrder.line_items),
            selectinload(PurchaseOrder.actions),
        )
        .where(PurchaseOrder.id == po_id)
        .execution_options(populate_existing=True)
    )
    po = db.scalars(stmt).unique().first()
    if po is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Purchase Order not found.")
    return po


def list_visible_pos(db: Session, user: User, status_filter: str | None = None) -> list[PurchaseOrder]:
    stmt = select(PurchaseOrder).options(
        joinedload(PurchaseOrder.creator),
        joinedload(PurchaseOrder.approver),
    )
    if user.is_creator and user.is_approver:
        stmt = stmt.where(
            or_(
                PurchaseOrder.creator_id == user.id,
                PurchaseOrder.status.in_(["SUBMITTED", "APPROVED", "REJECTED"]),
            )
        )
    elif user.is_approver:
        stmt = stmt.where(PurchaseOrder.status.in_(["SUBMITTED", "APPROVED", "REJECTED"]))
    elif user.is_creator:
        stmt = stmt.where(PurchaseOrder.creator_id == user.id)
    else:
        return []

    if status_filter and status_filter.upper() in {"DRAFT", "SUBMITTED", "APPROVED", "REJECTED"}:
        stmt = stmt.where(PurchaseOrder.status == status_filter.upper())

    stmt = stmt.order_by(PurchaseOrder.updated_at.desc(), PurchaseOrder.id.desc())
    return list(db.scalars(stmt).unique().all())


def validate_existing_po(db: Session, po: PurchaseOrder) -> ValidationReport:
    return validate_po_data(
        db,
        po_number=po.po_number,
        po_date=po.po_date,
        vendor_name=po.vendor_name,
        document_total_paise=po.document_total_paise,
        line_items=_po_to_line_inputs(po),
        exclude_po_id=po.id,
    )


def _apply_fields_and_lines(
    po: PurchaseOrder,
    *,
    po_number: str | None,
    po_date,
    vendor_name: str | None,
    document_total_paise: int | None,
    line_inputs: list[LineItemInput],
    report: ValidationReport,
) -> None:
    po.po_number = normalize_po_number(po_number)
    po.po_date = po_date
    po.vendor_name = (vendor_name or "").strip() or None
    po.document_total_paise = document_total_paise
    po.calculated_total_paise = report.calculated_total_paise
    po.totals_match = report.totals_match
    po.updated_at = _utc_now()

    po.line_items.clear()
    for idx, item in enumerate(line_inputs):
        po.line_items.append(
            PurchaseOrderLineItem(
                line_order=idx,
                sku=item.sku.strip(),
                description=item.description.strip(),
                quantity=item.quantity if item.quantity is not None else Decimal("0"),
                unit_price_paise=item.unit_price_paise if item.unit_price_paise is not None else 0,
                line_total_paise=item.line_total_paise if item.line_total_paise is not None else 0,
            )
        )


def _commit_with_duplicate_guard(db: Session, po_number: str | None) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        logger.warning("Duplicate PO number rejected by database constraint: po_number=%s", po_number)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"PO number {po_number or ''} already exists. Duplicate POs are not allowed.".strip(),
        ) from exc


def create_po_from_pdf(
    db: Session,
    user: User,
    *,
    pdf_bytes: bytes,
    filename: str,
    extracted: ExtractedPO,
    storage: StorageService,
) -> tuple[PurchaseOrder, ValidationReport]:
    ensure_can_create_po(user)

    norm_num = normalize_po_number(extracted.po_number)
    report = validate_po_data(
        db,
        po_number=norm_num,
        po_date=extracted.po_date,
        vendor_name=extracted.vendor_name,
        document_total_paise=extracted.document_total_paise,
        line_items=extracted.line_items,
    )

    if "po_number" in report.field_errors and "already exists" in report.field_errors["po_number"]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=report.field_errors["po_number"],
        )

    try:
        storage_key = storage.upload_pdf(pdf_bytes, filename, user.id)
    except StorageError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    po = PurchaseOrder(
        status="DRAFT",
        creator_id=user.id,
        extraction_method=extracted.extraction_method,
        extraction_note=extracted.message,
        pdf_storage_key=storage_key,
        pdf_original_filename=filename,
        pdf_size_bytes=len(pdf_bytes),
    )
    _apply_fields_and_lines(
        po,
        po_number=norm_num,
        po_date=extracted.po_date,
        vendor_name=extracted.vendor_name,
        document_total_paise=extracted.document_total_paise,
        line_inputs=extracted.line_items,
        report=report,
    )
    db.add(po)
    db.flush()
    _record_action(
        db,
        po.id,
        user,
        "CREATED",
        remark=f"Uploaded PDF ({filename}) via {extracted.extraction_method}",
    )
    _commit_with_duplicate_guard(db, norm_num)
    return get_po_or_404(db, po.id), report


def create_manual_po(
    db: Session,
    user: User,
    payload: POUpsertRequest,
    *,
    pdf_bytes: bytes | None = None,
    filename: str | None = None,
    storage: StorageService | None = None,
) -> tuple[PurchaseOrder, ValidationReport]:
    ensure_can_create_po(user)

    norm_num = normalize_po_number(payload.po_number)
    parsed_date = parse_po_date(payload.po_date)
    doc_total_paise = parse_money_to_paise(payload.document_total)
    line_inputs = _payload_to_line_inputs(payload.line_items)

    report = validate_po_data(
        db,
        po_number=norm_num,
        po_date=parsed_date,
        vendor_name=payload.vendor_name,
        document_total_paise=doc_total_paise,
        line_items=line_inputs,
    )
    if "po_number" in report.field_errors and "already exists" in report.field_errors["po_number"]:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=report.field_errors["po_number"])

    storage_key = None
    if pdf_bytes is not None and storage is not None:
        try:
            storage_key = storage.upload_pdf(pdf_bytes, filename or "po.pdf", user.id)
        except StorageError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    po = PurchaseOrder(
        status="DRAFT",
        creator_id=user.id,
        extraction_method=payload.extraction_method or "manual",
        extraction_note=payload.extraction_note or "Entered manually",
        pdf_storage_key=storage_key,
        pdf_original_filename=filename,
        pdf_size_bytes=len(pdf_bytes) if pdf_bytes is not None else None,
    )
    _apply_fields_and_lines(
        po,
        po_number=norm_num,
        po_date=parsed_date,
        vendor_name=payload.vendor_name,
        document_total_paise=doc_total_paise,
        line_inputs=line_inputs,
        report=report,
    )
    db.add(po)
    db.flush()
    _record_action(db, po.id, user, "CREATED", remark="Created manual draft")
    _commit_with_duplicate_guard(db, norm_num)
    return get_po_or_404(db, po.id), report


def update_po_draft(
    db: Session,
    user: User,
    po_id: int,
    payload: POUpsertRequest,
) -> tuple[PurchaseOrder, ValidationReport]:
    po = get_po_or_404(db, po_id)
    ensure_can_edit_po(user, po)

    norm_num = normalize_po_number(payload.po_number)
    parsed_date = parse_po_date(payload.po_date)
    doc_total_paise = parse_money_to_paise(payload.document_total)
    line_inputs = _payload_to_line_inputs(payload.line_items)

    report = validate_po_data(
        db,
        po_number=norm_num,
        po_date=parsed_date,
        vendor_name=payload.vendor_name,
        document_total_paise=doc_total_paise,
        line_inputs=line_inputs,
        exclude_po_id=po.id,
    )
    if "po_number" in report.field_errors and "already exists" in report.field_errors["po_number"]:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=report.field_errors["po_number"])

    _apply_fields_and_lines(
        po,
        po_number=norm_num,
        po_date=parsed_date,
        vendor_name=payload.vendor_name,
        document_total_paise=doc_total_paise,
        line_inputs=line_inputs,
        report=report,
    )
    _record_action(db, po.id, user, "EDITED", remark="Updated PO details")
    _commit_with_duplicate_guard(db, norm_num)
    return get_po_or_404(db, po.id), report


def submit_po(
    db: Session,
    user: User,
    po_id: int,
    payload: POUpsertRequest | None = None,
) -> tuple[PurchaseOrder, ValidationReport]:
    po = get_po_or_404(db, po_id)
    ensure_can_submit_po(user, po)

    if payload is not None:
        norm_num = normalize_po_number(payload.po_number)
        parsed_date = parse_po_date(payload.po_date)
        doc_total_paise = parse_money_to_paise(payload.document_total)
        line_inputs = _payload_to_line_inputs(payload.line_items)
        vendor_name = payload.vendor_name
    else:
        norm_num = po.po_number
        parsed_date = po.po_date
        doc_total_paise = po.document_total_paise
        line_inputs = _po_to_line_inputs(po)
        vendor_name = po.vendor_name

    report = validate_po_data(
        db,
        po_number=norm_num,
        po_date=parsed_date,
        vendor_name=vendor_name,
        document_total_paise=doc_total_paise,
        line_items=line_inputs,
        exclude_po_id=po.id,
    )
    if "po_number" in report.field_errors and "already exists" in report.field_errors["po_number"]:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=report.field_errors["po_number"])

    if payload is not None:
        _apply_fields_and_lines(
            po,
            po_number=norm_num,
            po_date=parsed_date,
            vendor_name=vendor_name,
            document_total_paise=doc_total_paise,
            line_inputs=line_inputs,
            report=report,
        )
        _commit_with_duplicate_guard(db, norm_num)

    if not report.is_valid_for_submit:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "message": "PO failed server validation checks and cannot be submitted yet.",
                "field_errors": report.field_errors,
                "line_errors": report.line_errors,
                "checks": report.checks,
            },
        )

    previous_status = po.status
    action_name = "RESUBMITTED" if previous_status == "REJECTED" else "SUBMITTED"
    now = _utc_now()
    result = db.execute(
        update(PurchaseOrder)
        .where(PurchaseOrder.id == po.id, PurchaseOrder.status.in_(["DRAFT", "REJECTED"]))
        .values(status="SUBMITTED", rejection_reason=None, updated_at=now)
    )
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Purchase Order status changed concurrently; please refresh.",
        )

    _record_action(
        db,
        po.id,
        user,
        action_name,
        remark="Resubmitted after rejection" if action_name == "RESUBMITTED" else "Submitted for approval",
    )
    db.commit()
    return get_po_or_404(db, po.id), report


def approve_po(db: Session, user: User, po_id: int, remark: str | None = None) -> PurchaseOrder:
    po = get_po_or_404(db, po_id)
    ensure_can_decide_po(user, po)

    now = _utc_now()
    # Atomic conditional update prevents concurrent double-approval
    result = db.execute(
        update(PurchaseOrder)
        .where(PurchaseOrder.id == po.id, PurchaseOrder.status == "SUBMITTED")
        .values(status="APPROVED", approver_id=user.id, rejection_reason=None, updated_at=now)
    )
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Purchase Order is no longer SUBMITTED and cannot be approved again.",
        )

    _record_action(db, po.id, user, "APPROVED", remark=(remark or "").strip() or "Approved")
    db.commit()
    logger.info("PO id=%d po_number=%s approved by user=%s", po.id, po.po_number, user.username)
    return get_po_or_404(db, po.id)


def reject_po(db: Session, user: User, po_id: int, reason: str) -> PurchaseOrder:
    po = get_po_or_404(db, po_id)
    ensure_can_decide_po(user, po)

    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A non-empty rejection reason is required.",
        )

    now = _utc_now()
    result = db.execute(
        update(PurchaseOrder)
        .where(PurchaseOrder.id == po.id, PurchaseOrder.status == "SUBMITTED")
        .values(status="REJECTED", approver_id=user.id, rejection_reason=clean_reason, updated_at=now)
    )
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Purchase Order is no longer SUBMITTED and cannot be rejected.",
        )

    _record_action(db, po.id, user, "REJECTED", remark=clean_reason)
    db.commit()
    logger.info("PO id=%d po_number=%s rejected by user=%s", po.id, po.po_number, user.username)
    return get_po_or_404(db, po.id)


def open_po_for_view(db: Session, user: User, po_id: int) -> tuple[PurchaseOrder, ValidationReport]:
    po = get_po_or_404(db, po_id)
    ensure_can_view_po(user, po)
    report = validate_existing_po(db, po)
    return po, report
