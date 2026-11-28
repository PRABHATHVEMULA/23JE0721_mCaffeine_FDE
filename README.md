# 23JE0721_mCaffeine_FDE
## PEP Brands Purchase Order Portal — FDE Technical Assignment

> **Live URL:** *(added after deployment)*  
> **Submitted by:** Prabhath Vemula · 23JE0721  
> **Assignment:** PEP Brands Forward Deployed Engineer Technical Assignment  
> **Stack:** Python 3.12 · FastAPI · Jinja2 · Tailwind CSS · PostgreSQL (Supabase) · Supabase Storage · Render

---

## Test Logins

| Username | Password | Role |
|----------|----------|------|
| `creator1` | `PepBrands@2026` | Creator (Ops Executive 1) |
| `creator2` | `PepBrands@2026` | Creator (Ops Executive 2) |
| `approver1` | `PepBrands@2026` | Approver (Finance Manager) |
| `lead1` | `PepBrands@2026` | Creator + Approver (Ops & Finance Lead) |

---

## Architecture

```mermaid
flowchart TD
    Browser["Browser (Jinja2 UI)"] -- "HTTPS" --> Render["Render Web Service\n(FastAPI + Uvicorn)"]
    Render -- "SQLAlchemy + pg8000\nSSL" --> Supabase_DB[("Supabase\nPostgreSQL")]
    Render -- "HTTPS REST\nService Role Key" --> Supabase_Storage[("Supabase Storage\nPrivate Bucket")]
    Render -- "Session Cookie\n(itsdangerous HMAC)" --> Browser
```

### Component Map

| Layer | Technology | Purpose |
|-------|-----------|---------|
| Web Server | FastAPI + Uvicorn | REST API + Server-rendered HTML |
| Templates | Jinja2 + Tailwind CSS CDN | Role-aware UI; no frontend build step |
| Auth | `bcrypt` + `itsdangerous` signed cookies | Stateless session tokens; HttpOnly, SameSite=Lax |
| ORM | SQLAlchemy 2.x | Models, migrations via `create_all` |
| Database | Supabase PostgreSQL (pg8000 pure-Python driver) | POs, users, line items, audit log |
| File Storage | Supabase Storage (private bucket) | Original PDF files; 5-min signed URLs for download |
| PDF Parsing | `pypdf` + `pdfminer.six` | Digital text-layer extraction (L1 + L2) |
| Deployment | Render free tier | Auto-deploy from GitHub `main` branch |

---

## Request Journey — PDF Upload → Approval

```
Creator uploads PDF (≤5 MB)
  ↓
FastAPI [POST /upload]
  ↓ ensure_can_create_po() → 403 if not Creator
  ↓ assess_text_readability() → flag garbled/scanned PDFs
  ↓ extract_po_from_pdf() → PO number, date, vendor, total, 5 line items
  ↓ validate_po_data():
      • Required fields check
      • Positive valid numbers check  
      • Line maths: qty × unit_price = line_total (±₹1 tolerance)
      • PO maths: Σ(line_totals) = printed PO total (±₹1 tolerance)
      • No duplicate PO number (DB unique constraint + app-layer check)
  ↓ StorageService.upload_pdf() → Supabase private bucket
  ↓ PurchaseOrder created (status=DRAFT) + POAction("CREATED") appended
  ↓ Redirect → /pos/{id} (editable review form)

Creator reviews extracted fields → edits → Submit for Approval
  ↓
FastAPI [POST /pos/{id}/submit]
  ↓ ensure_can_submit_po() → 403 if not the PO's creator
  ↓ validate_po_data() re-run server-side → 422 if any check fails
  ↓ Atomic UPDATE WHERE status IN ('DRAFT','REJECTED') → SUBMITTED
  ↓ POAction("SUBMITTED") appended

Approver sees SUBMITTED PO in dashboard
  ↓
FastAPI [POST /pos/{id}/approve OR /reject]
  ↓ ensure_can_decide_po():
      • 403 if not Approver
      • 403 if approver is the same user who created the PO (separation of duties)
      • 409 if PO is not SUBMITTED
  ↓ Atomic UPDATE WHERE status='SUBMITTED' → APPROVED or REJECTED
  ↓ rejection requires non-empty reason (400 if blank)
  ↓ POAction("APPROVED"/"REJECTED") appended
  ↓ APPROVED is terminal — no further edits or re-approvals
```

---

## Core A — Auth & RBAC (25 marks)

