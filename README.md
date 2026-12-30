# Intelligent Grievance Redressal System (HackFusion 4.0)

Agentic AI-powered Intelligent Grievance Redressal System built with React 19 + TypeScript + Vite and FastAPI + PostgreSQL / SQLite, LangGraph orchestration, deterministic policy guardrails, RAG knowledge retrieval, autonomous routing, and human-in-the-loop officer/admin workflows.

---

## Key Capabilities

- **Multilingual Citizen Intake:** Text, voice, and multi-image evidence upload (up to 5 JPEG/PNG/WebP photos, 5 MB each) with multimodal hints, safe probabilistic provenance/risk assessment (inconclusive/flagged images never auto-reject complaints), and 6-language UI (`en`, `hi`, `mr`, `hi-Latn`, `gu`, `ur` with RTL support).
- **Deterministic Policy & Autonomous Routing:** Category Master source-of-truth guardrails (`category_policy.py`), sensitive & identity-hiding flags, SLA tracking, and autonomous department/officer assignment with Admin exception overrides.
- **Officer & Admin Portals:** Separate Citizen (`/citizen`), Officer (`/officer`), and Admin (`/admin`) portals backed by Argon2id + HS256 JWT + persisted HttpOnly refresh tokens (`/api/v1/auth/refresh`), case notes, evidence attachments, AI investigation recommendations, LangGraph workflow orchestration, and evaluation/observability.

---

## Prerequisites

- **Python:** `3.12+`
- **Node.js / npm:** `Node 22+` (verified on `v24.13.1` / `npm 11.8.0`)
- **PostgreSQL:** `16+` / `18.x` (optional if using isolated local SQLite dev mode)
- **Git:** `2.40+`

---

## Quick Start (Clone-Ready Setup)

### 1. Clone & Configure Environment

```bash
git clone <YOUR_GITHUB_REPO_URL>
cd grievance-redressal-system
cp .env.example .env
```

Windows PowerShell:

```powershell
Copy-Item .env.example .env
```

Edit `.env` at the repository root and set a strong `JWT_SECRET_KEY` (at least 32 characters):

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Optional: set `GEMINI_API_KEY` for live Gemini LLM/ASR/multimodal calls (the app falls back safely to deterministic/mock paths when absent or in offline tests).

---

### 2. Backend Setup

#### Windows PowerShell

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

#### Linux / macOS / WSL

```bash
cd backend
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
```

---

### 3. Database Setup (Choose One Mode)

#### Option A — Quick Local SQLite Mode (Recommended for Local Evaluation)

Creates an isolated SQLite database (`backend/local_sqlite_test.db`), runs all Alembic migrations (`0001`–`0027`), ingests synthetic datasets (`20` departments, `30` categories, `800` historical cases) + Markdown SOPs, and seeds local test accounts:

Windows PowerShell:

```powershell
cd backend
$env:GRS_DB_MODE="sqlite"
.\.venv\Scripts\python.exe -m app.cli.init_sqlite_dev
```

Linux / macOS / WSL:

```bash
cd backend
GRS_DB_MODE=sqlite ./.venv/bin/python -m app.cli.init_sqlite_dev
```

#### Option B — PostgreSQL Mode

1. Set `GRS_DB_MODE=auto` and `DATABASE_URL=postgresql+psycopg://<user>:<password>@127.0.0.1:5432/<db_name>` in `.env`.
2. Run migrations from `backend/`:

```bash
alembic upgrade head
```

3. Ingest synthetic datasets & bootstrap the first Admin account:

```bash
python -m app.ingestion.cli
python -m app.cli.bootstrap_admin --email admin@example.com --full-name "System Admin"
```

---

### 4. Local SQLite Seeded Demo Accounts

When initialized via `app.cli.init_sqlite_dev` (`GRS_DB_MODE=sqlite`), these local-only test accounts are available:

| Role | Email | Password | Notes |
|---|---|---|---|
| **Admin** | `admin@local.test` | `LocalAdminPass!123` | Login via `/official-login` |
| **Citizen** | `citizen@local.test` | `LocalCitizenPass!123` | Login via `/login` (or self-register at `/register`) |
| **Officer (D002 Water)** | `shrikant.d002@local.test` | `LocalOfficerPass!123` | Designated Duty Officer |
| **Officer (D002 Water)** | `officer2.d002@local.test` | `LocalOfficerPass!123` | Secondary D002 Officer |
| **Officer (D001 PWD)** | `pwd.d001@local.test` | `LocalOfficerPass!123` | Designated Duty Officer |
| **Officer (D005 Elec)** | `elec.d005@local.test` | `LocalOfficerPass!123` | Sensitive-case cleared |

> **Never commit real credentials or database dumps.** These accounts exist only in the local SQLite dev seed script.

---

### 5. Run the Application

#### Start Backend (`http://localhost:8000`)

Windows PowerShell (SQLite mode):

```powershell
cd backend
$env:GRS_DB_MODE="sqlite"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
```

Linux / macOS / WSL (SQLite mode):

```bash
cd backend
GRS_DB_MODE=sqlite ./.venv/bin/python -m uvicorn app.main:app --reload --port 8000
```

- Health check: `GET http://localhost:8000/health`
- Interactive OpenAPI docs: `http://localhost:8000/docs`

#### Start Frontend (`http://localhost:5173`)

```bash
cd frontend
npm ci
npm run dev
```

---

## Evidence File Storage

