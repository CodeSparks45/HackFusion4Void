# Intelligent Grievance Redressal System (HackFusion 4.0)

Agentic AI-powered Intelligent Grievance Redressal System built with React 19 + TypeScript + Vite and FastAPI + PostgreSQL / SQLite, LangGraph orchestration, deterministic policy guardrails, RAG knowledge retrieval, autonomous routing, and human-in-the-loop officer/admin workflows.

---

## Demo Login Accounts

MaziTakrar provides dedicated demo accounts for authorized evaluators to explore the Citizen Portal, Officer Workspace, and Admin Dashboard. For security, plaintext passwords are **not** stored in this repository — request the current demo credentials through the authorized evaluation channel.

### Application URLs

- **Live Website:** https://mazitakrar-frontend.vercel.app
- **Citizen Login:** https://mazitakrar-frontend.vercel.app/login
- **Officer/Admin Login:** https://mazitakrar-frontend.vercel.app/official-login
- **Citizen Signup:** https://mazitakrar-frontend.vercel.app/register

### Authentication Overview

- **Citizen Signup:** Uses **Full Name**, **Email Address**, **Password**, and **Confirm Password** (frontend validation).
- **Citizen, Officer, and Admin Login:** Uses **Email + Password** directly.
- **No Email OTP or Verification:** Email verification links, OTP codes, resend flows, and staff email MFA challenges are not required.
- **Account Provisioning Rules:** Public registration only creates **Citizen** accounts. **Admin** and **Officer** accounts are provisioned strictly through authorized Admin functionality (or the approved CLI bootstrap mechanism).

### Demo Accounts

| Role | Email | Department | Credentials |
|---|---|---|---|
| `ADMIN` | `demo.admin@mazitakrar.local` | N/A | Provided separately (not stored in Git) |
| `OFFICER` | `demo.officer.water@mazitakrar.local` | D002 - Water Supply | Provided separately (not stored in Git) |
| `OFFICER` | `demo.officer.pwd@mazitakrar.local` | D001 - Public Works | Provided separately (not stored in Git) |
| `OFFICER` | `demo.officer.sanitation@mazitakrar.local` | D003 - Sanitation | Provided separately (not stored in Git) |
| `OFFICER` | `demo.officer.streetlight@mazitakrar.local` | D005 - Electricity Distribution | Provided separately (not stored in Git) |
| `OFFICER` | `demo.officer.roads@mazitakrar.local` | D001 - Public Works | Provided separately (not stored in Git) |
| `OFFICER` | `demo.officer.general@mazitakrar.local` | D020 - District Grievance Coordination Cell | Provided separately (not stored in Git) |
| `CITIZEN` | `demo.citizen1@mazitakrar.local` | N/A | Provided separately (not stored in Git) |
| `CITIZEN` | `demo.citizen2@mazitakrar.local` | N/A | Provided separately (not stored in Git) |

### Login Instructions

#### Citizen
1. Open the Citizen Login URL (`https://mazitakrar-frontend.vercel.app/login`).
2. Enter the demo citizen email and password.
3. Click **Sign In** (Login).
4. Explore grievance submission, grievance tracking, and citizen services.

#### Officer
1. Open the Officer/Admin Login URL (`https://mazitakrar-frontend.vercel.app/official-login`).
2. Enter the officer email and password and click **Sign In** (no email OTP required).
3. Explore assigned department grievances, grievance status updates, and officer functionality.

#### Admin
1. Open the Officer/Admin Login URL (`https://mazitakrar-frontend.vercel.app/official-login`).
2. Enter the admin email and password and click **Sign In** (no email OTP required).
3. Explore user management, departments, grievance administration, and analytics.

### Account Security Note

> These accounts are intended only for authorized project demonstrations. Do not use demo credentials for personal or production data.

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

Creates an isolated SQLite database (`backend/local_sqlite_test.db`), runs all Alembic migrations (`0001`–`0019`), ingests synthetic datasets (`20` departments, `30` categories, `800` historical cases) + Markdown SOPs, and seeds local test accounts:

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

---

## Documentation

- [Security & Privacy Architecture](docs/security-and-privacy.md)
- [Evaluation Plan](docs/evaluation-plan.md)
- [ADR Index](docs/architecture-decisions/)