| Rule | Enforcement Location |
|------|---------------------|
| Login required for all routes | `get_current_user` FastAPI dependency → 401 |
| Creators see only their own DRAFTs/REJECTEDs | `list_visible_pos()` SQL filter |
| Approvers see all SUBMITTED/APPROVED/REJECTED | `list_visible_pos()` SQL filter |
| Approvers cannot edit PO contents | `ensure_can_edit_po()` → 403 |
| Nobody approves/rejects their own PO | `ensure_can_decide_po()` checks `po.creator_id == user.id` → 403 |
| Rejection requires non-empty reason | `reject_po()` checks `clean_reason` → 400 |
| APPROVED is final | Atomic `UPDATE WHERE status='SUBMITTED'` → 409 on second attempt |
| Append-only audit log | `POAction` rows inserted, never updated or deleted |

All rules enforced server-side — verified against direct API `curl` calls, not just UI.

---

## Core B — Deployment & Storage (20 marks)

- **Hosting:** Render free tier (auto-deploy from GitHub main)
- **Database:** Supabase PostgreSQL — DB-level `UNIQUE` constraint on `po_number`
- **Object Storage:** Supabase Storage private bucket `po-documents` — 5-min signed URLs
- **Health:** `GET /health` → `{"status":"ok","database":"connected"}`
- **Logging:** Structured UTC timestamps to stdout — no stack traces exposed to clients
- **Secrets:** All via environment variables — `.env.example` committed, `.env` gitignored

---

## Part 1 — PDF Reading & Checks (15 marks)

### L1 — Header Extraction
Extracts: `PO Number`, `PO Date`, `Vendor Name`, `PO Total` from digital text layer.  
Handles varied formats: `PO Number`, `P.O. #`, `Order No.`; dates as `DD-MM-YYYY`, `DD.MM.YYYY`, `DD Mon YYYY`; currencies as `₹`, `INR`, `Rs.`

### L2 — Line Item Extraction
Extracts per-row: `SKU`, `Description`, `Qty`, `Unit Price`, `Line Total`.  
Handles multi-line wrapped descriptions (e.g. `MC-027` in sample_1).

### Sample PDF Outcomes

| File | Readable | Outcome |
|------|----------|---------|
| `sample_1_digital.pdf` | ✅ | 5 line items extracted; all checks PASS; ready to submit |
| `sample_2_mismatch.pdf` | ✅ | 3 items extracted; PO maths FAIL (₹1,24,500 vs ₹1,42,500 printed); submit blocked |
| `sample_3_resent.pdf` | ✅ | Duplicate PO-2026-001; rejected with 409 when first PO exists |
| `sample_4_garbled.pdf` | ❌ | Flagged `unreadable_garbled`; blank form for manual entry |

---

## Running Locally

```bash
# 1. Clone
git clone https://github.com/PRABHATHVEMULA/23JE0721_mCaffeine_FDE
cd 23JE0721_mCaffeine_FDE

# 2. Create virtual environment
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # Mac/Linux

# 3. Install dependencies
pip install -r requirements.txt

# 4. Configure environment
cp .env.example .env
# Edit .env — set DATABASE_URL, SUPABASE_* vars, APP_SECRET_KEY

# 5. Run
uvicorn app.main:app --reload --port 8000
# App available at http://localhost:8000
```

---

## Project Structure

```
app/
├── main.py          # FastAPI app factory, middleware, error handlers
├── config.py        # Settings from env vars
├── database.py      # SQLAlchemy engine, session, /health DB check
├── models.py        # ORM: User, PurchaseOrder, LineItem, POAction
├── auth.py          # bcrypt hashing, session tokens, RBAC guards
├── services.py      # Business logic: create/edit/submit/approve/reject PO
├── validation.py    # 5 server-side checks, paise arithmetic, date parsing
├── pdf_parser.py    # Garbled detection, L1 header + L2 line item extraction
├── storage.py       # Supabase Storage + local dev fallback
├── schemas.py       # Pydantic request/response models + serializers
├── seed.py          # Idempotent 4-user seed on startup
├── api_routes.py    # REST API endpoints (/api/*)
├── web_routes.py    # Server-rendered HTML routes
└── templates/       # Jinja2 templates (base, login, dashboard, po_detail, error)
tests/
└── test_po_workflow.py  # Integration tests (Core A rules, PDF samples, checks)
.env.example         # Environment variable template (no secrets)
render.yaml          # Render deployment config
Dockerfile           # For alternative container deployment
requirements.txt
```

---

## AI Session

The full AI conversation used to build this project is exported in [`/ai-session/`](./ai-session/).
