# PingHR — Multi-User AI Job Discovery & Outreach Platform

A multi-user web platform built with **FastAPI + SQLAlchemy (SQLite / PostgreSQL-ready) + React/Vite**. Any user can sign up, log in, upload their own resume, link their GitHub, store encrypted SMTP/AI keys, and run personalized job matching and outreach in an isolated workspace.

## Key Capabilities

- **User Authentication & Isolation**: Email/password registration and login with `scrypt` password hashing and HTTP-only session cookies. Every user's profile, resume, jobs, drafts, bounced emails, and autopilot loop are isolated by `user_id`.
- **Encrypted Credentials at Rest**: Per-user SMTP App Passwords, Gemini/Claude API keys, and Adzuna keys are encrypted with Fernet (`APP_SECRET_KEY` or persisted `data/.app_secret`) and never returned in API responses.
- **Dynamic Resume & GitHub Matching**: Upload `.pdf`, `.docx`, `.txt`, or `.md` resumes (or paste text) to automatically extract skills, combine with custom skills and GitHub repositories, and score jobs dynamically.
- **Shared Job Catalog + Per-User Scoring**: Live scraping from 20 global job boards & MNC portals (Workday, SmartRecruiters, Greenhouse, Lever, Ashby, Remotive, RemoteOK, Arbeitnow, Jobicy, WeWorkRemotely, Himalayas, WorkingNomads, HN Who's Hiring, Infopark, Technopark, CyberPark, Adzuna, JSearch, Jooble, and Partners) populates a shared job catalog (`job_listings`), scored dynamically per user (`user_jobs`).
- **Resume ATS-Friendly Checker**: Built-in structural PDF/DOCX parseability check, section/impact audit, JD keyword gap analyzer, and optional AI bullet rewrites.
- **Per-User 24/7 Autopilot & Deliverability Guard**: DNS MX checks, bounce quarantine, HR timezone radar, and background outreach loops per user.

## Quick Start

1. **Install Python dependencies**
   ```powershell
   .venv\Scripts\pip.exe install -r requirements.txt
   ```

2. **Install & build the React frontend**
   ```powershell
   npm --prefix frontend install
   npm --prefix frontend run build
   ```

3. **Run the application**
   ```powershell
   .venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
   ```
   Open `http://127.0.0.1:8765` in your browser, create an account, and complete the onboarding wizard.

### Development Mode (Hot Reload)
Run the FastAPI backend on `:8765` and the Vite dev server on `:5173`:
```powershell
.venv\Scripts\python.exe -m uvicorn backend.main:app --reload --port 8765
npm --prefix frontend run dev
```

### Database Configuration
By default, SQLite is stored at `data/jobpilot.db` with WAL mode enabled. To switch to PostgreSQL in production, set `DATABASE_URL` and `APP_SECRET_KEY`:
```powershell
$env:DATABASE_URL="postgresql://user:pass@localhost:5432/jobpilot"
$env:APP_SECRET_KEY="<fernet-key>"
```

## Deploy Live on Render (GitHub Blueprint)
PingHR includes a multi-stage `Dockerfile` and `render.yaml` Blueprint wired to managed PostgreSQL (with DB-backed resume storage so uploaded PDFs survive container restarts):
1. Push your latest code to GitHub (`main`).
2. Go to [Render Dashboard](https://dashboard.render.com/) -> **New +** -> **Blueprint** -> select `AKHXI1/PingHR`.
3. When prompted for `ADMIN_PASSWORD`, enter your desired admin password (for example `admin@123`) and click **Apply**.
4. Once built, your live app will be available at `https://pinghr.onrender.com` (and Admin Console at `/admin`).
