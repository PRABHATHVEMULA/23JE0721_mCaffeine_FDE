"""Automated integration and unit tests for Core A, Core B, and Part 1."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# Configure isolated test environment before importing app modules
TEST_DB_PATH = Path("test_po_suite.db")
os.environ["APP_ENV"] = "development"
os.environ["APP_SECRET_KEY"] = "test-secret-key-for-pytest-only"
os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB_PATH}"
os.environ["STORAGE_BACKEND"] = "local"
os.environ["SEED_DEFAULT_PASSWORD"] = "TestPass@2026"

from app.database import Base, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.validation import parse_money_to_paise, parse_po_date  # noqa: E402

SAMPLE_DIR = Path("Assignment")


@pytest.fixture(autouse=True)
def reset_database():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    from app.seed import init_db_and_seed

    init_db_and_seed()
    yield
    Base.metadata.drop_all(bind=engine)


def _login_client(username: str) -> TestClient:
    client = TestClient(app)
    resp = client.post(
        "/api/auth/login",
        json={"identifier": username, "password": os.environ["SEED_DEFAULT_PASSWORD"]},
    )
    assert resp.status_code == 200, resp.text
    return client


def test_money_and_date_parsing():
    assert parse_money_to_paise("₹1,24,500.00") == 12450000
    assert parse_money_to_paise("Rs. 124500") == 12450000
    assert parse_money_to_paise("INR 1,24,500") == 12450000
    assert parse_money_to_paise("124,500") == 12450000

    assert str(parse_po_date("15-11-2026")) == "2026-11-15"
    assert str(parse_po_date("15/11/2026")) == "2026-11-15"
    assert str(parse_po_date("20.11.2026")) == "2026-11-20"
    assert str(parse_po_date("15 Nov 2026")) == "2026-11-15"


def test_health_endpoint():
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["database"] == "connected"


def test_core_a_rbac_and_workflow():
    anon = TestClient(app)
    assert anon.get("/api/pos").status_code == 401
    assert anon.post("/api/pos/1/approve").status_code == 401

    c1 = _login_client("creator1")
    c2 = _login_client("creator2")
    app1 = _login_client("approver1")
    lead1 = _login_client("lead1")

    # approver1 cannot upload or create POs
    with open(SAMPLE_DIR / "sample_1_digital.pdf", "rb") as f:
        r_forbidden_upload = app1.post("/api/pos/upload", files={"file": ("sample_1.pdf", f, "application/pdf")})
    assert r_forbidden_upload.status_code == 403

    # creator1 uploads sample_1_digital.pdf -> DRAFT with L1+L2 extracted
    with open(SAMPLE_DIR / "sample_1_digital.pdf", "rb") as f:
        r_up = c1.post("/api/pos/upload", files={"file": ("sample_1_digital.pdf", f, "application/pdf")})
    assert r_up.status_code == 201, r_up.text
    po1 = r_up.json()["po"]
    po_id = po1["id"]
    assert po1["po_number"] == "PO-2026-001"
    assert po1["po_date"] == "2026-11-15"
    assert po1["po_date_display"] == "15-11-2026"
    assert po1["totals_match"] is True
    assert len(po1["line_items"]) == 5

    # creator2 cannot view or edit creator1's PO
    assert c2.get(f"/api/pos/{po_id}").status_code == 403
    assert c2.post(f"/api/pos/{po_id}/submit").status_code == 403

    # approver1 cannot view creator1's DRAFT or approve a DRAFT
    assert app1.get(f"/api/pos/{po_id}").status_code == 403
    assert app1.post(f"/api/pos/{po_id}/approve").status_code == 409

    # creator1 submits PO
    r_sub = c1.post(f"/api/pos/{po_id}/submit")
    assert r_sub.status_code == 200
    assert r_sub.json()["po"]["status"] == "SUBMITTED"

    # creator1 cannot edit while SUBMITTED, nor approve
    assert c1.put(f"/api/pos/{po_id}", json={"po_number": "PO-2026-001"}).status_code == 409
    assert c1.post(f"/api/pos/{po_id}/approve").status_code == 403

    # approver1 must provide a non-empty rejection reason
    assert app1.post(f"/api/pos/{po_id}/reject", json={"reason": "   "}).status_code == 400
    r_rej = app1.post(f"/api/pos/{po_id}/reject", json={"reason": "Verify vendor GSTIN"})
    assert r_rej.status_code == 200
    assert r_rej.json()["po"]["status"] == "REJECTED"

    # creator1 resubmits after rejection
    r_resub = c1.post(f"/api/pos/{po_id}/submit")
    assert r_resub.status_code == 200
    assert r_resub.json()["po"]["status"] == "SUBMITTED"

    # approver1 approves; second approve returns 409
    r_app = app1.post(f"/api/pos/{po_id}/approve", json={"remark": "Verified"})
    assert r_app.status_code == 200
    assert r_app.json()["po"]["status"] == "APPROVED"
    assert app1.post(f"/api/pos/{po_id}/approve").status_code == 409
    assert app1.post(f"/api/pos/{po_id}/reject", json={"reason": "Too late"}).status_code == 409

    # Action history is append-only and captured all steps
    actions = [a["action"] for a in r_app.json()["po"]["actions"]]
    assert actions == ["CREATED", "SUBMITTED", "REJECTED", "RESUBMITTED", "APPROVED"]

    # Separation of duties: lead1 (Creator + Approver) cannot approve/reject their own PO
    r_lead_po = lead1.post(
        "/api/pos",
        json={
            "po_number": "PO-2026-999",
            "po_date": "2026-11-20",
            "vendor_name": "Own Vendor",
            "document_total": "1000.00",
            "line_items": [
                {"sku": "MC-99", "description": "Test", "quantity": "10", "unit_price": "100.00", "line_total": "1000.00"}
            ],
        },
    )
    assert r_lead_po.status_code == 201
    lead_po_id = r_lead_po.json()["po"]["id"]
    assert lead1.post(f"/api/pos/{lead_po_id}/submit").status_code == 200
    assert lead1.post(f"/api/pos/{lead_po_id}/approve").status_code == 403
    assert lead1.post(f"/api/pos/{lead_po_id}/reject", json={"reason": "Self reject"}).status_code == 403
    # Another approver (approver1) CAN approve lead1's PO
    assert app1.post(f"/api/pos/{lead_po_id}/approve").status_code == 200


def test_part1_mismatch_duplicate_and_garbled_samples():
    c1 = _login_client("creator1")
    c2 = _login_client("creator2")

    # 1. sample_1_digital.pdf creates PO-2026-001
    with open(SAMPLE_DIR / "sample_1_digital.pdf", "rb") as f:
        assert c1.post("/api/pos/upload", files={"file": ("sample_1_digital.pdf", f, "application/pdf")}).status_code == 201

    # 2. sample_3_resent.pdf (same PO-2026-001) is blocked by duplicate check even for creator2, without leaking owner
    with open(SAMPLE_DIR / "sample_3_resent.pdf", "rb") as f:
        r_dup = c2.post("/api/pos/upload", files={"file": ("sample_3_resent.pdf", f, "application/pdf")})
    assert r_dup.status_code == 409
    assert "already exists" in r_dup.json()["detail"].lower()
    assert "creator1" not in r_dup.json()["detail"].lower()

    # 3. sample_2_mismatch.pdf is created as DRAFT with totals_match=False and submit blocked (422)
    with open(SAMPLE_DIR / "sample_2_mismatch.pdf", "rb") as f:
        r_mis = c1.post("/api/pos/upload", files={"file": ("sample_2_mismatch.pdf", f, "application/pdf")})
    assert r_mis.status_code == 201
    mis_po = r_mis.json()["po"]
    assert mis_po["totals_match"] is False
    assert c1.post(f"/api/pos/{mis_po['id']}/submit").status_code == 422

    # Fix printed total to match calculated total (124500.00) and submit succeeds
    r_fixed = c1.post(
        f"/api/pos/{mis_po['id']}/submit",
        json={
            "po_number": mis_po["po_number"],
            "po_date": mis_po["po_date"],
            "vendor_name": mis_po["vendor_name"],
            "document_total": "124500.00",
            "line_items": [
                {
                    "sku": li["sku"],
                    "description": li["description"],
                    "quantity": li["quantity"],
                    "unit_price": li["unit_price"],
                    "line_total": li["line_total"],
                }
                for li in mis_po["line_items"]
            ],
        },
    )
    assert r_fixed.status_code == 200
    assert r_fixed.json()["po"]["status"] == "SUBMITTED"

    # 4. sample_4_garbled.pdf is flagged unreadable_garbled and leaves fields blank for manual entry
    with open(SAMPLE_DIR / "sample_4_garbled.pdf", "rb") as f:
        r_garb = c1.post("/api/pos/upload", files={"file": ("sample_4_garbled.pdf", f, "application/pdf")})
    assert r_garb.status_code == 201
    garb_po = r_garb.json()["po"]
    assert garb_po["extraction_method"] == "unreadable_garbled"
    assert garb_po["po_number"] is None
    assert garb_po["line_items"] == []
    assert any("Line items not checked" in chk["message"] for chk in r_garb.json()["validation"]["checks"])

    # Original PDF can still be downloaded by creator1
    r_pdf = c1.get(f"/api/pos/{garb_po['id']}/pdf")
    assert r_pdf.status_code == 200
    assert r_pdf.headers["content-type"] == "application/pdf"
