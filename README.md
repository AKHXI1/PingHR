# PingHR — Multi-User AI Job Discovery & Outreach Platform

A multi-user platform built with **FastAPI + SQLAlchemy (SQLite / PostgreSQL-ready) + React/Vite + Manifest V3 Chrome Extension**. Sign up, upload your resume, link your GitHub, store encrypted SMTP/AI keys, and run automated job discovery, direct HR email outreach, browser auto-fill, and inbox reply tracking in an isolated workspace.

![PingHR Command Center Dashboard](docs/screenshots/dashboard.png)

## Screenshots

<table>
  <tr>
    <td width="50%">
      <strong>Auto Apply Jobs &amp; Company Career URL Importer</strong><br />
      <img src="docs/screenshots/auto-apply.png" alt="Auto Apply Jobs and Direct URL Importer" />
    </td>
    <td width="50%">
      <strong>Manual Apply Launchpad &amp; Chrome Auto-Fill Kit</strong><br />
      <img src="docs/screenshots/manual-apply.png" alt="Manual Apply Queue and Chrome Auto-Fill Kit" />
    </td>
  </tr>
  <tr>
    <td width="50%">
      <strong>Pipeline Kanban, Reply Analyzer &amp; Failure Redirects</strong><br />
      <img src="docs/screenshots/pipeline-kanban.png" alt="Application Pipeline Kanban and Next-Action Notes" />
    </td>
    <td width="50%">
      <strong>24/7 Autopilot, 24h Recheck &amp; Global HR Radar</strong><br />
      <img src="docs/screenshots/autopilot-radar.png" alt="24/7 Autopilot and Global HR Timezone Radar" />
    </td>
  </tr>
</table>

<p align="center">
  <img src="docs/screenshots/resume-ats.png" alt="Resume ATS-Friendly Checker and Diagnostic Breakdown" width="90%" />
</p>

## Key Capabilities

- **Dedicated Auto Apply &amp; Manual Apply Menus**: Splits direct HR email outreach (`Auto Apply Jobs`) from browser portals like LinkedIn, Workday, Greenhouse, Lever, and CAPTCHA forms (`Manual Apply Jobs`).
- **Company Career Site Scraper &amp; URL Importer**: Paste any company `/jobs/` or `/careers/` URL (or capture directly from the **PingHR Chrome Extension** popup) to extract body HR emails, crawl sibling openings, score fit, and auto-send or monitor in Autopilot.
- **Running Chrome Profile Auto-Fill Extension**: Manifest V3 extension in `chrome_extension/` connects directly to your signed-in Chrome profile (`Load unpacked` or download `.zip` from Manual Apply) for 1-click form auto-fill, resume attachment, and page import.
- **Inbox Reply &amp; Failure Analyzer (`Next Action` Notes)**: Inspects IMAP responses to distinguish interviews, offers, rejections, auto-acknowledgements, and bounces/delivery redirects—automatically moving failed email applications to Manual Apply and writing actionable Next-Step guidance on every Kanban card.
- **24/7 Autopilot, Timezone Radar &amp; Within-24h Skip/Fail Recheck**: Runs live discovery and instant/scheduled outreach respecting regional workweeks &amp; MX deliverability, plus rechecks skipped/failed jobs within 24 hours to recover apply-able matches and clean out dead listings (`user_dismissed_jobs` re-evaluates automatically if future scans bring a new HR email or portal link).
- **Dynamic Resume, GitHub &amp; ATS Suite**: Upload `.pdf`, `.docx`, `.txt`, or `.md` resumes to extract skills, audit ATS parseability (`Resume ATS Check`), edit tailored resumes (`Resume Editor`), and generate grounded cover letters.
- **Multi-User Isolation &amp; Encrypted Secrets**: `scrypt` password hashing, HTTP-only session cookies, and Fernet-encrypted SMTP/Gemini/Claude/Brevo/Resend/Gmail-Bridge credentials per `user_id`.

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

## Deploy 100% on Vercel (Frontend + FastAPI Serverless)
PingHR deploys the Vite React frontend and Python FastAPI backend (`api/index.py`) together in one Vercel project configured by [vercel.json](vercel.json):
1. Push your latest code to GitHub (`main`).
2. Import `AKHXI1/PingHR` in **Vercel** and leave **Root Directory** as `.` (repo root).
3. Add a managed serverless PostgreSQL store (such as **Neon Postgres** from **Vercel Dashboard → Storage**) so `DATABASE_URL` is injected.
4. Add required Environment Variables in **Vercel Project Settings → Environment Variables**:
   - `APP_SECRET_KEY`: random Fernet/passphrase for cookie & secret encryption
   - `ADMIN_PASSWORD`: admin password for `/admin`
   - `CRON_SECRET`: random secret (>= 16 chars) so Vercel Schedules can run `/api/outreach/autopilot/cron`
   - `GOOGLE_CLIENT_ID` & `GOOGLE_CLIENT_SECRET` (optional for 1-click Gmail OAuth): register `https://<your-vercel-domain>/api/profile/gmail/callback` in Google Cloud Console.