- Uploaded citizen & officer evidence files are stored locally under `data/evidence/<grievance_id>/` (created automatically at runtime; ignored by Git).
- Limits: up to **5 images per upload**, **5 MB per image**, validated by magic bytes (`image/jpeg`, `image/png`, `image/webp`).

---

## Running Tests & Quality Checks

### Backend (`backend/`)

```bash
pytest -q
```

### Frontend (`frontend/`)

```bash
npm run lint
npx tsc -b --noEmit
npm run build
npx vitest run --maxWorkers=1
```

---

## Troubleshooting

- **`JWT_SECRET_KEY` error on startup:** Ensure `.env` exists at the repository root and `JWT_SECRET_KEY` is at least 32 characters.
- **`alembic` or login hits PostgreSQL instead of SQLite:** Set `GRS_DB_MODE=sqlite` in your shell (or `.env`) before running `uvicorn` or CLI scripts.
- **CORS or cookie refresh issues locally:** Keep frontend on `http://localhost:5173` and backend on `http://localhost:8000`, and leave `AUTH_COOKIE_SECURE` unset (or `false`) for local HTTP.
- **`pgvector` unavailable locally:** Knowledge Base retrieval automatically falls back to lexical/keyword FTS (`KEYWORD_ONLY_PGVECTOR_UNAVAILABLE`) without crashing.
- **Login returns `HTTP 500` after pulling latest code:** Run `pip install -r requirements.txt` and `alembic upgrade head` inside `backend/` so migrations `0025` (`citizen_email_otp`), `0026` (`staff_totp_mfa`), and `0027` (`ext6_recurring_hotspots`) are applied to your database.
- **Resend `403` sandbox error (`only send testing emails`):** Resend's free `onboarding@resend.dev` sender only delivers to the Resend account owner's email until a custom domain is verified. Locally, switch to `EMAIL_PROVIDER=smtp` (Gmail App Password) or `EMAIL_PROVIDER=mock`.

---

## Two-Step Email OTP Authentication Setup

- **Citizens:** 6-digit **Email OTP required during registration only** (unverified accounts are blocked with `403` from submitting grievances; future logins use password only).
- **Officials (`OFFICER` & `ADMIN`):** Fresh 6-digit **Email OTP required on every login** (no session tokens or cookies are issued before OTP verification; always fails closed in `production`).

> **Security rule:** Never commit `.env`, API keys, or Gmail App Passwords to Git. Share secrets privately or paste them directly into Render's **Environment** tab.

### Choose Your Email Provider in Root `.env`

| Mode | Best For | Env Variables Required |
|---|---|---|
| **`mock`** *(default)* | Offline local dev / automated tests | `EMAIL_PROVIDER=mock` |
| **`smtp`** | Local demos — **free, delivers to ALL email addresses** | `EMAIL_PROVIDER=smtp`, `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=587`, `SMTP_USE_TLS=true`, `SMTP_USERNAME`, `SMTP_PASSWORD` (16-char Gmail App Password), `SMTP_FROM_EMAIL` |
| **`resend`** | **Production / Render Free** (HTTPS port `443`; Render Free blocks SMTP port `587`) | `EMAIL_PROVIDER=resend`, `RESEND_API_KEY`, `RESEND_FROM_EMAIL` |

Generate `MFA_ENCRYPTION_KEY` (required in production):

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Local dev shortcut (only when `APP_ENV=development` and you want to skip official login OTP while testing unrelated screens):

```env
MFA_ENFORCE_FOR_STAFF=false
```

*(In `APP_ENV=production`, `MFA_ENFORCE_FOR_STAFF` is always enforced regardless of this flag.)*

### After Pulling Latest `main` (Teammate Checklist)

```cmd
git pull
cd backend
.venv\Scripts\python.exe -m pip install -r requirements.txt
set GRS_DB_MODE=sqlite
.venv\Scripts\python.exe -m alembic upgrade head
```

Also install/verify frontend dependencies when changed:

```cmd
cd frontend
npm ci
```

---

## Deploying Updates on Render + Vercel

1. **Vercel (Frontend):** Automatically builds `main` (no new frontend env vars required).
2. **Render (Backend API):**
   - Set `MFA_ENFORCE_FOR_STAFF=true`, `MFA_ENCRYPTION_KEY`, `EMAIL_PROVIDER=resend`, `RESEND_API_KEY`, and `RESEND_FROM_EMAIL` in **Render → Environment** (never commit secrets).
   - Run database migrations on Render's PostgreSQL via **Render → Shell** (`alembic upgrade head`) — or prepend `alembic upgrade head && ` to **Settings → Start Command** so migrations run automatically on every deploy.
   - Verify `GET https://<your-render-service>/health` returns `{"status":"ok"}`.

---

## Extension 06 — Recurring Hotspots & Possible Root Causes

- Separates **single-incident bursts** (duplicate reports of one event) from **recurring problems returning after earlier resolutions**.
- Groups strictly by related infrastructure domain (**Water & Roads**, **Drainage & Health**, **Electricity & Lighting**, or individual category).
- Labels every evidence record `SYNTHETIC_DEMO` vs `LIVE`, flags missing GPS / unavailable asset IDs, distinguishes administrative closure from verified physical repair, provides rule-based severity scores + alternative causes, and protects sensitive/identity-hiding cases.
- Available in **Officer Portal → `Hotspots`** and **Admin Portal → `Overview`**.

---

## Documentation

- [Security & Privacy Architecture](docs/security-and-privacy.md)
- [Evaluation Plan](docs/evaluation-plan.md)
- [ADR Index](docs/architecture-decisions/)
