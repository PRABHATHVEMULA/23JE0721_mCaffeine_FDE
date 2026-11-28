"""Server-side parsing and business validation checks for Purchase Orders."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import PurchaseOrder

TOLERANCE_PAISE = 100  # ±₹1 tolerance per spec


def parse_money_to_paise(raw_value: str | int | float | Decimal | None) -> int | None:
    """
    Parse currency strings like '₹1,24,500.00', 'Rs. 124500', 'INR 1,24,500', '124,500'
    into integer paise without using floating-point arithmetic.
    """
    if raw_value is None:
        return None
    if isinstance(raw_value, int) and not isinstance(raw_value, bool):
        return raw_value * 100
    if isinstance(raw_value, Decimal):
        return int((raw_value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    text = str(raw_value).strip()
    if not text:
        return None

    # Remove currency prefixes/symbols and commas/spaces
    cleaned = re.sub(r"(?i)\b(?:inr|rs)(?:\.|\b)", "", text)
    cleaned = cleaned.replace("₹", "").replace(",", "").strip()
    if not cleaned or not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", cleaned):
        return None

    try:
        dec = Decimal(cleaned)
    except InvalidOperation:
        return None
    return int((dec * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def parse_decimal_quantity(raw_value: str | int | float | Decimal | None) -> Decimal | None:
    if raw_value is None:
        return None
    text = str(raw_value).replace(",", "").strip()
    if not text or not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", text):
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def paise_to_decimal_str(paise: int | None) -> str:
    if paise is None:
        return ""
    sign = "-" if paise < 0 else ""
    abs_p = abs(paise)
    return f"{sign}{abs_p // 100}.{abs_p % 100:02d}"


def paise_to_inr_display(paise: int | None) -> str:
    """Format paise using Indian numbering system (e.g., ₹2,54,200.00)."""
    if paise is None:
        return "—"
    sign = "-" if paise < 0 else ""
    abs_p = abs(paise)
    rupees = abs_p // 100
    rem = abs_p % 100
    s = str(rupees)
    if len(s) > 3:
        last3 = s[-3:]
        rest = s[:-3]
        groups = []
        while len(rest) > 2:
            groups.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.append(rest)
        s = ",".join(reversed(groups)) + "," + last3
    return f"{sign}₹{s}.{rem:02d}"


def parse_po_date(raw_date: str | date | None) -> date | None:
    """
    Parse dates such as '15-11-2026', '15/11/2026', '15.11.2026', '15 Nov 2026',
    or ISO '2026-11-15'. Assumes day-month-year for ambiguous numeric dates.
    """
    if raw_date is None:
        return None
    if isinstance(raw_date, date) and not isinstance(raw_date, datetime):
        return raw_date

    text = re.sub(r"\s+", " ", str(raw_date).strip())
    if not text:
        return None

    formats = (
        "%Y-%m-%d",
        "%d-%m-%Y",
        "%d/%m/%Y",
        "%d.%m.%Y",
        "%d %b %Y",
        "%d %B %Y",
        "%d-%b-%Y",
        "%d-%B-%Y",
        "%d-%m-%y",
        "%d/%m/%y",
        "%d.%m.%y",
    )
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def format_date_display(d: date | None) -> str:
    """Format ISO date as DD-MM-YYYY for UI display."""
    return d.strftime("%d-%m-%Y") if d else "—"


def normalize_po_number(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = re.sub(r"\s+", "", raw.strip().upper())
    return cleaned or None


@dataclass
class LineItemInput:
    sku: str
    description: str
    quantity: Decimal | None
    unit_price_paise: int | None
    line_total_paise: int | None
    raw_quantity: str = ""
    raw_unit_price: str = ""
    raw_line_total: str = ""


@dataclass
class ValidationReport:
    is_valid_for_submit: bool
    totals_match: bool
    calculated_total_paise: int
    field_errors: dict[str, str] = field(default_factory=dict)
    line_errors: dict[int, dict[str, str]] = field(default_factory=dict)
    checks: list[dict[str, str]] = field(default_factory=list)


def validate_po_data(
    db: Session,
    *,
    po_number: str | None,
    po_date: date | None,
    vendor_name: str | None,
    document_total_paise: int | None,
    line_items: list[LineItemInput],
    exclude_po_id: int | None = None,
) -> ValidationReport:
    """Run all 5 server-side checks from Section 5 of the assignment."""
    field_errors: dict[str, str] = {}
    line_errors: dict[int, dict[str, str]] = {}
    checks: list[dict[str, str]] = []

    norm_po_num = normalize_po_number(po_number)
    clean_vendor = (vendor_name or "").strip()

    # Check 1: Required fields
    missing = []
    if not norm_po_num:
        field_errors["po_number"] = "PO number is required."
        missing.append("PO number")
    if po_date is None:
        field_errors["po_date"] = "Valid PO date is required (DD-MM-YYYY or YYYY-MM-DD)."
        missing.append("PO date")
    if not clean_vendor:
        field_errors["vendor_name"] = "Vendor name is required."
        missing.append("Vendor name")
    if document_total_paise is None or document_total_paise <= 0:
        field_errors["document_total"] = "PO total must be a positive amount."
        missing.append("PO total")

    checks.append(
        {
            "name": "Required fields",
            "status": "pass" if not missing else "fail",
            "message": "All required header fields are present."
            if not missing
            else f"Missing or invalid: {', '.join(missing)}.",
        }
    )

    # Check 2 & 3: Valid numbers & Line maths
    valid_numbers_ok = document_total_paise is not None and document_total_paise > 0
    line_math_ok = True
    calculated_total_paise = 0

    for idx, item in enumerate(line_items):
        errs: dict[str, str] = {}
        if not item.sku.strip():
            errs["sku"] = "SKU is required."
        if item.quantity is None or item.quantity <= 0:
            errs["quantity"] = "Quantity must be positive."
            valid_numbers_ok = False
        if item.unit_price_paise is None or item.unit_price_paise <= 0:
            errs["unit_price"] = "Unit price must be positive."
            valid_numbers_ok = False
        if item.line_total_paise is None or item.line_total_paise <= 0:
            errs["line_total"] = "Line total must be positive."
            valid_numbers_ok = False

        if (
            item.quantity is not None
            and item.quantity > 0
            and item.unit_price_paise is not None
            and item.unit_price_paise > 0
            and item.line_total_paise is not None
        ):
            expected_paise = int(
                (item.quantity * Decimal(item.unit_price_paise)).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
            if abs(expected_paise - item.line_total_paise) > TOLERANCE_PAISE:
                errs["line_total"] = (
                    f"Line maths mismatch: qty × price = {paise_to_inr_display(expected_paise)}, "
                    f"but line total is {paise_to_inr_display(item.line_total_paise)}."
                )
                line_math_ok = False
            calculated_total_paise += item.line_total_paise
        elif item.line_total_paise is not None and item.line_total_paise > 0:
            calculated_total_paise += item.line_total_paise

        if errs:
            line_errors[idx] = errs

    checks.append(
        {
            "name": "Valid numbers",
            "status": "pass" if valid_numbers_ok and not any(
                k in e for e in line_errors.values() for k in ("quantity", "unit_price", "line_total")
            ) else "fail",
            "message": "All quantities, unit prices, and totals are valid positive numbers."
            if valid_numbers_ok
            else "One or more numeric fields are missing or non-positive.",
        }
    )

    if not line_items:
        checks.append(
            {
                "name": "Line maths",
                "status": "warn",
                "message": "Line items not checked (no line items entered).",
            }
        )
    else:
        checks.append(
            {
                "name": "Line maths",
                "status": "pass" if line_math_ok else "fail",
                "message": "Every line item satisfies qty × unit price = line total (within ₹1)."
                if line_math_ok
                else "One or more line items fail qty × unit price = line total.",
            }
        )

    # Check 4: PO maths
    totals_match = False
    if not line_items:
        checks.append(
            {
                "name": "PO maths",
                "status": "warn",
                "message": "Line items not checked — add line items to verify the PO total.",
            }
        )
    elif document_total_paise is None:
        checks.append(
            {
                "name": "PO maths",
                "status": "fail",
                "message": "Cannot verify PO total because printed PO total is missing.",
            }
        )
    else:
        diff = abs(calculated_total_paise - document_total_paise)
        if diff <= TOLERANCE_PAISE:
            totals_match = True
            checks.append(
                {
                    "name": "PO maths",
                    "status": "pass",
                    "message": (
                        f"Line items sum ({paise_to_inr_display(calculated_total_paise)}) "
                        f"matches PO total ({paise_to_inr_display(document_total_paise)})."
                    ),
                }
            )
        else:
            field_errors["document_total"] = (
                f"PO total mismatch: line items sum to {paise_to_inr_display(calculated_total_paise)}, "
                f"but PO total is {paise_to_inr_display(document_total_paise)}."
            )
            checks.append(
                {
                    "name": "PO maths",
                    "status": "fail",
                    "message": field_errors["document_total"],
                }
            )

    # Check 5: No duplicate PO numbers (without leaking whose PO it is)
    duplicate_found = False
    if norm_po_num:
        stmt = select(PurchaseOrder.id).where(PurchaseOrder.po_number == norm_po_num)
        if exclude_po_id is not None:
            stmt = stmt.where(PurchaseOrder.id != exclude_po_id)
        existing_id = db.scalar(stmt)
        if existing_id is not None:
            duplicate_found = True
            field_errors["po_number"] = f"PO number {norm_po_num} already exists."

    checks.append(
        {
            "name": "No duplicates",
            "status": "fail" if duplicate_found else "pass",
            "message": f"PO number {norm_po_num} already exists."
            if duplicate_found
            else "PO number is unique.",
        }
    )

    is_valid_for_submit = (
        not field_errors
        and not line_errors
        and valid_numbers_ok
        and line_math_ok
        and not duplicate_found
        and (totals_match if line_items else True)
    )

    return ValidationReport(
        is_valid_for_submit=is_valid_for_submit,
        totals_match=totals_match,
        calculated_total_paise=calculated_total_paise,
        field_errors=field_errors,
        line_errors=line_errors,
        checks=checks,
    )
