"""Digital PDF text-layer inspection, garbled detection, and PO extraction (L1 + L2)."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from pdfminer.high_level import extract_text as pdfminer_extract_text
from pypdf import PdfReader

from app.validation import (
    LineItemInput,
    normalize_po_number,
    parse_decimal_quantity,
    parse_money_to_paise,
    parse_po_date,
)

# Characters typical of broken ToUnicode CMaps / font encoding corruption
_GARBLED_CHARS = set("×÷¿«°±§¨¤¬¶´®¸»¦¥¢£¡ªºµ¹²³")
_PO_KEYWORDS = {
    "purchase",
    "order",
    "po",
    "vendor",
    "supplier",
    "total",
    "date",
    "qty",
    "quantity",
    "sku",
    "amount",
    "price",
    "rate",
    "description",
    "gstin",
}

_LINE_ITEM_RE = re.compile(
    r"^(?:\d+\s+)?"  # Optional Sr. number
    r"([A-Za-z0-9]{1,8}[-_]?[0-9]{2,6}[A-Za-z0-9\-]*)\s+"  # SKU
    r"(.+?)\s+"  # Description
    r"([0-9,]+(?:\.[0-9]+)?)\s+"  # Quantity
    r"((?:₹|Rs\.?|INR)?\s*[0-9,]+(?:\.[0-9]{1,2})?)\s+"  # Unit price
    r"((?:₹|Rs\.?|INR)?\s*[0-9,]+(?:\.[0-9]{1,2})?)\s*$",  # Line amount
    re.IGNORECASE,
)

_TABLE_HEADER_RE = re.compile(r"\b(?:sku|item\s*code)\b.*\b(?:qty|quantity)\b", re.IGNORECASE)
_TABLE_END_RE = re.compile(
    r"^(?:po\s*total|grand\s*total|total\s*amount|sub\s*total|terms\s*:|notes\s*:|authorised\s*signatory|amount\s*in\s*words)",
    re.IGNORECASE,
)


@dataclass
class ExtractedPO:
    readable: bool
    extraction_method: str  # "text_layer" | "unreadable_scan" | "unreadable_garbled"
    message: str
    po_number: str | None = None
    po_date: date | None = None
    vendor_name: str | None = None
    document_total_paise: int | None = None
    line_items: list[LineItemInput] = field(default_factory=list)
    raw_text_preview: str = ""


def assess_text_readability(text: str) -> tuple[bool, str, str]:
    """
    Decide whether extracted PDF text is usable digital text, an empty/scanned PDF,
    or a garbled font-encoded text layer (like sample_4_garbled.pdf).
    """
    stripped = (text or "").strip()
    if len(stripped) < 30:
        return (
            False,
            "unreadable_scan",
            "No usable text layer was found (this looks like a scanned or image-only PDF). Please enter the PO details manually.",
        )

    non_ws = [ch for ch in stripped if not ch.isspace()]
    if not non_ws:
        return (
            False,
            "unreadable_scan",
            "No readable characters found in PDF. Please enter the PO details manually.",
        )

    garbled_count = sum(1 for ch in non_ws if ch in _GARBLED_CHARS or ord(ch) > 0x2600 and ch != "₹")
    # Allow standard ASCII printable characters plus Rupee symbol ₹
    standard_count = sum(1 for ch in non_ws if (32 <= ord(ch) <= 126) or ch == "₹")

    garbled_ratio = garbled_count / len(non_ws)
    standard_ratio = standard_count / len(non_ws)

    words = re.findall(r"[A-Za-z]{2,}", stripped.lower())
    keyword_hits = sum(1 for w in words if w in _PO_KEYWORDS)

    if garbled_ratio > 0.08 or standard_ratio < 0.80 or keyword_hits == 0:
        return (
            False,
            "unreadable_garbled",
            "This PDF's text layer appears garbled or unreadable. Please enter the PO details manually instead of relying on corrupted text.",
        )

    return True, "text_layer", "Digital text layer extracted successfully."


def _extract_raw_text(pdf_bytes: bytes) -> str:
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        pages_text = [(page.extract_text() or "") for page in reader.pages]
        combined = "\n".join(pages_text).strip()
        if combined:
            return combined
    except Exception:
        pass

    try:
        return (pdfminer_extract_text(io.BytesIO(pdf_bytes)) or "").strip()
    except Exception:
        return ""


def _parse_header_fields(text: str) -> tuple[str | None, date | None, str | None, int | None]:
    po_number = None
    po_date = None
    vendor_name = None
    document_total_paise = None

    # PO Number across label variants: "PO Number", "Purchase Order No.", "Order No.", "P.O. #"
    m_num = re.search(
        r"(?:PO\s*Number|Purchase\s*Order\s*No\.?|Order\s*No\.?|P\.O\.?\s*#)\s*[:\-]?\s*([A-Z0-9][A-Z0-9\-\/]+)",
        text,
        re.IGNORECASE,
    )
    if m_num:
        po_number = normalize_po_number(m_num.group(1))

    # PO Date across date formats
    m_date = re.search(
        r"(?:PO\s*Date|Order\s*Date|Date)\s*[:\-]?\s*([0-9]{1,2}[\-\/\.\s]+(?:[0-9]{1,2}|[A-Za-z]{3,9})[\-\/\.\s]+[0-9]{2,4}|[0-9]{4}-[0-9]{2}-[0-9]{2})",
        text,
        re.IGNORECASE,
    )
    if m_date:
        po_date = parse_po_date(m_date.group(1))

    # Vendor / Supplier name
    m_vendor = re.search(r"^\s*(?:Vendor|Supplier)\s*[:\-]?\s*(.+)$", text, re.IGNORECASE | re.MULTILINE)
    if m_vendor:
        candidate = m_vendor.group(1).strip()
        # Strip right-hand column labels if pypdf merged columns onto one line
        candidate = re.split(r"\s+(?:Delivery|Payment|Ship\s*To|Deliver\s*To)\s*:", candidate, flags=re.IGNORECASE)[0]
        vendor_name = candidate.strip() or None

    # Document Total ("PO TOTAL", "Grand Total", "Total Amount")
    m_total = re.search(
        r"(?:PO\s*TOTAL|Grand\s*Total|Total\s*Amount)\s*[:\-]?\s*((?:₹|Rs\.?|INR)?\s*[0-9,]+(?:\.[0-9]{1,2})?)",
        text,
        re.IGNORECASE,
    )
    if m_total:
        document_total_paise = parse_money_to_paise(m_total.group(1))

    return po_number, po_date, vendor_name, document_total_paise


def _parse_line_items(text: str) -> list[LineItemInput]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    items: list[LineItemInput] = []
    in_table = False

    for line in lines:
        if not in_table:
            if _TABLE_HEADER_RE.search(line):
                in_table = True
            continue

        if _TABLE_END_RE.match(line):
            break

        m = _LINE_ITEM_RE.match(line)
        if m:
            sku, desc, qty_raw, price_raw, total_raw = m.groups()
            items.append(
                LineItemInput(
                    sku=sku.strip(),
                    description=desc.strip(),
                    quantity=parse_decimal_quantity(qty_raw),
                    unit_price_paise=parse_money_to_paise(price_raw),
                    line_total_paise=parse_money_to_paise(total_raw),
                    raw_quantity=qty_raw.strip(),
                    raw_unit_price=price_raw.strip(),
                    raw_line_total=total_raw.strip(),
                )
            )
        elif items and not re.search(r"^(?:page\s+\d+|gstin|terms|notes)\b", line, re.IGNORECASE):
            # Wrapped description line belonging to the previous SKU row
            items[-1].description = f"{items[-1].description} {line}".strip()

    return items


def extract_po_from_pdf(pdf_bytes: bytes) -> ExtractedPO:
    """Validate PDF signature, assess text-layer quality, and extract L1+L2 PO fields."""
    if not pdf_bytes.startswith(b"%PDF-"):
        raise ValueError("Uploaded file is not a valid PDF document.")

    text = _extract_raw_text(pdf_bytes)
    readable, method, msg = assess_text_readability(text)
    if not readable:
        return ExtractedPO(
            readable=False,
            extraction_method=method,
            message=msg,
            raw_text_preview=text[:200],
        )

    po_number, po_date, vendor_name, document_total_paise = _parse_header_fields(text)
    line_items = _parse_line_items(text)

    return ExtractedPO(
        readable=True,
        extraction_method=method,
        message=msg,
        po_number=po_number,
        po_date=po_date,
        vendor_name=vendor_name,
        document_total_paise=document_total_paise,
        line_items=line_items,
        raw_text_preview=text[:400],
    )
