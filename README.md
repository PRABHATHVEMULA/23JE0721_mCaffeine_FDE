# 23JE0721_mCaffeine_FDE — PEP Brands Purchase Order Portal

- **Name:** Prabhath Vemula
- **Admission Number:** `23JE0721`
- **Live URL:** [https://two3je0721-mcaffeine-fde.onrender.com](https://two3je0721-mcaffeine-fde.onrender.com) (Health: [`/health`](https://two3je0721-mcaffeine-fde.onrender.com/health))
- **GitHub Repo:** [https://github.com/PRABHATHVEMULA/23JE0721_mCaffeine_FDE](https://github.com/PRABHATHVEMULA/23JE0721_mCaffeine_FDE)

---

## 1. Live Test Logins

All accounts are seeded idempotently on startup (`app/seed.py`) using `SEED_DEFAULT_PASSWORD` (configured to `TestPass@2026` on the live deployment; falls back to `PepBrands@2026` if unset locally):

| Username | Password | Role | Capabilities |
|---|---|---|---|
| `creator1` | `TestPass@2026` | Creator (Ops Exec 1) | Upload PDFs, create/edit/submit own POs |
| `creator2` | `TestPass@2026` | Creator (Ops Exec 2) | Upload PDFs, create/edit/submit own POs |
| `approver1` | `TestPass@2026` | Approver (Finance Mgr) | View submitted/decided POs, approve or reject with reason |
| `lead1` | `TestPass@2026` | Creator + Approver | Create own POs & approve others' POs (cannot self-approve) |

---

## 2. Part 1 Scope & Sample Data

Both **L1 (Header Extraction)** and **L2 (Line Item Extraction)** plus all **5 server-side validation checks** are implemented. Sample PDFs from `Assignment/` are uploaded directly via the UI or tested automatically via `tests/test_po_workflow.py` (`pytest -q`):

| Sample File | Readable? | Outcome |
|---|---|---|
| `Assignment/sample_1_digital.pdf` | Yes (`text_layer`) | Extracts PO-2026-001, 5 line items (incl. multi-line `MC-027`), all 5 checks PASS |
| `Assignment/sample_2_mismatch.pdf` | Yes (`text_layer`) | Extracts 3 items; flags `PO maths FAIL` (`₹1,24,500` vs `₹1,42,500` printed); submit blocked (`422`) until fixed |
| `Assignment/sample_3_resent.pdf` | Yes (`text_layer`) | Blocked by duplicate PO check (`409 Conflict`) when `PO-2026-001` already exists |
| `Assignment/sample_4_garbled.pdf` | No (`unreadable_garbled`) | Flagged as unreadable; PDF stored, clean manual entry form presented |

---

## 3. Architecture & Request Journey

```mermaid
flowchart TD
    Browser["Browser (Jinja2 + Tailwind CSS)"] -- "HTTPS + HttpOnly Cookie" --> Render["Render Web Service\n(FastAPI + Uvicorn)"]
    Render -- "SQLAlchemy 2 + pg8000 (SSL)" --> SupabaseDB[("Supabase PostgreSQL\n(Transaction Pooler :6543)")]
    Render -- "HTTPS REST (Service Role Key)" --> SupabaseStorage[("Supabase Storage\nPrivate Bucket: po-documents")]
```

**Request Journey (Upload → Validation → Approval):**
1. **Upload (`POST /upload` or `/api/pos/upload`):** `ensure_can_create_po` verifies Creator role; enforces ≤5 MB limit; `extract_po_from_pdf` extracts text via `pypdf` / `pdfminer.six` and runs readability + L1/L2 parsing.
2. **Validation & Storage:** `validate_po_data` runs all 5 checks (Required fields, Valid positive numbers, Line maths `qty × unit_price = line_total` within ±₹1, PO total maths within ±₹1, Duplicate PO check). Original PDF bytes are uploaded to Supabase Storage (`po-documents`), and a `DRAFT` PO + `CREATED` `POAction` are saved.
3. **Submit (`POST /pos/{id}/submit`):** Verifies ownership (`ensure_can_submit_po`), re-runs all 5 checks server-side (`422` if invalid), atomically transitions `DRAFT`/`REJECTED → SUBMITTED`, and logs `SUBMITTED`/`RESUBMITTED`.
4. **Decision (`POST /pos/{id}/approve` or `/reject`):** `ensure_can_decide_po` blocks non-approvers and self-approval (`403`). Atomic `UPDATE ... WHERE status='SUBMITTED'` transitions to `APPROVED` or `REJECTED` (non-empty reason required, `400` if blank) and appends to `po_actions`. `APPROVED` is terminal (`409` on repeat attempts).

---

## 4. Readable vs Unreadable PDF Detection & OCR Path

In `app/pdf_parser.py`, `assess_text_readability(text)` classifies extracted text before parsing:
- **Empty / Scanned (`unreadable_scan`):** Triggered if extracted non-whitespace text has `< 30` characters.
- **Garbled Font Encoding (`unreadable_garbled`):** Triggered when the ratio of broken ToUnicode CMap characters (`_GARBLED_CHARS` such as `×÷¿«°±...`) is high or alphanumeric/PO keyword density (`purchase`, `order`, `po`, `vendor`, `total`, `sku`, etc.) is too low. Unreadable PDFs never auto-populate corrupted data and instead prompt manual entry.
- **How I would add OCR:** Render pages to PNGs via `pypdfium2` (no system Poppler dependency) and run `pytesseract.image_to_string()` when `assess_text_readability()` returns `unreadable_scan` or `unreadable_garbled`, feeding the OCR text back through the same regex/line-item extractor with an `"ocr_fallback"` extraction badge.

---

## 5. HTTP Status Choices & Permission Guard Locations

| Code | Meaning in This App | Where Enforced |
|---|---|---|
| **401** | Unauthenticated (missing/expired/tampered session cookie) | `app/auth.py` → `get_current_user` (web & API routes) |
| **403** | Authenticated but forbidden (Approver uploading/editing, Creator approving, non-owner viewing `DRAFT`, or Creator approving/rejecting own PO) | `app/auth.py` → `ensure_can_create_po`, `ensure_can_view_po`, `ensure_can_edit_po`, `ensure_can_submit_po`, `ensure_can_decide_po` |
| **404** | PO ID does not exist | `app/services.py` → `get_po_or_404` (note: unauthorized views on existing POs return `403`, never `404`) |
| **409 / 422** | Duplicate PO number or invalid state transition (`409`); failed math/required validation on submit (`422`) | `app/services.py` → `submit_po`, `approve_po`, `reject_po`, `_commit_with_duplicate_guard` |

---

## 6. Key Decisions, Libraries & Starter Template

- **Starter Template:** None — built from scratch.
- **Integer Paise Arithmetic (`BigInteger`):** All currency amounts are parsed via `Decimal` into integer paise (`1 INR = 100 paise`) in `app/validation.py` to eliminate floating-point rounding drift.
- **Libraries:** `fastapi`, `uvicorn`, `jinja2`, `sqlalchemy` + `pg8000` (pure-Python PostgreSQL driver compatible with Supabase Transaction Pooler), `bcrypt` + `itsdangerous` (HMAC signed HttpOnly cookies), `httpx` (Supabase Storage REST API), `pypdf` + `pdfminer.six`, Tailwind CSS CDN.

---

## 7. Running Locally

```bash
git clone https://github.com/PRABHATHVEMULA/23JE0721_mCaffeine_FDE.git
cd 23JE0721_mCaffeine_FDE
python -m venv .venv
.venv\Scripts\activate          # Windows (or source .venv/bin/activate on macOS/Linux)
pip install -r requirements.txt
cp .env.example .env            # Configure DATABASE_URL / STORAGE_BACKEND=local for dev
uvicorn app.main:app --reload --port 8000
```

Run the automated test suite:
```bash
pytest -q
```

---

## 8. Known Limitations & Next Steps

- **Render Free Tier Cold Start:** The free web service spins down after 15 minutes of inactivity (~50s wake-up on the first request).
- **No OCR Pipeline Yet:** Scanned or garbled PDFs safely fall back to manual entry rather than running Tesseract OCR.
- **Schema Management:** Uses `Base.metadata.create_all` at startup; production scaling should introduce Alembic migrations and background job queues for large PDF batches.

---

## 9. Screenshots & AI Session

| Login Screen | Creator Dashboard |
|---|---|
| ![Login](docs/screenshots/01_login.png) | ![Creator Dashboard](docs/screenshots/02_creator_dashboard.png) |

| Clean Manual PO Form | Rejected PO & 5 Validation Checks |
|---|---|
| ![Manual PO](docs/screenshots/03_fresh_manual_po.png) | ![Rejected PO](docs/screenshots/04_rejected_po.png) |

| Approved PDF PO (`sample_1_digital.pdf`) | Approver Dashboard (`@approver1`) |
|---|---|
| ![Approved PO](docs/screenshots/05_approved_pdf_po.png) | ![Approver Dashboard](docs/screenshots/06_approver_dashboard.png) |

- **AI Transcript:** Complete unedited session export in [`/ai-session/transcript.md`](./ai-session/transcript.md) and summary in [`/ai-session/README.md`](./ai-session/README.md).
