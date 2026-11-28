"""Pydantic request/response schemas and serialization helpers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field

from app.models import POAction, PurchaseOrder, PurchaseOrderLineItem, User
from app.validation import (
    format_date_display,
    paise_to_decimal_str,
    paise_to_inr_display,
)


class LoginRequest(BaseModel):
    identifier: str | None = None
    username: str | None = None
    password: str = Field(min_length=1)

    def resolved_identifier(self) -> str:
        return (self.identifier or self.username or "").strip()


class LineItemPayload(BaseModel):
    sku: str = ""
    description: str = ""
    quantity: str | int | float | Decimal = ""
    unit_price: str | int | float | Decimal = ""
    line_total: str | int | float | Decimal = ""


class POUpsertRequest(BaseModel):
    po_number: str | None = None
    po_date: str | None = None
    vendor_name: str | None = None
    document_total: str | int | float | Decimal | None = None
    line_items: list[LineItemPayload] = Field(default_factory=list)
    extraction_method: str | None = None
    extraction_note: str | None = None


class ApproveRequest(BaseModel):
    remark: str | None = None


class RejectRequest(BaseModel):
    reason: str = ""


IST_TZ = timezone(timedelta(hours=5, minutes=30))


def _fmt_iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fmt_display_ist(dt: datetime | None) -> str:
    if dt is None:
        return "—"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST_TZ).strftime("%d-%m-%Y %H:%M:%S")


def serialize_user(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "full_name": user.full_name,
        "is_creator": user.is_creator,
        "is_approver": user.is_approver,
        "role_label": user.role_label,
    }


def serialize_line_item(item: PurchaseOrderLineItem) -> dict[str, Any]:
    qty = item.quantity
    qty_str = str(int(qty)) if qty == int(qty) else str(qty.normalize())
    return {
        "id": item.id,
        "sku": item.sku,
        "description": item.description,
        "quantity": qty_str,
        "unit_price": paise_to_decimal_str(item.unit_price_paise),
        "unit_price_display": paise_to_inr_display(item.unit_price_paise),
        "line_total": paise_to_decimal_str(item.line_total_paise),
        "line_total_display": paise_to_inr_display(item.line_total_paise),
    }


def serialize_action(action: POAction) -> dict[str, Any]:
    return {
        "id": action.id,
        "actor_id": action.actor_id,
        "actor_username": action.actor_username,
        "action": action.action,
        "remark": action.remark,
        "created_at": _fmt_iso_utc(action.created_at),
        "created_at_display": _fmt_display_ist(action.created_at),
    }


def serialize_po(po: PurchaseOrder, include_details: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": po.id,
        "po_number": po.po_number,
        "po_date": po.po_date.isoformat() if po.po_date else None,
        "po_date_display": format_date_display(po.po_date),
        "vendor_name": po.vendor_name,
        "document_total": paise_to_decimal_str(po.document_total_paise) if po.document_total_paise is not None else None,
        "document_total_display": paise_to_inr_display(po.document_total_paise),
        "calculated_total": paise_to_decimal_str(po.calculated_total_paise),
        "calculated_total_display": paise_to_inr_display(po.calculated_total_paise),
        "totals_match": po.totals_match,
        "extraction_method": po.extraction_method,
        "extraction_note": po.extraction_note,
        "status": po.status,
        "creator_id": po.creator_id,
        "creator_username": po.creator.username if po.creator else None,
        "approver_id": po.approver_id,
        "approver_username": po.approver.username if po.approver else None,
        "rejection_reason": po.rejection_reason,
        "has_pdf": bool(po.pdf_storage_key),
        "pdf_filename": po.pdf_original_filename,
        "created_at": _fmt_iso_utc(po.created_at),
        "created_at_display": _fmt_display_ist(po.created_at),
        "updated_at": _fmt_iso_utc(po.updated_at),
        "updated_at_display": _fmt_display_ist(po.updated_at),
    }
    if include_details:
        data["line_items"] = [serialize_line_item(item) for item in po.line_items]
        data["actions"] = [serialize_action(act) for act in po.actions]
    return data
