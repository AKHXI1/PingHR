# Job Seeker & Automated Outreach Command Center

An AI-assisted job discovery, matching, deliverability guard, and outreach automation workbench built with Python and a local web dashboard (`http://127.0.0.1:8765`).

## Features

- **Multi-Source Job Scraping**: Pulls live listings from Kerala IT parks (Infopark Kochi, Technopark Trivandrum, UL CyberPark Kozhikode) plus Remotive, RemoteOK, Arbeitnow, Jobicy, and Adzuna.
- **GitHub + Resume Matching**: Reads public GitHub repositories (`github_user`) and your local `resume.pdf` to score, filter, and tailor outreach around relevant projects.
- **Unique Email & Cover-Letter Engine**: Generates varied subjects and paragraphs per application (Gemini API, Claude API, or built-in Smart GitHub+JD templates) with duplicate-content checks.
- **Deliverability & Safety Guardrails (`outreach_guard.py`)**:
  - DNS MX record verification before sending (`verify-mx`)
  - Bounce tracking and automatic domain/email quarantine
  - Global HR Timezone Radar to prioritize outreach during target business hours
  - 24/7 rate-limited Autopilot background worker
- **Interactive Split-Pane Dashboard (`dashboard.py`)**:
  - Region & role filters with split-pane job list + editable subject/letter review
  - Application Kanban pipeline & Gmail IMAP reply checker
  - In-memory session credential entry (Gmail App Password and API keys stay in memory only and are never saved to `config.toml`)

## Quick Start

1. **Create a virtual environment & install dependencies**
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. **Configure your profile**
   ```bash
   copy config.example.toml config.toml
   ```
   Edit `config.toml` with your name, email, GitHub username, target roles, and locations, and place your `resume.pdf` in the project root.

3. **Launch the dashboard**
   ```bash
   python jobbot.py dashboard
   ```
   Open `http://127.0.0.1:8765` in your browser, paste your **Gmail App Password** (and optional **Gemini API Key**) in **Settings & Keys**, then click **Find Jobs**.

## Useful CLI Commands

```bash
python jobbot.py dashboard --port 8765
python jobbot.py fetch
python jobbot.py apply --limit 10
python jobbot.py replies
python jobbot.py verify-mx
python jobbot.py autopilot --regions kochi,trivandrum --interval 30
```
