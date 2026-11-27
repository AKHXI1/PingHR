#!/usr/bin/env python3
"""jobbot - semi-automated job application assistant for IT roles.

Flow:  fetch jobs -> score against your resume -> draft cover letters
       -> apply (email directly, or open the apply page) -> track status.

Nothing is sent without your confirmation unless you pass --yes.
Python 3.11+ (or 3.10 with tomli). Optional: pypdf (PDF resume), python-docx (DOCX resume).
"""
import argparse
import csv
import email as email_pkg
import hashlib
import html
import imaplib
import json
import os
import random
import re
import smtplib
import sqlite3
import ssl
import sys
import time
import urllib.parse
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, date, timedelta
from email.header import decode_header
from email.message import EmailMessage
from email.utils import make_msgid, parseaddr, parsedate_to_datetime
from pathlib import Path

import outreach_guard

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    try:
        import tomli as tomllib
    except ModuleNotFoundError:
        sys.exit("Python 3.11+ required (or install tomli for Python 3.10)")

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get("JOBBOT_CONFIG", HERE / "config.toml"))
DB_PATH = HERE / "jobs.db"
OUT_DIR = HERE / "letters"
GITHUB_CACHE = HERE / "github_profile.json"
SENT_HASHES_FILE = HERE / "sent_hashes.json"
UA = {"User-Agent": "jobbot/1.0 (personal job search)"}

SKILLS = """python java javascript typescript c c++ c# .net golang rust php ruby kotlin swift scala sql
nosql postgresql mysql mongodb redis oracle sqlite django flask fastapi spring node.js express react
angular vue next.js html css scss sass tailwind bootstrap odoo erp xml xml-rpc rest-api jsonrpc graphql microservices
docker kubernetes aws azure gcp terraform ansible jenkins ci/cd git github gitlab linux bash shell devops
selenium playwright pytest junit testing qa machine learning deep learning computer vision opencv pandas numpy tensorflow pytorch
data engineering etl spark kafka airflow power bi tableau excel android ios flutter react native
mongoose handlebars websocket websockets mediapipe figma lstm solidity hardhat jupyter chrome extension cybersecurity networking agile scrum jira""".split("\n")
SKILLS = [s for line in SKILLS for s in line.split(" ") if s]
# re-join multi-word skills that split(" ") broke apart (keep rest-api too)
MULTI = ["rest api", "rest apis", "restful api", "restful apis", "machine learning", "deep learning", "computer vision", "data engineering", "power bi", "react native", "chrome extension"]
for m in MULTI:
    for part in m.split(" "):
        if part in SKILLS:
            SKILLS.remove(part)
    SKILLS.append(m)
SKILLS = sorted(set(SKILLS))


# ----------------------------------------------------------------- helpers
def load_config():
    if not CONFIG_PATH.exists():
        sys.exit(f"Config not found: {CONFIG_PATH}")
    with open(CONFIG_PATH, "rb") as f:
        return tomllib.load(f)


def _toml_val(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(json.dumps(str(x)) for x in v) + "]"
    return json.dumps(str(v))


def save_config(cfg):
    sections = [
        ("profile", ["name", "email", "phone", "github_user", "resume_path", "links", "summary"]),
        ("search", ["titles", "exclude", "locations", "min_score", "max_experience_years"]),
        ("sources", ["enabled"]),
        ("sources.adzuna", ["app_id", "app_key", "country", "where"]),
        ("apply", ["max_per_day"]),
        ("apply.smtp", ["host", "port", "user", "password_env"]),
        ("safety", ["verify_mx", "dedupe_domain", "excluded_domains", "min_delay_sec", "max_delay_sec", "autopilot_interval_min", "autopilot_max_per_cycle", "autopilot_min_delay_sec", "autopilot_max_delay_sec"]),
        ("ai", ["provider", "gemini_model", "use_claude", "model"]),
    ]
    lines = []
    for sec_path, keys in sections:
        cur = cfg
        for part in sec_path.split("."):
            cur = cur.get(part, {}) if isinstance(cur, dict) else {}
        lines.append(f"[{sec_path}]")
        for k in keys:
            if k in cur:
                lines.append(f"{k} = {_toml_val(cur[k])}")
        for k, v in cur.items():
            if k not in keys and not isinstance(v, dict):
                lines.append(f"{k} = {_toml_val(v)}")
        lines.append("")
    CONFIG_PATH.write_text("\n".join(lines), encoding="utf-8")
    return load_config()


def http_json(url, headers=None, timeout=25):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def strip_html(s):
    s = re.sub(r"<(script|style).*?</\1>", " ", s or "", flags=re.S | re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def resolve_resume_path(path):
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = HERE / p
    return p


def read_resume(path):
    p = resolve_resume_path(path)
    if not p.exists():
        sys.exit(f"Resume not found: {p}")
    ext = p.suffix.lower()
    if ext in (".txt", ".md"):
        return p.read_text(encoding="utf-8", errors="replace")
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            sys.exit("Install pypdf to read PDF resumes: pip install pypdf")
        return "\n".join((pg.extract_text() or "") for pg in PdfReader(str(p)).pages)
    if ext == ".docx":
        try:
            import docx
        except ImportError:
            sys.exit("Install python-docx to read DOCX resumes: pip install python-docx")
        return "\n".join(par.text for par in docx.Document(str(p)).paragraphs)
    sys.exit("Resume must be .pdf, .docx, .txt or .md")


def skill_pattern(skill):
    return re.compile(r"(?<![\w+#.])" + re.escape(skill) + r"(?![\w+#])", re.I)


def find_skills(text, vocab=SKILLS):
    return [s for s in vocab if skill_pattern(s).search(text)]


_LANG_SKILL_MAP = {
    "JavaScript": ["javascript", "node.js"],
    "Python": ["python"],
    "HTML": ["html"],
    "CSS": ["css"],
    "SCSS": ["scss"],
    "Handlebars": ["handlebars"],
    "Shell": ["bash", "shell"],
    "C": ["c"],
    "Jupyter Notebook": ["jupyter", "python"],
    "Solidity": ["solidity"],
    "Dart": ["flutter"],
}


def sync_github_profile(cfg):
    gh_user = (cfg.get("profile", {}).get("github_user") or "").strip()
    if not gh_user:
        return {"username": "", "skills": [], "projects": []}
    repos = http_json(f"https://api.github.com/users/{urllib.parse.quote(gh_user)}/repos?per_page=100&sort=updated")
    projects = []
    skill_set = set()
    # Fetch languages & files for active repos (prefer non-forks + notable forks)
    selected = [r for r in repos if not r.get("fork") or r["name"] in ("Sign-Language-To-Text-Conversion", "RealTimeObjectDetection")]

    def _inspect_repo(r):
        name = r["name"]
        if name == gh_user or name.startswith("skills-") or name in ("intro-html", "github-slideshow"):
            return None
        desc = r.get("description") or ""
        langs = {}
        files = []
        try:
            langs = http_json(f"https://api.github.com/repos/{gh_user}/{urllib.parse.quote(name)}/languages", timeout=10)
        except Exception:
            pass
        try:
            items = http_json(f"https://api.github.com/repos/{gh_user}/{urllib.parse.quote(name)}/contents", timeout=10)
            if isinstance(items, list):
                files = [c.get("name", "") for c in items]
        except Exception:
            pass
        text_blob = f"{name} {desc} {' '.join(files)} {' '.join(r.get('topics') or [])}"
        repo_skills = set(find_skills(text_blob))
        for lang in langs:
            repo_skills.update(_LANG_SKILL_MAP.get(lang, []))
        if "package.json" in files and ("app.js" in files or "server.js" in files or "routes" in files):
            repo_skills.update(["node.js", "express"])
        if "manifest.json" in files and "content.js" in files:
            repo_skills.update(["chrome extension", "javascript"])
        if "hardhat.config.js" in files or "contracts" in files:
            repo_skills.update(["hardhat", "solidity", "react"])
        if "React App.html" in files:
            repo_skills.add("react")
        if "Sign-Language" in name or "ObjectDetection" in name:
            repo_skills.update(["computer vision", "tensorflow", "machine learning"])
        if not repo_skills and not desc:
            return None
        return {
            "name": name,
            "url": r.get("html_url", f"https://github.com/{gh_user}/{name}"),
            "description": desc,
            "skills": sorted(repo_skills),
            "languages": list(langs.keys()),
        }

    with ThreadPoolExecutor(max_workers=8) as pool:
        for item in pool.map(_inspect_repo, selected[:25]):
            if item:
                projects.append(item)
                skill_set.update(item["skills"])

    profile = {
        "username": gh_user,
        "synced_at": datetime.now().isoformat(timespec="seconds"),
        "skills": sorted(skill_set),
        "projects": projects,
    }
    GITHUB_CACHE.write_text(json.dumps(profile, indent=2), encoding="utf-8")
    return profile


def load_github_profile(cfg):
    if GITHUB_CACHE.exists():
        try:
            return json.loads(GITHUB_CACHE.read_text(encoding="utf-8"))
        except Exception:
            pass
    try:
        return sync_github_profile(cfg)
    except Exception:
        return {"username": cfg.get("profile", {}).get("github_user", ""), "skills": [], "projects": []}


# ----------------------------------------------------------------- database
def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS jobs(
        id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT, ext_id TEXT,
        title TEXT, company TEXT, location TEXT, url TEXT, description TEXT,
        posted TEXT, email TEXT, score REAL, matched TEXT,
        status TEXT DEFAULT 'new', applied_at TEXT, UNIQUE(source, ext_id))""")
    existing = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    extra_cols = {
        "message_id": "TEXT",
        "reply_from": "TEXT",
        "reply_subject": "TEXT",
        "reply_date": "TEXT",
        "reply_snippet": "TEXT",
        "replied_at": "TEXT",
        "notes": "TEXT",
        "exp_label": "TEXT",
        "fit_reason": "TEXT",
        "email_subject": "TEXT",
    }
    for col, col_type in extra_cols.items():
        if col not in existing:
            con.execute(f"ALTER TABLE jobs ADD COLUMN {col} {col_type}")
    con.commit()
    return con


# ----------------------------------------------------------------- sources
def src_remotive(cfg, queries):
    seen = {}
    for q in queries:
        data = http_json("https://remotive.com/api/remote-jobs?search=" + urllib.parse.quote(q))
        for j in data.get("jobs", []):
            seen[j["id"]] = dict(
                source="remotive",
                ext_id=str(j["id"]),
                title=j["title"],
                company=j["company_name"],
                location=j.get("candidate_required_location", "Remote"),
                url=j["url"],
                description=strip_html(j.get("description")),
                posted=j.get("publication_date", ""),
            )
    return list(seen.values())


def src_remoteok(cfg, queries):
    data = http_json("https://remoteok.com/api")
    out = []
    for j in data:
        if not isinstance(j, dict) or "position" not in j:
            continue
        out.append(dict(
            source="remoteok",
            ext_id=str(j["id"]),
            title=j["position"],
            company=j.get("company", ""),
            location=j.get("location") or "Remote",
            url=j.get("url", ""),
            description=strip_html(j.get("description")) + " " + " ".join(j.get("tags", [])),
            posted=j.get("date", ""),
        ))
    return out


def src_arbeitnow(cfg, queries):
    data = http_json("https://www.arbeitnow.com/api/job-board-api")
    return [
        dict(
            source="arbeitnow",
            ext_id=j["slug"],
            title=j["title"],
            company=j["company_name"],
            location=("Remote - " if j.get("remote") else "") + j.get("location", ""),
            url=j["url"],
            description=strip_html(j.get("description")) + " " + " ".join(j.get("tags", [])),
            posted=str(j.get("created_at", "")),
        )
        for j in data.get("data", [])
    ]


def src_adzuna(cfg, queries):
    a = cfg.get("sources", {}).get("adzuna", {})
    if not a.get("app_id") or not a.get("app_key"):
        print("  adzuna: skipped (add app_id/app_key from developer.adzuna.com)")
        return []
    seen = {}
    for q in queries:
        url = (
            f"https://api.adzuna.com/v1/api/jobs/{a.get('country', 'in')}/search/1"
            f"?app_id={urllib.parse.quote(a['app_id'])}&app_key={urllib.parse.quote(a['app_key'])}"
            f"&results_per_page=50&what={urllib.parse.quote(q)}"
            + (f"&where={urllib.parse.quote(a['where'])}" if a.get("where") else "")
        )
        for j in http_json(url).get("results", []):
            seen[str(j["id"])] = dict(
                source="adzuna",
                ext_id=str(j["id"]),
                title=j["title"],
                company=j.get("company", {}).get("display_name", ""),
                location=j.get("location", {}).get("display_name", ""),
                url=j["redirect_url"],
                description=strip_html(j.get("description")),
                posted=j.get("created", ""),
            )
    return list(seen.values())


def src_jobicy(cfg, queries):
    seen = {}
    for tag in ("python", "erp", "dev"):
        try:
            data = http_json(f"https://jobicy.com/api/v2/remote-jobs?count=30&tag={tag}")
        except Exception:
            continue
        for j in data.get("jobs", []):
            jid = str(j.get("id") or j.get("url") or "")
            if not jid:
                continue
            seen[jid] = dict(
                source="jobicy",
                ext_id=jid,
                title=j.get("jobTitle", ""),
                company=j.get("companyName", ""),
                location=j.get("jobGeo") or "Remote",
                url=j.get("url", ""),
                description=strip_html(j.get("jobDescription")),
                posted=j.get("pubDate", ""),
            )
    return list(seen.values())


def src_demo(cfg, queries):
    demo_path = HERE / "demo_jobs.json"
    if not demo_path.exists():
        sys.exit(f"Demo jobs file not found: {demo_path}")
    return json.loads(demo_path.read_text(encoding="utf-8"))


def _infopark_get(url, headers=None, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _parse_infopark_rows(raw_html):
    rows = []
    for tr in re.findall(r"<tr>(.*?)</tr>", raw_html, re.S | re.I):
        tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)
        if len(tds) < 5:
            continue
        m = re.search(r'href=["\']([^"\']+)["\']', tds[4])
        if not m:
            continue
        rows.append(dict(
            posted=strip_html(tds[0]),
            title=strip_html(tds[1]),
            company=strip_html(tds[2]),
            deadline=strip_html(tds[3]),
            url=m.group(1),
        ))
    return rows


def _infopark_not_expired(deadline_str):
    try:
        return datetime.strptime(deadline_str.strip(), "%d %b %Y").date() >= date.today()
    except ValueError:
        return True


def _fetch_infopark_detail(row):
    ext_id = row["url"].rstrip("/").split("/")[-1]
    desc = f"Deadline: {row['deadline']}."
    try:
        raw = _infopark_get(row["url"])
        body_m = re.search(r"<body[^>]*>(.*?)(?:<footer|$)", raw, re.S | re.I)
        body = body_m.group(1) if body_m else raw
        body = re.sub(r"<(header|nav|script|style).*?</\1>", " ", body, flags=re.S | re.I)
        body = re.sub(r"<img[^>]*>", " ", body, flags=re.I)
        detail_text = strip_html(body)
        if detail_text:
            desc = f"Deadline: {row['deadline']}. {detail_text}"
    except Exception:
        pass
    return dict(
        source="infopark",
        ext_id=ext_id,
        title=row["title"],
        company=row["company"],
        location=row.get("location", "Infopark, Kochi, Kerala, India"),
        url=row["url"],
        description=desc,
        posted=row["posted"],
    )


_INFOPARK_IT_WORDS = {
    "python", "odoo", "django", "fastapi", "flask", "erp", "backend", "full stack", "fullstack",
    "software", "developer", "engineer", "programmer", "ai", "ml", "trainee", "intern",
    "junior", "jr", "api", "web", "data",
}


def src_infopark(cfg, queries):
    exclude = [x.lower() for x in cfg.get("search", {}).get("exclude", [])]
    terms = []
    for q in queries:
        first = q.split()[0].lower() if q.split() else ""
        if first and first not in terms:
            terms.append(first)
    for extra in ("odoo", "python", "django", "fastapi", "software", "intern", "trainee"):
        if extra not in terms:
            terms.append(extra)
    title_words = {w.lower() for q in queries for w in q.split() if len(w) > 1} | _INFOPARK_IT_WORDS

    candidates = {}
    campuses = (
        ("https://infopark.in/companies-job/infopark-kochi-phase-1", "Infopark Kochi Phase 1, Kerala, India"),
        ("https://infopark.in/companies-job/infopark-kochi-phase-2", "Infopark Kochi Phase 2, Kerala, India"),
        ("https://infopark.in/companies-job/i-by-infopark-ernakulam-south-metro-station", "i by Infopark, Kochi, Kerala, India"),
    )
    for campus_url, campus_loc in campuses:
        try:
            first_html = _infopark_get(campus_url)
            for row in _parse_infopark_rows(first_html):
                row["location"] = campus_loc
                candidates.setdefault(row["url"], row)
            page_nums = [int(p) for p in re.findall(r"page=(\d+)", first_html)]
            max_page = min(max(page_nums, default=1), 25)
            if max_page > 1:
                def _get_page(p):
                    return _parse_infopark_rows(_infopark_get(f"{campus_url}?page={p}"))
                with ThreadPoolExecutor(max_workers=6) as pool:
                    for page_rows in pool.map(_get_page, range(2, max_page + 1)):
                        for row in page_rows:
                            row["location"] = campus_loc
                            candidates.setdefault(row["url"], row)
        except Exception:
            pass

    for term in terms[:10]:
        try:
            raw = _infopark_get(
                "https://infopark.in/companies-job/0?search=" + urllib.parse.quote(term),
                headers={"X-Requested-With": "XMLHttpRequest"},
            )
            for row in _parse_infopark_rows(json.loads(raw).get("all_jobs", "")):
                row["location"] = "Infopark, Kochi, Kerala, India"
                candidates.setdefault(row["url"], row)
        except Exception:
            pass

    filtered = []
    for row in candidates.values():
        t_low = row["title"].lower()
        if any(x in t_low for x in exclude):
            continue
        if not _infopark_not_expired(row["deadline"]):
            continue
        if any(re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", t_low) for w in title_words):
            filtered.append(row)

    with ThreadPoolExecutor(max_workers=10) as pool:
        return list(pool.map(_fetch_infopark_detail, filtered[:250]))


def _is_it_candidate(title, exclude, title_words):
    t_low = (title or "").lower()
    if any(x in t_low for x in exclude):
        return False
    return any(re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", t_low) for w in title_words)


def _park_title_words(queries):
    return {w.lower() for q in queries for w in q.split() if len(w) > 1} | _INFOPARK_IT_WORDS


def _not_expired_iso(date_str):
    if not date_str:
        return True
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d %b %Y"):
        try:
            return datetime.strptime(date_str.strip(), fmt).date() >= date.today()
        except ValueError:
            pass
    return True


def src_technopark(cfg, queries):
    exclude = [x.lower() for x in cfg.get("search", {}).get("exclude", [])]
    title_words = _park_title_words(queries)
    first_page = json.loads(_infopark_get("https://technopark.in/api/paginated-jobs?page=1&search=&type="))
    last_page = min(int(first_page.get("last_page", 1)), 20)
    raw_jobs = list(first_page.get("data", []))
    if last_page > 1:
        def _get_tp_page(p):
            return json.loads(_infopark_get(f"https://technopark.in/api/paginated-jobs?page={p}&search=&type=")).get("data", [])
        with ThreadPoolExecutor(max_workers=6) as pool:
            for items in pool.map(_get_tp_page, range(2, last_page + 1)):
                raw_jobs.extend(items)

    candidates = {}
    for item in raw_jobs:
        jid = str(item.get("id", ""))
        if not jid or not _not_expired_iso(item.get("closing_date")):
            continue
        if _is_it_candidate(item.get("job_title", ""), exclude, title_words):
            candidates[jid] = item

    def _fetch_tp_detail(item):
        jid = str(item["id"])
        url = f"https://technopark.in/job-details/{jid}?job={urllib.parse.quote(item.get('job_title', ''))}"
        comp = (item.get("company") or {}).get("company", "")
        email_addr = ""
        desc = f"Closing date: {item.get('closing_date', '')}."
        try:
            raw = _infopark_get(f"https://technopark.in/job-details/{jid}")
            m = re.search(r'data-page="([^"]+)"', raw)
            if m:
                props = json.loads(html.unescape(m.group(1))).get("props", {})
                jl = props.get("jobListing") or {}
                email_addr = jl.get("contact_email") or ""
                body_txt = strip_html(jl.get("job_description") or "")
                if body_txt:
                    desc = f"Closing date: {item.get('closing_date', '')}. Email: {email_addr}. {body_txt}"
        except Exception:
            pass
        return dict(
            source="technopark",
            ext_id=jid,
            title=item.get("job_title", ""),
            company=comp,
            location="Technopark, Trivandrum, Kerala, India",
            url=url,
            description=desc,
            posted=item.get("posted_date", ""),
            email=email_addr,
        )

    with ThreadPoolExecutor(max_workers=10) as pool:
        return list(pool.map(_fetch_tp_detail, list(candidates.values())[:200]))


def src_cyberpark(cfg, queries):
    exclude = [x.lower() for x in cfg.get("search", {}).get("exclude", [])]
    title_words = _park_title_words(queries)
    raw = _infopark_get("https://ulcyberpark.com/jobs")
    candidates = {}
    for tr in re.findall(r"<tr>(.*?)</tr>", raw, re.S | re.I):
        tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)
        if len(tds) < 3:
            continue
        m_url = re.search(r'href=["\']([^"\']*job_vacancy\?job_id=(\d+))["\']', tds[2], re.I)
        if not m_url:
            continue
        title_block = strip_html(tds[0])
        m_date = re.search(r"closing date:\s*([0-9-]+)", title_block, re.I)
        closing = m_date.group(1) if m_date else ""
        title = re.sub(r"closing date:.*$", "", title_block, flags=re.I).strip()
        company = strip_html(tds[1])
        if not _not_expired_iso(closing):
            continue
        if _is_it_candidate(title, exclude, title_words):
            candidates[m_url.group(2)] = dict(
                ext_id=m_url.group(2),
                title=title,
                company=company,
                closing=closing,
                url=m_url.group(1),
            )

    def _fetch_cp_detail(item):
        desc = f"Closing date: {item['closing']}."
        try:
            d_html = _infopark_get(item["url"])
            idx = d_html.find("Job Details")
            body = d_html[idx:] if idx != -1 else d_html
            body = re.sub(r"<(script|style).*?</\1>", " ", body, flags=re.S | re.I)
            txt = strip_html(body)
            if txt:
                desc = f"Closing date: {item['closing']}. {txt}"
        except Exception:
            pass
        return dict(
            source="cyberpark",
            ext_id=item["ext_id"],
            title=item["title"],
            company=item["company"],
            location="UL CyberPark, Kozhikode (Calicut), Kerala, India",
            url=item["url"],
            description=desc,
            posted="",
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(_fetch_cp_detail, list(candidates.values())[:100]))


SOURCES = dict(
    infopark=src_infopark,
    technopark=src_technopark,
    cyberpark=src_cyberpark,
    remotive=src_remotive,
    remoteok=src_remoteok,
    arbeitnow=src_arbeitnow,
    jobicy=src_jobicy,
    adzuna=src_adzuna,
    demo=src_demo,
)


# ----------------------------------------------------------------- scoring
def extract_experience(job):
    title = (job.get("title") or "").lower()
    desc = (job.get("description") or "")
    # Strip infopark header noise
    desc = re.sub(r"^.*?Company Profile\s+", "", desc, flags=re.S).lower()
    text = f"{title} {desc[:1200]}"
    min_yrs = None
    for m in re.finditer(r"\b(\d{1,2})\s*(?:\+|-\s*\d{1,2}|to\s*\d{1,2})?\s*(?:years?|yrs?)\b", text):
        y = int(m.group(1))
        if y <= 20:
            min_yrs = y if min_yrs is None else min(min_yrs, y)
    if re.search(r"\b(fresher|freshers|intern|internship|trainee|entry[- ]level|graduate)\b", title):
        return 0, "Fresher / Intern"
    if re.search(r"\b(senior|sr\.?|lead|principal|architect|staff|manager)\b", title):
        yrs = max(min_yrs or 4, 4)
        return yrs, f"{yrs}+ yrs (Senior/Lead)"
    if min_yrs is not None:
        if min_yrs <= 1:
            return min_yrs, f"{min_yrs}+ yr / Junior"
        if min_yrs <= 3:
            return min_yrs, f"{min_yrs}+ yrs (Early/Mid)"
        return min_yrs, f"{min_yrs}+ yrs (Senior)"
    if re.search(r"\b(jr\.?|junior|associate)\b", title):
        return 1, "0-2 yrs (Junior)"
    return 1, "Unspecified"


def score_job(job, skills, titles, exclude, locations, max_exp=3):
    title = job["title"].lower()
    text = f"{job['title']} {job['description']}"
    if any(x.lower() in title for x in exclude):
        return None, [], ""
    loc = (job["location"] or "").lower()
    if locations and loc and not any(l.lower() in loc for l in locations):
        return None, [], ""
    matched = [s for s in skills if skill_pattern(s).search(text)]
    skill_part = min(1.0, len(matched) / max(1, min(len(skills), 8)))
    title_part = 1.0 if any(t.lower() in title for t in titles) else 0.0
    exp_yrs, exp_label = extract_experience(job)
    score = 100 * (0.65 * skill_part + 0.35 * title_part)
    if exp_yrs <= 2:
        score = min(100.0, score + 8.0)
    elif exp_yrs > max_exp:
        score = max(0.0, score - 25.0)
    return round(score, 1), matched, exp_label


EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def find_email(text):
    valid = []
    for m in EMAIL_RE.findall(text or ""):
        if re.search(r"(noreply|no-reply|example\.|@(infopark\.in|ulcyberpark\.com|technopark\.in)$)", m, re.I):
            continue
        if re.search(r"\.(png|jpe?g|gif|svg|webp|css|js)$", m, re.I):
            continue
        valid.append(m)
    preferred = [m for m in valid if re.search(r"^(jobs|careers?|hr|recruit|talent|hiring|joinus)@", m, re.I)]
    if preferred:
        return preferred[-1]
    return valid[-1] if valid else ""


# ----------------------------------------------------------------- cover letter
_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have", "in", "into",
    "is", "it", "its", "of", "on", "or", "our", "that", "the", "their", "this", "to", "using",
    "we", "will", "with", "work", "working", "you", "your", "team", "experience", "skills",
    "developer", "engineer", "software", "solutions", "system", "systems", "development",
    "application", "applications", "build", "building", "design", "strong", "knowledge",
}

_JD_THEMES = [
    ("Odoo ERP customization and integrations", ("odoo", "erp", "qweb", "orm", "odoo.sh")),
    ("backend APIs and database performance", ("backend", "api", "apis", "rest", "restful", "fastapi", "django", "microservice", "microservices")),
    ("AI/ML pipelines and intelligent automation", ("ai", "ml", "llm", "llms", "rag", "generative", "machine learning", "deep learning", "tensorflow", "pytorch", "computer vision")),
    ("full-stack web development", ("full stack", "full-stack", "frontend", "react", "javascript", "html", "css", "web")),
    ("data pipelines and SQL/NoSQL optimization", ("postgresql", "sql", "mongodb", "database", "databases", "etl", "data pipeline", "data pipelines")),
    ("hands-on technical training and mentoring", ("trainer", "training", "mentor", "mentoring", "educator", "learners", "students", "sessions")),
]

_HEADER_RE = re.compile(
    r"(?:\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+20\d{2}\b|"
    r"\b20\d{2}\s*[–-]\s*(?:20\d{2}|Present)\b|"
    r"\((?:Major|Mini)\s+Project\)|^(?:CGPA|Percentage):)",
    re.I,
)


def _extract_resume_bullets(resume_text):
    cleaned = re.sub(r"([a-z])-\r?\n([a-z])", r"\1\2", resume_text or "")
    bullets = []
    current = ""
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line:
            if current:
                bullets.append(current)
                current = ""
            continue
        if re.match(r"^[–\-•*]\s+", line):
            if current:
                bullets.append(current)
            current = re.sub(r"^[–\-•*]\s+", "", line).strip()
        elif current:
            if current.endswith(".") or line.isupper() or _HEADER_RE.search(line):
                bullets.append(current)
                current = ""
            else:
                current = f"{current} {line}".strip()
    if current:
        bullets.append(current)
    return [b for b in bullets if len(b.split()) >= 6 and not re.match(r"^(CGPA|Percentage):", b, re.I)]


def _jd_clean_text(job):
    desc = job.get("description") or ""
    desc = re.sub(r"^.*?Company Profile\s+", "", desc, flags=re.S)
    return f"{job.get('title', '')} {desc}"


def _jd_focus_summary(jd_text):
    low = jd_text.lower()
    themes = []
    for label, keywords in _JD_THEMES:
        hits = sum(1 for kw in keywords if re.search(r"(?<![\w+#.])" + re.escape(kw) + r"(?![\w+#])", low))
        if hits:
            themes.append((hits, label))
    themes.sort(reverse=True)
    return [label for _, label in themes[:2]]


def _relevant_resume_bullets(resume_text, jd_text, matched_skills, limit=3):
    bullets = _extract_resume_bullets(resume_text)
    if not bullets:
        return []
    jd_low = jd_text.lower()
    jd_tokens = {w for w in re.findall(r"[a-z0-9+#.]{2,}", jd_low) if w not in _STOPWORDS}
    trainer_role = any(k in jd_low for k in ("trainer", "training", "mentor", "learners"))
    if trainer_role:
        jd_tokens |= {"sessions", "conducted", "led", "leadership", "campus", "registrations", "educator", "innovation"}
    if any(k in jd_low for k in ("api", "apis", "backend", "microservice", "microservices")):
        jd_tokens |= {"rest", "restful", "fastapi", "django", "backend", "server", "postgresql", "websockets"}
    if any(k in jd_low for k in ("ai", "ml", "llm", "generative", "vision")):
        jd_tokens |= {"ai", "tensorflow", "lstm", "mediapipe", "translation", "realtime", "real-time"}

    scored = []
    for idx, b in enumerate(bullets):
        b_low = b.lower()
        b_tokens = {w for w in re.findall(r"[a-z0-9+#.]{2,}", b_low) if w not in _STOPWORDS}
        skill_hits = sum(3 for s in matched_skills if skill_pattern(s).search(b))
        word_hits = len(b_tokens & jd_tokens)
        bonus = 4 if (trainer_role and any(w in b_low for w in ("sessions", "conducted", "campus", "led"))) else 0
        score = skill_hits + word_hits + bonus
        if score > 0:
            scored.append((score, -idx, b))
    scored.sort(reverse=True)
    return [b for _, _, b in scored[:limit]]


_TRIVIAL_REPOS = {"python-basics", "intro-html", "github-slideshow", "learning-git"}


def _quality_github_projects(github_profile):
    return [
        p for p in ((github_profile or {}).get("projects") or [])
        if p.get("name", "").lower() not in _TRIVIAL_REPOS
    ]


def _relevant_github_projects(github_profile, jd_text, matched_skills, limit=2):
    projects = _quality_github_projects(github_profile)
    if not projects:
        return []
    jd_low = jd_text.lower()
    scored = []
    for idx, proj in enumerate(projects):
        p_skills = proj.get("skills") or []
        hits = sum(3 for s in p_skills if s in matched_skills or skill_pattern(s).search(jd_low))
        name_low = proj["name"].lower()
        if ("ai" in jd_low or "ml" in jd_low or "vision" in jd_low) and "sign-language" in name_low:
            hits += 4
        if ("node" in jd_low or "express" in jd_low or "full stack" in jd_low or "fullstack" in jd_low) and name_low in ("journey-sync", "family-tree"):
            hits += 3
        if ("react" in jd_low or "frontend" in jd_low) and name_low in ("fraxal_nft-platform", "spotify-lyrics-translater"):
            hits += 3
        if hits > 0:
            scored.append((hits, -idx, proj))
    scored.sort(reverse=True)
    return [p for _, _, p in scored[:limit]]


def _build_fit_reason(themes, clean_matched, exp_label, gh_projects):
    parts = []
    if clean_matched:
        parts.append(f"Skills: {', '.join(clean_matched[:5])}")
    if themes:
        parts.append(f"Focus: {themes[0]}")
    if gh_projects:
        parts.append(f"GitHub: {', '.join(p['name'] for p in gh_projects[:2])}")
    if exp_label and exp_label != "Unspecified":
        parts.append(f"Level: {exp_label}")
    return " | ".join(parts)


_SKILL_DISPLAY = {
    "python": "Python", "django": "Django", "fastapi": "FastAPI", "flask": "Flask",
    "odoo": "Odoo", "erp": "ERP", "xml": "XML", "xml-rpc": "XML-RPC", "jsonrpc": "JSON-RPC",
    "javascript": "JavaScript", "typescript": "TypeScript", "node.js": "Node.js",
    "express": "Express", "react": "React", "react native": "React Native", "angular": "Angular",
    "vue": "Vue", "next.js": "Next.js", "postgresql": "PostgreSQL", "mysql": "MySQL",
    "mongodb": "MongoDB", "sql": "SQL", "nosql": "NoSQL", "redis": "Redis", "sqlite": "SQLite",
    "rest api": "REST APIs", "rest apis": "REST APIs", "restful api": "RESTful APIs",
    "restful apis": "RESTful APIs", "rest-api": "REST APIs", "graphql": "GraphQL",
    "tensorflow": "TensorFlow", "pytorch": "PyTorch", "opencv": "OpenCV", "mediapipe": "MediaPipe",
    "lstm": "LSTM", "machine learning": "Machine Learning", "deep learning": "Deep Learning",
    "computer vision": "Computer Vision", "flutter": "Flutter", "android": "Android",
    "docker": "Docker", "aws": "AWS", "gcp": "GCP", "git": "Git", "github": "GitHub",
    "html": "HTML", "css": "CSS", "tailwind": "Tailwind", "bootstrap": "Bootstrap",
    "handlebars": "Handlebars", "mongoose": "Mongoose", "websocket": "WebSockets",
    "websockets": "WebSockets", "figma": "Figma", "chrome extension": "Chrome Extensions",
}

_LOW_SIGNAL_SKILLS = {"css", "html", "git", "github", "xml", "bootstrap", "figma", "handlebars"}


def _fmt_skill(sk):
    low = (sk or "").strip().lower()
    return _SKILL_DISPLAY.get(low, sk)


def _prioritize_skills(matched, job):
    title_low = (job.get("title") or "").lower()
    jd_low = _jd_clean_text(job).lower()
    scored = []
    seen = set()
    for sk in matched:
        low = (sk or "").strip().lower()
        if not low or low in seen:
            continue
        seen.add(low)
        sc = 0
        if skill_pattern(low).search(title_low):
            sc += 50
        sc += len(skill_pattern(low).findall(jd_low)) * 5
        if low not in _LOW_SIGNAL_SKILLS:
            sc += 15
        scored.append((sc, _fmt_skill(sk)))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [disp for _, disp in scored]


def _load_sent_hashes():
    if SENT_HASHES_FILE.exists():
        try:
            data = json.loads(SENT_HASHES_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return set(data)
        except Exception:
            pass
    return set()


def _record_sent_hash(subject, body):
    hashes = _load_sent_hashes()
    norm_body = re.sub(r"\s+", " ", (body or "").strip().lower())
    h_body = hashlib.sha256(norm_body.encode("utf-8")).hexdigest()[:20]
    h_subj = hashlib.sha256((subject or "").strip().lower().encode("utf-8")).hexdigest()[:16]
    hashes.update([h_body, h_subj])
    try:
        SENT_HASHES_FILE.write_text(json.dumps(sorted(hashes)[-1000:]), encoding="utf-8")
    except Exception:
        pass


def _build_subject(cfg, job, ranked_skills, gh_projects, rng, slot=None):
    name = cfg["profile"]["name"]
    title = (job.get("title") or "Software Developer").strip()
    company = (job.get("company") or "").strip()
    top2 = " & ".join(ranked_skills[:2]) if ranked_skills else "Python / Full-Stack"
    top3 = ", ".join(ranked_skills[:3]) if ranked_skills else "Python & Web"
    proj_name = gh_projects[0]["name"].replace("-", " ") if gh_projects else ""

    patterns = [
        f"Application for {title} — {name} ({top2})",
        f"{name} | {title}" + (f" at {company}" if company else ""),
        f"{top2} Developer applying for {title} — {name}",
        f"{title} Role" + (f" at {company}" if company else "") + f" — {name}",
        f"{title} Candidate ({top3}) — {name}",
    ]
    if proj_name:
        patterns.append(f"{name} — {title} ({proj_name} / {ranked_skills[0] if ranked_skills else 'Python'})")
    if slot is not None:
        return patterns[slot % len(patterns)]
    return rng.choice(patterns)


def _regional_pitch_notes(job):
    loc = (job.get("location") or "").lower()
    hub = outreach_guard.get_region_schedule_info(loc)["hub"]
    if hub == "india":
        return (
            "Dear Hiring Team",
            "I am based in Kerala, available to join immediately, and open to on-site roles across India or remote collaboration.",
            "Kind regards",
        )
    if hub in ("uae", "saudi"):
        return (
            "Dear Hiring Team",
            f"I am available immediately and fully open to relocation to {job.get('location') or 'your office'} or on-site deployment.",
            "Warm regards",
        )
    if hub in ("switzerland", "germany"):
        return (
            "Dear Hiring Team",
            "I bring structured SDLC, requirements-to-deployment testing, and technical documentation rigor, and am open to remote collaboration or relocation.",
            "Sincerely",
        )
    if hub == "us":
        return (
            "Hi Hiring Team",
            "I am available immediately and excited to contribute rapidly in remote or hybrid engineering teams.",
            "Best regards",
        )
    return (
        "Dear Hiring Team",
        "I am available immediately and open to remote, hybrid, or relocation opportunities.",
        "Kind regards",
    )


def template_letter(cfg, job, resume_text, matched, github_profile=None, variation_seed=None):
    p = cfg["profile"]
    rng = random.Random(variation_seed if variation_seed is not None else time.time_ns())
    ranked = _prioritize_skills(matched, job)
    skills_str = ", ".join(ranked[:5]) if ranked else "Python, Odoo, FastAPI, and PostgreSQL"
    top_pair = " & ".join(ranked[:2]) if ranked else "Python & Full-Stack"
    jd_text = _jd_clean_text(job)
    themes = _jd_focus_summary(jd_text)
    highlights = _relevant_resume_bullets(resume_text, jd_text, [m for m in matched if m], limit=3)
    gh_projects = _relevant_github_projects(github_profile, jd_text, set(m for m in matched if m), limit=2)

    default_greeting, availability_line, default_signoff = _regional_pitch_notes(job)
    co = job.get("company") or "your company"
    title = job.get("title") or "this role"
    hub = outreach_guard.get_region_schedule_info(job.get("location") or "")["hub"]

    if hub in ("switzerland", "germany"):
        greeting = f"Dear Hiring Team at {co},"
        signoff = rng.choice(["Sincerely", "Best regards"])
    elif hub == "us":
        greeting = rng.choice([f"Hi Hiring Team at {co},", f"Hello {co} Engineering Team,"])
        signoff = rng.choice(["Best regards", "Warm regards", "Thanks"])
    else:
        greeting = rng.choice([
            f"{default_greeting} at {co},",
            f"Hi {co} Hiring Team,",
            f"Hello {co} Recruitment Team,",
            f"Dear Recruitment Team at {co},",
        ])
        signoff = rng.choice([default_signoff, "Warm regards", "Best regards", "Thanks and regards"])

    theme_main = themes[0] if themes else "delivering reliable software systems"
    theme_pair = f"{themes[0]} and {themes[1]}" if len(themes) >= 2 else theme_main

    if len(highlights) > 1 and rng.random() < 0.5:
        highlights = list(highlights)
        rng.shuffle(highlights)

    picked_highlights = highlights[:2]
    proj_lines = []
    for gp in gh_projects:
        desc_part = f": {gp['description']}" if gp.get("description") else f" ({', '.join(gp.get('skills', [])[:3])})"
        proj_lines.append(f"{gp['name']}{desc_part} ({gp['url']})")

    ctas = [
        f"My resume is attached for your review. Would you be open to a quick 10-minute call this week about how I can help {co}?",
        f"I have attached my resume and would appreciate the chance to discuss {title} with your team.",
        f"My CV is attached — happy to walk through any of my codebases or past Odoo/API work whenever convenient.",
        f"Please find my resume attached. I would be glad to connect and explore how I can contribute right away at {co}.",
        f"Resume attached. Looking forward to speaking with you about how my background fits {co}'s roadmap.",
    ]
    cta = rng.choice(ctas)

    archetype = (variation_seed % 6) if isinstance(variation_seed, int) else rng.randrange(6)
    summary = p.get("summary", "").strip()
    lead_proj = proj_lines[0] if proj_lines else "my production Odoo ERP & full-stack Python projects on GitHub"

    if archetype == 0:
        bullets = [f"- {h}" for h in picked_highlights] + [f"- GitHub: {pl}" for pl in proj_lines]
        bullets_txt = "\n".join(bullets)
        body_core = (
            f"I saw {co}'s opening for {title} and wanted to reach out directly. "
            f"My practical experience across {skills_str} maps directly to your focus on {theme_pair}.\n\n"
            + (f"Relevant work from my resume and GitHub:\n{bullets_txt}\n\n" if bullets_txt else f"{summary}\n\n")
            + f"{availability_line} {cta}"
        )
    elif archetype == 1:
        p1 = f"I'm a Computer Science engineer working with {skills_str}, and I'm very interested in joining {co} as a {title}."
        p2 = (
            f"Most recently, I focused on {theme_main} — including {picked_highlights[0]} "
            if picked_highlights else f"Recently I've been building around {theme_main}. "
        ) + f"You can also review my work on {lead_proj}."
        body_core = f"{p1}\n\n{p2}\n\n{availability_line} {cta}"
    elif archetype == 2:
        numbered = "\n".join(f"{i+1}. {item}" for i, item in enumerate(picked_highlights + [f"Code sample: {pl}" for pl in proj_lines[:1]]))
        body_core = (
            f"With {co} hiring for {title}, I wanted to share why my background in {top_pair} fits {theme_main}.\n\n"
            + (f"{numbered}\n\n" if numbered else f"{summary}\n\n")
            + f"{availability_line} {cta}"
        )
    elif archetype == 3:
        # Ultra-concise recruiter note
        proof = picked_highlights[0] if picked_highlights else summary
        proj_ref = f" Code on GitHub: {gh_projects[0]['url']}." if gh_projects else ""
        body_core = (
            f"Reaching out regarding {title} at {co}. I build production solutions using {skills_str} — specifically around {theme_main}.\n\n"
            f"Quick snapshot: {proof}{proj_ref}\n\n"
            f"{availability_line} {cta}"
        )
    elif archetype == 4:
        bullets = [f"* {pl}" for pl in proj_lines] + [f"* {h}" for h in picked_highlights[:1]]
        bullets_txt = "\n".join(bullets)
        body_core = (
            f"I'm applying for {title} at {co}. {summary}\n\n"
            f"Since this role emphasizes {theme_pair}, here are two directly relevant builds:\n{bullets_txt}\n\n"
            f"{availability_line} {cta}"
        )
    else:
        bullets = [f"• {h}" for h in picked_highlights[:1]] + [f"• {pl}" for pl in proj_lines]
        bullets_txt = "\n".join(bullets)
        body_core = (
            f"I'd love to be considered for the {title} position at {co}. "
            f"Over my recent projects and ERP engineering work, I've spent significant time with {skills_str} supporting {theme_main}.\n\n"
            + (f"A couple of quick highlights:\n{bullets_txt}\n\n" if bullets_txt else "")
            + f"{availability_line} {cta}"
        )

    links = "\n".join(p.get("links", []))
    letter = f"""{greeting}

{body_core}

{signoff},
{p['name']}
{p.get('phone', '')}
{p['email']}
{links}""".strip() + "\n"
    slot = variation_seed if isinstance(variation_seed, int) else None
    subject = _build_subject(cfg, job, ranked, gh_projects, rng, slot=slot)
    job["_generated_subject"] = subject
    fit_reason = _build_fit_reason(themes, ranked, job.get("exp_label", ""), gh_projects)
    return letter, fit_reason


def _normalize_letter_formatting(cfg, job, letter):
    p = cfg["profile"]
    txt = (letter or "").replace("\r\n", "\n").strip()
    # Break inline greeting: "Hello team at X, as a..." -> "Hello team at X,\n\nAs a..."
    m_greet = re.match(r"^((?:Dear|Hi|Hello)\s+[^,\n]{2,60},)\s+([^\n].+)$", txt, re.S)
    if m_greet:
        g, rest = m_greet.group(1), m_greet.group(2).strip()
        if rest and rest[0].islower():
            rest = rest[0].upper() + rest[1:]
        txt = f"{g}\n\n{rest}"

    # Split overly dense single-block paragraphs into readable 2-sentence paragraphs
    paras = [part.strip() for part in re.split(r"\n{2,}", txt) if part.strip()]
    out_paras = []
    for para in paras:
        if len(para) > 320 and "\n" not in para and not re.match(r"^[-*•\d]", para):
            sents = re.split(r"(?<=[.!?])\s+(?=[A-Z])", para)
            if len(sents) >= 3:
                for i in range(0, len(sents), 2):
                    out_paras.append(" ".join(sents[i:i + 2]).strip())
                continue
        out_paras.append(para)

    txt = "\n\n".join(out_paras)

    # Ensure clean signoff + signature block without duplicating name/signoff
    tail = txt[-220:].lower()
    has_sig_name = p["name"].lower() in tail
    has_email = p["email"].lower() in txt.lower()
    links = " | ".join(p.get("links", []))
    if not has_sig_name:
        _, _, default_signoff = _regional_pitch_notes(job)
        if not re.search(r"(regards|sincerely|thanks),?\s*$", txt, re.I):
            txt += f"\n\n{default_signoff},"
        txt += f"\n{p['name']}\n{p.get('phone', '')} | {p['email']}" + (f"\n{links}" if links else "")
    elif not has_email:
        txt += f"\n{p['email']}" + (f"\n{links}" if links else "")

    return txt.strip() + "\n"


def _ai_prompt(cfg, job, resume_text, github_profile, variation_style=None):
    gh_summary = "\n".join(
        f"- {p['name']} ({p['url']}): {', '.join(p.get('skills', []))} | {p.get('description', '')}"
        for p in _quality_github_projects(github_profile)[:10]
    )
    _, avail_note, _ = _regional_pitch_notes(job)
    styles = [
        "concise 115-word recruiter note leading with top matching build",
        "problem-solution pitch tying company JD priorities to real projects",
        "narrative 2-paragraph engineer-to-engineer note (avoid generic bullet templates)",
        "achievement-first pitch highlighting Odoo/API impact and GitHub links",
    ]
    style = variation_style or random.choice(styles)
    return (
        f"You are helping {cfg['profile']['name']} apply for '{job['title']}' at {job['company']} ({job.get('location') or 'Global'}).\n"
        f"Regional context: {avail_note}\n"
        f"Writing style for this specific email: {style}. Make the subject line and wording distinct from generic cover letters.\n"
        f"STRICT RULES:\n"
        f"1. Format cover_letter with clean double-newline (\\n\\n) paragraph breaks: Greeting on its own line, then 2-3 short readable paragraphs (or 2 concise bullet points), then a brief closing CTA + sign-off. NEVER output one giant unbroken paragraph.\n"
        f"2. Cite ONLY real experience, skills, and GitHub projects from RESUME and GITHUB REPOS below — NEVER claim skills not in the resume (such as C, firmware, or embedded Linux networking).\n"
        f"Return STRICT JSON with keys: subject (concise human email subject <=75 chars), fit_reason (1 short sentence <=20 words), cover_letter (120-180 words plain text, no placeholders).\n\n"
        f"RESUME:\n{resume_text[:4500]}\n\nGITHUB REPOS:\n{gh_summary[:2500]}\n\nJOB:\n{job['description'][:3500]}"
    )


def gemini_letter(cfg, job, resume_text, github_profile=None, variation_style=None):
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        return None
    primary = cfg.get("ai", {}).get("gemini_model", "gemini-flash-lite-latest")
    models = list(dict.fromkeys([primary, "gemini-flash-lite-latest", "gemini-3.8-flash", "gemini-flash-latest", "gemini-3.1-flash-lite"]))
    body = json.dumps({
        "contents": [{"parts": [{"text": _ai_prompt(cfg, job, resume_text, github_profile, variation_style)}]}],
        "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 700, "temperature": 0.9},
    }).encode("utf-8")
    last_err = None
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(key)}"
        req = urllib.request.Request(url, data=body, method="POST", headers={"content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw_txt = json.loads(r.read().decode("utf-8"))["candidates"][0]["content"]["parts"][0]["text"].strip()
                m = re.search(r"\{.*\}", raw_txt, re.S)
                parsed = json.loads(m.group(0) if m else raw_txt)
                letter = (parsed.get("cover_letter") or "").strip()
                if letter:
                    if parsed.get("subject"):
                        job["_generated_subject"] = parsed["subject"].strip()
                    return _normalize_letter_formatting(cfg, job, letter), (parsed.get("fit_reason") or "").strip()
        except Exception as e:
            last_err = f"{model}: {e}"
            continue
    print(f"  (Gemini letter failed: {last_err}; using local JD matcher)")
    return None


def claude_letter(cfg, job, resume_text, matched, github_profile=None, variation_style=None):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    body = json.dumps({
        "model": cfg.get("ai", {}).get("model", "claude-sonnet-5-5"),
        "max_tokens": 700,
        "temperature": 0.9,
        "messages": [{"role": "user", "content": _ai_prompt(cfg, job, resume_text, github_profile, variation_style)}],
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=body,
        method="POST",
        headers={
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw_txt = json.loads(r.read().decode("utf-8"))["content"][0]["text"].strip()
            m = re.search(r"\{.*\}", raw_txt, re.S)
            if m:
                parsed = json.loads(m.group(0))
                letter = (parsed.get("cover_letter") or "").strip()
                if letter:
                    if parsed.get("subject"):
                        job["_generated_subject"] = parsed["subject"].strip()
                    return _normalize_letter_formatting(cfg, job, letter), (parsed.get("fit_reason") or "").strip()
            return _normalize_letter_formatting(cfg, job, raw_txt), ""
    except Exception as e:  # fall back to template
        print(f"  (Claude letter failed: {e}; using local JD matcher)")
        return None


def make_letter(cfg, job, resume_text, matched, github_profile=None, fresh=False, variation_seed=None):
    ai_cfg = cfg.get("ai", {})
    provider = ai_cfg.get("provider", "claude" if ai_cfg.get("use_claude") else "auto")
    sent_hashes = _load_sent_hashes() if fresh else set()
    res = None
    if provider in ("gemini", "auto"):
        res = gemini_letter(cfg, job, resume_text, github_profile)
    if res is None and (provider in ("claude", "auto") or ai_cfg.get("use_claude")):
        res = claude_letter(cfg, job, resume_text, matched, github_profile)

    if res is None:
        base_seed = variation_seed if variation_seed is not None else time.time_ns()
        letter, fit_reason = template_letter(cfg, job, resume_text, matched, github_profile, variation_seed=base_seed)
        if fresh:
            for attempt in range(1, 10):
                h_body = hashlib.sha256(re.sub(r"\s+", " ", letter.strip().lower()).encode("utf-8")).hexdigest()[:20]
                h_subj = hashlib.sha256((job.get("_generated_subject") or "").strip().lower().encode("utf-8")).hexdigest()[:16]
                if h_body not in sent_hashes and h_subj not in sent_hashes:
                    break
                letter, fit_reason = template_letter(cfg, job, resume_text, matched, github_profile, variation_seed=base_seed + attempt * 7)
    else:
        letter, fit_reason = res

    subject = job.get("_generated_subject") or _build_subject(cfg, job, _prioritize_skills(matched, job), [], random.Random(time.time_ns()))
    job["email_subject"] = subject
    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / f"{job['id']}.txt").write_text(letter, encoding="utf-8")
    if job.get("id"):
        con = db()
        con.execute("UPDATE jobs SET fit_reason=COALESCE(NULLIF(?, ''), fit_reason), email_subject=? WHERE id=?", (fit_reason, subject, job["id"]))
        con.commit()
    return letter


# ----------------------------------------------------------------- commands
REGION_DEFS = {
    "kochi": {"label": "Kochi (Infopark)", "keywords": ["kochi", "infopark", "ernakulam", "kakkanad"], "sources": ["infopark"]},
    "trivandrum": {"label": "Trivandrum (Technopark)", "keywords": ["trivandrum", "thiruvananthapuram", "technopark"], "sources": ["technopark"]},
    "kozhikode": {"label": "Kozhikode (CyberPark)", "keywords": ["kozhikode", "calicut", "cyberpark"], "sources": ["cyberpark"]},
    "bengaluru": {"label": "Bengaluru", "keywords": ["bengaluru", "bangalore"], "sources": ["adzuna", "arbeitnow", "remotive"], "adzuna_where": "Bengaluru"},
    "chennai": {"label": "Chennai", "keywords": ["chennai"], "sources": ["adzuna", "arbeitnow", "remotive"], "adzuna_where": "Chennai"},
    "hyderabad": {"label": "Hyderabad", "keywords": ["hyderabad"], "sources": ["adzuna", "arbeitnow", "remotive"], "adzuna_where": "Hyderabad"},
    "pune_mumbai_ncr": {"label": "Pune / Mumbai / Delhi", "keywords": ["pune", "mumbai", "delhi", "ncr", "noida", "gurgaon", "gurugram"], "sources": ["adzuna", "arbeitnow", "remotive"]},
    "uae_gulf": {"label": "UAE / Saudi / Gulf", "keywords": ["uae", "dubai", "emirates", "abu dhabi", "saudi", "riyadh", "qatar", "oman"], "sources": ["jobicy", "remotive", "remoteok"]},
    "europe_uk": {"label": "Europe / UK", "keywords": ["switzerland", "germany", "united kingdom", "uk", "london", "netherlands", "belgium", "france", "europe"], "sources": ["arbeitnow", "jobicy", "remotive"]},
    "north_america": {"label": "USA / Canada", "keywords": ["united states", "usa", "canada", "north america"], "sources": ["remotive", "remoteok", "jobicy"]},
    "apac": {"label": "Singapore / Australia", "keywords": ["singapore", "australia", "apac"], "sources": ["remotive", "remoteok", "jobicy"]},
    "remote": {"label": "Remote / Worldwide", "keywords": ["remote", "worldwide", "anywhere", "homeoffice", "global", "work from home"], "sources": ["remotive", "remoteok", "arbeitnow", "jobicy"]},
}

ROLE_PRESETS = {
    "python": ["python developer", "django developer", "fastapi developer"],
    "odoo": ["odoo developer", "odoo erp"],
    "fullstack": ["full stack developer", "python full stack", "node.js developer"],
    "backend": ["backend developer", "software engineer", "api developer"],
    "frontend": ["frontend developer", "react developer", "angular developer"],
    "ai": ["ai engineer", "ml engineer", "machine learning", "data scientist"],
    "mobile": ["flutter developer", "mobile developer", "android developer"],
    "fresher": ["trainee", "intern", "junior developer", "fresher"],
}


def run_fetch(cfg, demo=False, sync_gh=False, verbose=True, regions=None, role=None):
    s = cfg["search"]
    resume_text = read_resume(cfg["profile"]["resume_path"])
    gh = sync_github_profile(cfg) if sync_gh else load_github_profile(cfg)
    resume_skills = find_skills(resume_text)
    gh_skills = [sk for sk in (gh.get("skills") or []) if sk in SKILLS]
    skills = sorted(set(resume_skills) | set(gh_skills))
    if verbose:
        print(f"Skills detected ({len(skills)}): {', '.join(skills) or 'none'}")
    if not skills:
        raise RuntimeError("No known skills found - check the resume file / extend SKILLS in jobbot.py")

    clean_role = (role or "").strip()
    if clean_role:
        queries = ROLE_PRESETS.get(clean_role.lower(), [clean_role])
        score_titles = list(dict.fromkeys(list(queries) + list(s["titles"])))
    else:
        queries = s["titles"]
        score_titles = s["titles"]

    sel_regions = [r for r in (regions or []) if r in REGION_DEFS]
    configured_enabled = cfg["sources"]["enabled"]
    if demo:
        enabled = ["demo"]
        region_locs = s.get("locations", [])
    elif sel_regions:
        wanted_sources = []
        region_locs = []
        for reg in sel_regions:
            rdef = REGION_DEFS[reg]
            region_locs.extend(rdef["keywords"])
            for src in rdef["sources"]:
                if src in configured_enabled and src not in wanted_sources:
                    wanted_sources.append(src)
        enabled = wanted_sources or configured_enabled
    else:
        enabled = configured_enabled
        region_locs = s.get("locations", [])

    max_exp = s.get("max_experience_years", 3)
    con = db()
    added = 0
    source_stats = {}
    for name in enabled:
        if name not in SOURCES:
            if verbose:
                print(f"  unknown source '{name}', skipping")
            continue
        if verbose:
            print(f"Fetching {name} ...")
        try:
            src_cfg = cfg
            if name == "adzuna" and sel_regions:
                city = next((REGION_DEFS[r].get("adzuna_where") for r in sel_regions if REGION_DEFS[r].get("adzuna_where")), "")
                if city:
                    src_cfg = {**cfg, "sources": {**cfg["sources"], "adzuna": {**cfg["sources"].get("adzuna", {}), "where": city}}}
            jobs = SOURCES[name](src_cfg, queries)
        except Exception as e:
            if verbose:
                print(f"  {name} failed: {e}")
            source_stats[name] = f"error: {e}"
            continue
        src_added = 0
        for j in jobs:
            if sel_regions and "remote" in sel_regions and j.get("source") in ("remotive", "remoteok", "arbeitnow"):
                loc_check = region_locs + ["india"]
            else:
                loc_check = region_locs
            sc, matched, exp_label = score_job(
                j, skills, score_titles, s.get("exclude", []), loc_check, max_exp=max_exp
            )
            if sc is None or sc < s.get("min_score", 25):
                continue
            email_val = j.get("email") or find_email(j["description"])
            try:
                con.execute(
                    """INSERT INTO jobs(source,ext_id,title,company,location,url,description,posted,email,score,matched,exp_label)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        j["source"],
                        j["ext_id"],
                        j["title"],
                        j["company"],
                        j["location"],
                        j["url"],
                        j["description"],
                        j["posted"],
                        email_val,
                        sc,
                        ",".join(matched),
                        exp_label,
                    ),
                )
                added += 1
                src_added += 1
            except sqlite3.IntegrityError:
                pass  # already seen
        source_stats[name] = src_added
    con.commit()
    for row in con.execute("SELECT * FROM jobs WHERE status='new'").fetchall():
        if not (OUT_DIR / f"{row['id']}.txt").exists() or not row["fit_reason"]:
            matched_list = [m for m in (row["matched"] or "").split(",") if m]
            make_letter(cfg, dict(row), resume_text, matched_list, gh)
    return {"added": added, "skills": skills, "sources": source_stats, "regions": sel_regions, "role": clean_role}


def rescore_jobs(cfg):
    s = cfg["search"]
    resume_text = read_resume(cfg["profile"]["resume_path"])
    gh = load_github_profile(cfg)
    skills = sorted(set(find_skills(resume_text)) | {sk for sk in (gh.get("skills") or []) if sk in SKILLS})
    max_exp = s.get("max_experience_years", 3)
    min_score = s.get("min_score", 25)
    con = db()
    rows = con.execute("SELECT * FROM jobs WHERE status='new'").fetchall()
    updated = 0
    skipped = 0
    for row in rows:
        j = dict(row)
        sc, matched, exp_label = score_job(
            j, skills, s["titles"], s.get("exclude", []), s.get("locations", []), max_exp=max_exp
        )
        if sc is None or sc < min_score:
            con.execute("UPDATE jobs SET status='skip', exp_label=? WHERE id=?", (exp_label or "Filtered", j["id"]))
            skipped += 1
        else:
            con.execute(
                "UPDATE jobs SET score=?, matched=?, exp_label=? WHERE id=?",
                (sc, ",".join(matched), exp_label, j["id"]),
            )
            updated += 1
    con.commit()
    return {"updated": updated, "skipped": skipped, "skills": skills}


def cmd_run(cfg, args):
    try:
        res = run_fetch(cfg, demo=args.demo, sync_gh=args.sync_github, verbose=True)
    except Exception as e:
        sys.exit(str(e))
    print(f"\n{res['added']} new matching jobs saved.")
    cmd_list(cfg, argparse.Namespace(status="new", limit=args.top))


def cmd_list(cfg, args):
    con = db()
    rows = con.execute(
        "SELECT * FROM jobs WHERE status=? ORDER BY score DESC LIMIT ?",
        (args.status, args.limit),
    ).fetchall()
    if not rows:
        print("No jobs.")
    for r in rows:
        print(
            f"[{r['id']:>4}] {r['score']:>5}  {r['title'][:48]:<48} | {r['company'][:22]:<22} | "
            f"{(r['location'] or '')[:20]:<20} {'@' if r['email'] else ' '} {r['source']}"
        )


def get_job(con, jid):
    r = con.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
    if not r:
        raise ValueError(f"No job with id {jid}")
    return dict(r)


def cmd_show(cfg, args):
    con = db()
    j = get_job(con, args.id)
    print(
        f"{j['title']} @ {j['company']}  ({j['location']})\n"
        f"Score {j['score']}  matched: {j['matched']}\n"
        f"URL: {j['url']}\nEmail: {j['email'] or '-'}\nStatus: {j['status']}"
        + (f"  Applied: {j['applied_at']}" if j.get("applied_at") else "")
    )
    if j.get("reply_from"):
        print(
            f"\n--- reply ---\nFrom: {j['reply_from']}\nSubject: {j['reply_subject']}\n"
            f"Date: {j['reply_date']}\n{j['reply_snippet']}"
        )
    if j.get("notes"):
        print(f"\nNotes: {j['notes']}")
    print(f"\n{j['description'][:1500]}")
    f = OUT_DIR / f"{j['id']}.txt"
    if f.exists():
        print("\n--- cover letter ---\n" + f.read_text(encoding="utf-8", errors="replace"))


def applied_today(con):
    return con.execute(
        "SELECT COUNT(*) FROM jobs WHERE status IN ('applied','interview','offer','rejected') AND date(applied_at)=?",
        (date.today().isoformat(),),
    ).fetchone()[0]


def _smtp_connect_and_login(cfg):
    sm = cfg.get("apply", {}).get("smtp", {})
    user = (sm.get("user") or "").strip()
    pwd = (os.environ.get(sm.get("password_env", "JOBBOT_SMTP_PASSWORD")) or "").replace(" ", "").strip()
    if not (user and pwd):
        raise RuntimeError("SMTP not configured: set Gmail user and Gmail App Password in Settings & Keys (or JOBBOT_SMTP_PASSWORD env var).")
    host = (sm.get("host") or "smtp.gmail.com").strip()
    port = int(sm.get("port", 465))
    try:
        if port == 587:
            ctx = ssl.create_default_context()
            s = smtplib.SMTP(host, port, timeout=25)
            s.starttls(context=ctx)
        else:
            s = smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=25)
        s.login(user, pwd)
        return s, user
    except smtplib.SMTPAuthenticationError as e:
        raise RuntimeError(
            "Gmail rejected the login (SMTP 535). Enable 2-Step Verification in your Google Account and use a 16-letter Gmail App Password (not your regular Gmail password)."
        ) from e
    except Exception as e:
        raise RuntimeError(f"SMTP connection/login failed ({host}:{port}): {e}") from e


def test_smtp(cfg):
    s, user = _smtp_connect_and_login(cfg)
    try:
        s.noop()
    finally:
        try:
            s.quit()
        except Exception:
            pass
    return {"user": user, "host": cfg["apply"]["smtp"].get("host", "smtp.gmail.com")}


def send_email(cfg, job, letter, subject=None):
    resume = resolve_resume_path(cfg["profile"]["resume_path"])
    if not resume.exists():
        raise RuntimeError(f"Resume not found: {resume}")
    if not (job.get("email") or "").strip():
        raise RuntimeError(f"Job #{job.get('id')} has no recipient HR email.")
    final_subj = (subject or job.get("email_subject") or f"Application for {job['title']} — {cfg['profile']['name']}").strip()
    s, user = _smtp_connect_and_login(cfg)
    try:
        msg = EmailMessage()
        msg_id = make_msgid()
        msg["Message-ID"] = msg_id
        msg["From"] = f"{cfg['profile']['name']} <{user}>"
        msg["To"] = job["email"].strip()
        msg["Subject"] = final_subj
        msg.set_content(letter)
        subtype = {
            "pdf": "pdf",
            "docx": "vnd.openxmlformats-officedocument.wordprocessingml.document",
        }.get(resume.suffix.lstrip(".").lower(), "octet-stream")
        msg.add_attachment(resume.read_bytes(), maintype="application", subtype=subtype, filename=resume.name)
        s.send_message(msg)
        _record_sent_hash(final_subj, letter)
        return msg_id
    finally:
        try:
            s.quit()
        except Exception:
            pass


def cmd_apply(cfg, args):
    con = db()
    for jid in args.ids:
        j = get_job(con, jid)
        if j["status"] == "applied":
            print(f"[{jid}] already applied, skipping")
            continue
        if applied_today(con) >= cfg["apply"].get("max_per_day", 10):
            sys.exit("Daily application limit reached (apply.max_per_day).")
        f = OUT_DIR / f"{jid}.txt"
        matched_list = [m for m in (j["matched"] or "").split(",") if m]
        letter = (
            f.read_text(encoding="utf-8", errors="replace")
            if f.exists()
            else make_letter(cfg, j, read_resume(cfg["profile"]["resume_path"]), matched_list)
        )
        print(f"\n=== [{jid}] {j['title']} @ {j['company']} (score {j['score']}) ===")
        print(letter)
        via_email = bool(j["email"])
        print(f"Method: {'email to ' + j['email'] if via_email else 'open apply page: ' + j['url']}")
        if args.dry_run:
            print("(dry run - nothing sent)")
            continue
        if not args.yes and input("Proceed? [y/N] ").strip().lower() != "y":
            continue
        msg_id = None
        if via_email:
            msg_id = send_email(cfg, j, letter)
        else:
            webbrowser.open(j["url"])
            print(f"Cover letter saved at {f} - paste it into the form.")
            if input("Did you submit the application? [y/N] ").strip().lower() != "y":
                print(f"Not marked applied. Run 'python jobbot.py mark {jid} applied' once submitted.")
                continue
        con.execute(
            "UPDATE jobs SET status='applied', applied_at=?, message_id=COALESCE(?, message_id) WHERE id=?",
            (datetime.now().isoformat(timespec="seconds"), msg_id, jid),
        )
        con.commit()
        print("Marked as applied.")


def apply_jobs_batch(cfg, jids, ignore_limit=False, delay_sec=1.5, delay_range=None, dedupe_domain=False, verify_mx=True, refresh_content=True):
    sm = cfg["apply"]["smtp"]
    safety = cfg.get("safety", {})
    excluded_domains = safety.get("excluded_domains", [])
    if verify_mx and "verify_mx" in safety:
        verify_mx = bool(safety.get("verify_mx", True))

    pwd = (os.environ.get(sm.get("password_env", "JOBBOT_SMTP_PASSWORD")) or "").replace(" ", "").strip()
    if not (sm.get("user") and pwd):
        raise RuntimeError("SMTP not configured: enter your Gmail App Password in Settings & Keys (or set JOBBOT_SMTP_PASSWORD).")
    resume_path = resolve_resume_path(cfg["profile"]["resume_path"])
    if not resume_path.exists():
        raise RuntimeError(f"Resume not found: {resume_path}")
    con = db()
    resume_text = read_resume(cfg["profile"]["resume_path"])
    gh = load_github_profile(cfg)
    max_per_day = cfg["apply"].get("max_per_day", 25)
    sent_domains = {
        outreach_guard.extract_domain(r[0])
        for r in con.execute(
            "SELECT email FROM jobs WHERE status IN ('applied','interview','offer','rejected') AND email IS NOT NULL AND email != ''"
        ).fetchall()
        if r[0]
    }
    sent, skipped, errors = [], [], []
    for idx, jid in enumerate(jids):
        j = get_job(con, jid)
        if j["status"] == "applied":
            skipped.append({"id": jid, "reason": "already applied"})
            continue
        if j["status"] == "bounced":
            skipped.append({"id": jid, "reason": "quarantined bounce"})
            continue
        email_addr = (j.get("email") or "").strip()
        if not email_addr:
            skipped.append({"id": jid, "reason": "no HR email (apply via URL)"})
            continue
        ok_mx, mx_reason = outreach_guard.verify_email_deliverability(
            email_addr, excluded_domains=excluded_domains, check_mx=verify_mx
        )
        if not ok_mx:
            con.execute("UPDATE jobs SET status='bounced', notes=COALESCE(notes,'') || ? WHERE id=?", (f" [MX-Guard: {mx_reason}]", jid))
            con.commit()
            skipped.append({"id": jid, "reason": f"MX-Guard: {mx_reason}"})
            continue
        dom = outreach_guard.extract_domain(email_addr)
        if dedupe_domain and dom and dom in sent_domains:
            skipped.append({"id": jid, "reason": f"company domain {dom} already contacted"})
            continue
        if not ignore_limit and applied_today(con) >= max_per_day:
            errors.append({"id": jid, "error": f"Daily limit reached ({max_per_day}/day)."})
            break
        f = OUT_DIR / f"{jid}.txt"
        matched_list = [m for m in (j["matched"] or "").split(",") if m]
        if refresh_content or not f.exists():
            letter = make_letter(cfg, j, resume_text, matched_list, gh, fresh=True)
        else:
            letter = f.read_text(encoding="utf-8", errors="replace")
        subj_to_send = j.get("email_subject") or None
        try:
            msg_id = send_email(cfg, j, letter, subject=subj_to_send)
            con.execute(
                "UPDATE jobs SET status='applied', applied_at=?, message_id=COALESCE(?, message_id) WHERE id=?",
                (datetime.now().isoformat(timespec="seconds"), msg_id, jid),
            )
            con.commit()
            if dom:
                sent_domains.add(dom)
            sent.append({"id": jid, "title": j["title"], "company": j["company"], "email": email_addr})
            if idx < len(jids) - 1:
                if delay_range and len(delay_range) == 2 and delay_range[1] > 0:
                    time.sleep(random.uniform(delay_range[0], delay_range[1]))
                elif delay_sec > 0:
                    time.sleep(delay_sec)
        except smtplib.SMTPRecipientsRefused as e:
            outreach_guard.quarantine_email(email_addr)
            con.execute("UPDATE jobs SET status='bounced', notes=? WHERE id=?", (f"SMTP rejected: {e}", jid))
            con.commit()
            errors.append({"id": jid, "error": f"Rejected & quarantined {email_addr}: {e}"})
            continue
        except Exception as e:
            errors.append({"id": jid, "error": str(e)})
            break
    return {"sent": sent, "skipped": skipped, "errors": errors}


def cmd_apply_all(cfg, args):
    con = db()
    query = "SELECT * FROM jobs WHERE status='new'"
    params = []
    if args.source:
        query += " AND source=?"
        params.append(args.source)
    if args.min_score is not None:
        query += " AND score >= ?"
        params.append(args.min_score)
    query += " ORDER BY score DESC"
    rows = [dict(r) for r in con.execute(query, params).fetchall()]
    email_jobs = [r for r in rows if r.get("email")]
    web_jobs = [r for r in rows if not r.get("email")]

    max_per_day = cfg["apply"].get("max_per_day", 25)
    remaining = max(0, max_per_day - applied_today(con))
    limit = args.limit if args.limit is not None else (len(email_jobs) if args.ignore_limit else remaining)
    batch = email_jobs[:limit]

    if not batch:
        if email_jobs and remaining == 0 and not args.ignore_limit:
            print(f"Daily limit reached ({max_per_day}/day). Use --ignore-limit or raise apply.max_per_day in config.toml.")
        else:
            print("No queued email jobs match.")
        if web_jobs:
            print(f"\n({len(web_jobs)} job(s) have no email — open their URLs via 'apply <id>'.)")
        return

    print(f"Queued email batch ({len(batch)} of {len(email_jobs)} available; daily remaining: {remaining}):")
    for j in batch:
        print(f"  [{j['id']:>4}] {j['score']:>5}  {j['title'][:45]:<45} | {j['company'][:22]:<22} -> {j['email']}")
    if web_jobs:
        print(f"\nNote: {len(web_jobs)} queued job(s) have no email and will be skipped (use 'apply <id>' for web forms).")
    if args.dry_run:
        print("\n(dry run - nothing sent)")
        return
    if not args.yes and input(f"\nSend {len(batch)} email application(s) with resume attached? [y/N] ").strip().lower() != "y":
        print("Cancelled.")
        return

    try:
        res = apply_jobs_batch(cfg, [j["id"] for j in batch], ignore_limit=args.ignore_limit)
    except Exception as e:
        sys.exit(str(e))
    for item in res["sent"]:
        print(f"  SENT [{item['id']}] {item['title']} @ {item['company']} -> {item['email']}")
    for err in res["errors"]:
        print(f"  STOPPED at [{err['id']}]: {err['error']}")
    print(f"\nDone: {len(res['sent'])} sent, {len(res['skipped'])} skipped, {len(res['errors'])} error(s).")


_FREEMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "outlook.com",
    "hotmail.com", "live.com", "icloud.com", "proton.me", "protonmail.com", "zoho.com",
}


def _decode_mime(val):
    if not val:
        return ""
    parts = []
    for chunk, enc in decode_header(val):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(enc or "utf-8", "replace"))
        else:
            parts.append(chunk)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def _extract_email_body(msg):
    plain = []
    html_parts = []
    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        if part.get_content_maintype() == "multipart":
            continue
        if part.get("Content-Disposition", "").lower().startswith("attachment"):
            continue
        ctype = part.get_content_type()
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        charset = part.get_content_charset() or "utf-8"
        text = payload.decode(charset, "replace")
        if ctype == "text/plain":
            plain.append(text)
        elif ctype == "text/html":
            html_parts.append(strip_html(text))
    raw = "\n".join(plain) if plain else "\n".join(html_parts)
    return re.sub(r"\s+", " ", raw).strip()


def _match_reply_to_job(msg_info, tracked_jobs):
    sender = msg_info["sender_email"].lower()
    reply_to = msg_info["reply_to_email"].lower()
    sender_domain = sender.split("@")[-1] if "@" in sender else ""
    reply_domain = reply_to.split("@")[-1] if "@" in reply_to else ""
    subj_low = msg_info["subject"].lower()
    refs = f"{msg_info['in_reply_to']} {msg_info['references']}".lower()
    body_low = msg_info["body"].lower()
    is_bounce = any(k in sender for k in ("mailer-daemon", "postmaster")) or "delivery status notification" in subj_low

    best = None
    best_score = 0
    for j in tracked_jobs:
        score = 0
        j_email = (j.get("email") or "").strip().lower()
        j_domain = j_email.split("@")[-1] if "@" in j_email else ""
        j_mid = (j.get("message_id") or "").strip().lower()
        j_title = (j.get("title") or "").strip().lower()
        j_company = (j.get("company") or "").strip().lower()

        if j_mid and j_mid in refs:
            score += 100
        if j_email and (sender == j_email or reply_to == j_email):
            score += 50
        elif j_domain and j_domain not in _FREEMAIL_DOMAINS and j_domain in (sender_domain, reply_domain):
            score += 30
        elif is_bounce and j_email and j_email in body_low:
            score += 45

        if j_title and len(j_title) >= 6 and (j_title in subj_low or j_title in body_low[:800]):
            score += 25
        elif j_company:
            comp_word = next(
                (w for w in re.findall(r"[a-z0-9]{4,}", j_company)
                 if w not in ("pvt", "ltd", "private", "limited", "solutions", "technologies", "software", "infotech", "systems", "services", "digital", "india", "global", "labs")),
                "",
            )
            if comp_word and (comp_word in subj_low or comp_word in body_low[:1000]):
                score += 25 if comp_word in subj_low else 15

        if score >= 25 and score > best_score:
            best_score = score
            best = (j, is_bounce)
    return best


def check_replies(cfg, days=30):
    sm = cfg.get("apply", {}).get("smtp", {})
    im = cfg.get("apply", {}).get("imap", {})
    user = sm.get("user", "")
    pwd = os.environ.get(sm.get("password_env", "JOBBOT_SMTP_PASSWORD"))
    if not (user and pwd):
        raise RuntimeError("SMTP/IMAP credentials missing: set [apply.smtp] user and JOBBOT_SMTP_PASSWORD.")

    imap_host = im.get("host") or ("imap.gmail.com" if "gmail" in sm.get("host", "") else sm.get("host", "").replace("smtp.", "imap.", 1))
    imap_port = int(im.get("port", 993))

    con = db()
    tracked = [
        dict(r)
        for r in con.execute(
            "SELECT * FROM jobs WHERE status IN ('applied', 'interview', 'rejected', 'offer', 'bounced') ORDER BY applied_at DESC"
        ).fetchall()
    ]
    if not tracked:
        return {"checked": 0, "matched": 0, "new_replies": 0, "bounces": 0, "matches": []}

    dates = []
    for j in tracked:
        if j.get("applied_at"):
            try:
                dates.append(datetime.fromisoformat(j["applied_at"]).date())
            except ValueError:
                pass
    since_date = (min(dates) - timedelta(days=1)) if dates else (date.today() - timedelta(days=days))
    since_str = since_date.strftime("%d-%b-%Y")

    matches = []
    new_replies = 0
    bounces = 0
    checked = 0
    with imaplib.IMAP4_SSL(imap_host, imap_port) as mail:
        mail.login(user, pwd)
        mail.select("INBOX", readonly=True)
        status, data = mail.search(None, f'(SINCE "{since_str}")')
        if status != "OK" or not data or not data[0]:
            return {"checked": 0, "matched": 0, "new_replies": 0, "bounces": 0, "matches": []}
        msg_nums = data[0].split()
        # Fetch newest last so later replies overwrite older ones if multiple exist on a thread
        for num in msg_nums[-250:]:
            st, msg_data = mail.fetch(num, "(BODY.PEEK[])")
            if st != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                continue
            checked += 1
            msg = email_pkg.message_from_bytes(msg_data[0][1])
            _, sender_email = parseaddr(msg.get("From", ""))
            if sender_email.lower() == user.lower():
                continue
            _, reply_to_email = parseaddr(msg.get("Reply-To", ""))
            subject = _decode_mime(msg.get("Subject", ""))
            from_display = _decode_mime(msg.get("From", ""))
            date_hdr = msg.get("Date", "")
            try:
                dt_iso = parsedate_to_datetime(date_hdr).isoformat(timespec="seconds") if date_hdr else ""
            except Exception:
                dt_iso = date_hdr
            body = _extract_email_body(msg)
            msg_info = {
                "sender_email": sender_email,
                "reply_to_email": reply_to_email,
                "from_display": from_display,
                "subject": subject,
                "date": dt_iso,
                "in_reply_to": msg.get("In-Reply-To", ""),
                "references": msg.get("References", ""),
                "body": body,
            }
            hit = _match_reply_to_job(msg_info, tracked)
            if not hit:
                continue
            job, is_bounce = hit
            subj_saved = f"[Delivery Notice] {subject}" if is_bounce and not subject.startswith("[Delivery") else subject
            snippet = body[:500]
            was_empty = not job.get("replied_at")
            if is_bounce:
                outreach_guard.quarantine_email(job.get("email") or "")
                if job.get("status") != "bounced":
                    con.execute("UPDATE jobs SET status='bounced' WHERE id=?", (job["id"],))
                    job["status"] = "bounced"
                    bounces += 1
            if job.get("reply_date") != dt_iso or job.get("reply_subject") != subj_saved:
                con.execute(
                    """UPDATE jobs
                       SET reply_from=?, reply_subject=?, reply_date=?, reply_snippet=?, replied_at=?
                       WHERE id=?""",
                    (
                        from_display or sender_email,
                        subj_saved,
                        dt_iso,
                        snippet,
                        datetime.now().isoformat(timespec="seconds"),
                        job["id"],
                    ),
                )
                job["replied_at"] = datetime.now().isoformat(timespec="seconds")
                job["reply_date"] = dt_iso
                job["reply_subject"] = subj_saved
                if was_empty and not is_bounce:
                    new_replies += 1
            matches.append({
                "job_id": job["id"],
                "title": job["title"],
                "company": job["company"],
                "from": from_display or sender_email,
                "subject": subj_saved,
                "date": dt_iso,
                "is_bounce": is_bounce,
                "snippet": snippet[:180],
            })
    con.commit()
    return {"checked": checked, "matched": len(matches), "new_replies": new_replies, "bounces": bounces, "matches": matches}


VERIFIED_PARTNER_DIRECTORY = [
    {"company": "Cybrosys Technologies", "location": "Kozhikode (Calicut) / Kochi, Kerala, India", "url": "https://www.cybrosys.com", "email": "career@cybrosys.com", "title": "Odoo / Python Developer", "desc": "Leading Odoo Gold Partner in Calicut & Kochi building Odoo ERP modules, Python backends, and PostgreSQL integrations."},
    {"company": "Steigend IT Solutions", "location": "Kochi, Kerala, India", "url": "https://www.steigendit.com", "email": "info@steigendit.com", "title": "Odoo & Python Developer", "desc": "Odoo partner in Kochi implementing custom ERP modules, FastAPI/Django APIs, and frontend dashboards."},
    {"company": "Banibro IT Solutions", "location": "Coimbatore / Bengaluru, India", "url": "https://www.banibro.com", "email": "info@banibro.com", "title": "Odoo ERP Developer", "desc": "Odoo Gold Partner in South India delivering Python, Odoo, and PostgreSQL ERP implementations."},
    {"company": "Silent Infotech", "location": "Surat / Ahmedabad, India", "url": "https://www.silentinfotech.com", "email": "info@silentinfotech.com", "title": "Odoo Python Developer", "desc": "Odoo Gold Partner building Python, XML, QWeb, and REST API integrations."},
    {"company": "Entrivis Tech", "location": "Surat, Gujarat, India", "url": "https://www.entrivistech.com", "email": "career@entrivistech.com", "title": "Python / Odoo Developer", "desc": "Odoo partner developing Python ERP modules and web integrations."},
    {"company": "Apagen Solutions", "location": "New Delhi / Gurgaon, India", "url": "https://www.apagen.com", "email": "hr@apagen.com", "title": "Odoo / Python Software Engineer", "desc": "Enterprise Odoo implementation partner working with Python, PostgreSQL, and JavaScript."},
    {"company": "Bista Solutions UAE", "location": "Dubai, United Arab Emirates", "url": "https://www.bistasolutions.com", "email": "career@bistasolutions.com", "title": "Odoo Developer / Functional Consultant", "desc": "Odoo Gold Partner in Dubai delivering multi-module ERP rollouts, Python integrations, and POS."},
    {"company": "Azkatech Odoo Experts", "location": "Dubai, United Arab Emirates", "url": "https://www.azkatech.com", "email": "careers@azkatech.com", "title": "Odoo Python Engineer", "desc": "Odoo partner in UAE building custom Odoo apps, Python APIs, and React portals."},
    {"company": "Plennix Technologies", "location": "Dubai, United Arab Emirates", "url": "https://www.plennix.com", "email": "hr@plennix.com", "title": "Odoo Developer", "desc": "Odoo Gold Partner in Dubai specializing in ERP, Python, and PostgreSQL."},
    {"company": "Camptocamp", "location": "Lausanne, Switzerland", "url": "https://www.camptocamp.com", "email": "jobs@camptocamp.com", "title": "Odoo / Python Software Engineer", "desc": "European Odoo Gold Partner developing open-source Python, Odoo, and cloud integrations."},
    {"company": "Braintec AG", "location": "Zurich / Bern, Switzerland", "url": "https://www.braintec.com", "email": "info@braintec.com", "title": "Odoo Developer", "desc": "Swiss Odoo Gold Partner implementing enterprise Python and Odoo systems."},
    {"company": "OBS Solutions GmbH", "location": "Cologne, Germany", "url": "https://www.obs-solutions.com", "email": "jobs@obs-solutions.com", "title": "Odoo Python Developer", "desc": "German Odoo Gold Partner building custom ERP applications."},
    {"company": "Acuity Solutions", "location": "London, United Kingdom", "url": "https://www.acuitysolutions.co.uk", "email": "info@acuitysolutions.co.uk", "title": "ERP / Python Developer", "desc": "UK Odoo Gold Partner delivering Python ERP customizations and integrations."},
    {"company": "Novobi LLC", "location": "Austin, TX, United States", "url": "https://www.novobi.com", "email": "careers@novobi.com", "title": "Odoo / Python Developer", "desc": "US Odoo Gold Partner building Python, PostgreSQL, and web integrations."},
    {"company": "Port Cities Global", "location": "Singapore", "url": "https://www.portcities.net", "email": "careers@portcities.net", "title": "Odoo Python Developer", "desc": "APAC Odoo Gold Partner hiring Python/Odoo engineers across Singapore and Asia."},
]


def audit_mx_queue(cfg):
    safety = cfg.get("safety", {})
    excluded = safety.get("excluded_domains", [])
    con = db()
    rows = con.execute("SELECT id, title, company, email FROM jobs WHERE status='new' AND email IS NOT NULL AND email != ''").fetchall()
    valid, quarantined = 0, []
    for r in rows:
        ok, reason = outreach_guard.verify_email_deliverability(r["email"], excluded_domains=excluded, check_mx=True)
        if ok:
            valid += 1
        else:
            con.execute("UPDATE jobs SET status='bounced', notes=? WHERE id=?", (f"MX-Guard: {reason}", r["id"]))
            quarantined.append({"id": r["id"], "company": r["company"], "email": r["email"], "reason": reason})
    con.commit()
    return {"checked": len(rows), "valid": valid, "quarantined": len(quarantined), "items": quarantined}


def seed_partner_directory(cfg, regions=None):
    con = db()
    resume_text = read_resume(cfg["profile"]["resume_path"])
    gh = load_github_profile(cfg)
    skills = sorted(set(find_skills(resume_text)) | {sk for sk in (gh.get("skills") or []) if sk in SKILLS})
    excluded = cfg.get("safety", {}).get("excluded_domains", [])
    sel_regs = [r for r in (regions or []) if r in REGION_DEFS]
    reg_kws = [kw for r in sel_regs for kw in REGION_DEFS[r]["keywords"]]

    added, skipped = 0, 0
    for idx, p in enumerate(VERIFIED_PARTNER_DIRECTORY, start=1):
        if reg_kws and not any(kw in p["location"].lower() for kw in reg_kws):
            continue
        ok, _ = outreach_guard.verify_email_deliverability(p["email"], excluded_domains=excluded, check_mx=True)
        if not ok:
            skipped += 1
            continue
        ext_id = f"partner-{re.sub(r'[^a-z0-9]+', '-', p['company'].lower()).strip('-')}"
        j = {
            "source": "partners",
            "ext_id": ext_id,
            "title": p["title"],
            "company": p["company"],
            "location": p["location"],
            "url": p["url"],
            "description": p["desc"],
            "posted": date.today().isoformat(),
            "email": p["email"],
        }
        sc, matched, exp_label = score_job(j, skills, cfg["search"]["titles"], [], [], max_exp=cfg["search"].get("max_experience_years", 3))
        sc = max(sc or 0.0, 75.0)
        try:
            con.execute(
                """INSERT INTO jobs(source,ext_id,title,company,location,url,description,posted,email,score,matched,exp_label)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                ("partners", ext_id, j["title"], j["company"], j["location"], j["url"], j["description"], j["posted"], j["email"], sc, ",".join(matched), "0-2 yrs (Partner)"),
            )
            added += 1
        except sqlite3.IntegrityError:
            pass
    con.commit()
    for row in con.execute("SELECT * FROM jobs WHERE source='partners' AND status='new'").fetchall():
        if not (OUT_DIR / f"{row['id']}.txt").exists() or not row["fit_reason"]:
            matched_list = [m for m in (row["matched"] or "").split(",") if m]
            make_letter(cfg, dict(row), resume_text, matched_list, gh)
    return {"added": added, "skipped": skipped}


def cmd_verify_mx(cfg, args):
    if args.email:
        ok, reason = outreach_guard.verify_email_deliverability(args.email, excluded_domains=cfg.get("safety", {}).get("excluded_domains", []), check_mx=True)
        print(f"{args.email}: {'VALID' if ok else 'BLOCKED'} — {reason}")
        return
    res = audit_mx_queue(cfg)
    print(f"Audited {res['checked']} queued email(s): {res['valid']} valid MX, {res['quarantined']} quarantined.")
    for item in res["items"]:
        print(f"  [{item['id']}] {item['company']} ({item['email']}) -> {item['reason']}")


def cmd_autopilot(cfg, args):
    ap = outreach_guard.get_autopilot()
    if args.action == "status":
        print(json.dumps(ap.status(), indent=2))
    elif args.action == "run-once":
        res = ap.run_cycle()
        print("Autopilot cycle result:", res)
    elif args.action == "start":
        ap.start(interval_min=args.interval, max_per_cycle=args.batch)
        print(f"Autopilot running every {args.interval}m (Ctrl+C to stop)...")
        try:
            while True:
                time.sleep(2)
        except KeyboardInterrupt:
            ap.stop()
            print("Stopped.")


def cmd_replies(cfg, args):
    try:
        res = check_replies(cfg, days=args.days)
    except Exception as e:
        sys.exit(str(e))
    print(f"Checked {res['checked']} inbox messages -> {res['matched']} matched ({res['new_replies']} newly replied).")
    for m in res["matches"]:
        print(f"  [{m['job_id']:>4}] {m['title']} @ {m['company']} <- {m['from']} | {m['subject']}")


def cmd_dashboard(cfg, args):
    import dashboard
    dashboard.serve(port=args.port, open_browser=not args.no_open)


def cmd_draft(cfg, args):
    con = db()
    resume_text = read_resume(cfg["profile"]["resume_path"])
    gh = load_github_profile(cfg)
    if args.ids:
        rows = [get_job(con, jid) for jid in args.ids]
    else:
        rows = [dict(r) for r in con.execute("SELECT * FROM jobs WHERE status=? ORDER BY score DESC", (args.status,)).fetchall()]
    if not rows:
        print("No jobs to draft.")
        return
    for j in rows:
        matched_list = [m for m in (j["matched"] or "").split(",") if m]
        make_letter(cfg, j, resume_text, matched_list, gh)
        print(f"[{j['id']:>4}] drafted -> letters/{j['id']}.txt ({j['title']} @ {j['company']})")


def cmd_sync_github(cfg, args):
    gh = sync_github_profile(cfg)
    print(f"Synced GitHub @{gh['username']}: {len(gh['projects'])} project(s), skills: {', '.join(gh['skills'])}")
    for p in gh["projects"]:
        print(f"  - {p['name']}: {', '.join(p['skills'])}")


def cmd_mark(cfg, args):
    con = db()
    get_job(con, args.id)
    con.execute("UPDATE jobs SET status=? WHERE id=?", (args.status, args.id))
    con.commit()
    print("Updated.")


def cmd_export(cfg, args):
    con = db()
    with open(args.file, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([
            "id", "title", "company", "location", "email", "score", "status",
            "applied_at", "replied_at", "reply_from", "reply_subject", "notes", "url",
        ])
        for r in con.execute("SELECT * FROM jobs ORDER BY score DESC"):
            w.writerow([
                r["id"],
                r["title"],
                r["company"],
                r["location"],
                r["email"],
                r["score"],
                r["status"],
                r["applied_at"],
                r["replied_at"],
                r["reply_from"],
                r["reply_subject"],
                r["notes"],
                r["url"],
            ])
    print(f"Wrote {args.file}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="fetch + score + draft letters")
    r.add_argument("--demo", action="store_true", help="use bundled sample jobs (offline test)")
    r.add_argument("--sync-github", action="store_true", help="refresh GitHub repos/skills before scoring")
    r.add_argument("--top", type=int, default=20)
    sg = sub.add_parser("sync-github", help="fetch skills and project highlights from GitHub profile")
    l = sub.add_parser("list", help="list saved jobs")
    l.add_argument("--status", default="new")
    l.add_argument("--limit", type=int, default=30)
    s = sub.add_parser("show", help="show a job and its letter")
    s.add_argument("id", type=int)
    a = sub.add_parser("apply", help="apply to one or more job ids")
    a.add_argument("ids", type=int, nargs="+")
    a.add_argument("--dry-run", action="store_true")
    a.add_argument("--yes", action="store_true", help="skip email confirmation")
    aa = sub.add_parser("apply-all", help="batch-apply to queued email jobs with one confirmation")
    aa.add_argument("--source", default=None, help="filter by source (e.g. infopark)")
    aa.add_argument("--min-score", type=float, default=None)
    aa.add_argument("--limit", type=int, default=None, help="max emails to send in this batch")
    aa.add_argument("--ignore-limit", action="store_true", help="bypass apply.max_per_day")
    aa.add_argument("--dry-run", action="store_true")
    aa.add_argument("--yes", action="store_true", help="skip single confirmation prompt")
    m = sub.add_parser("mark", help="set status (new/applied/interview/rejected/offer/skip)")
    m.add_argument("id", type=int)
    m.add_argument("status")
    d = sub.add_parser("draft", help="re-draft cover letters based on job descriptions")
    d.add_argument("ids", type=int, nargs="*", help="specific job ids (omit for all matching --status)")
    d.add_argument("--status", default="new")
    rep = sub.add_parser("replies", help="check Gmail inbox via IMAP for replies to applied jobs")
    rep.add_argument("--days", type=int, default=30)
    dash = sub.add_parser("dashboard", help="launch local web tracker dashboard")
    dash.add_argument("--port", type=int, default=8765)
    dash.add_argument("--no-open", action="store_true", help="do not auto-open browser")
    e = sub.add_parser("export", help="export tracker to CSV")
    e.add_argument("file", nargs="?", default="applications.csv")
    vx = sub.add_parser("verify-mx", help="verify DNS MX deliverability for an email or queued jobs")
    vx.add_argument("email", nargs="?", default=None)
    ap_cmd = sub.add_parser("autopilot", help="manage 24/7 autonomous outreach cycle")
    ap_cmd.add_argument("action", choices=["status", "run-once", "start"])
    ap_cmd.add_argument("--interval", type=int, default=30)
    ap_cmd.add_argument("--batch", type=int, default=3)
    args = ap.parse_args()
    cfg = load_config()
    try:
        dict(
            run=cmd_run, list=cmd_list, show=cmd_show, apply=cmd_apply, apply_all=cmd_apply_all,
            mark=cmd_mark, draft=cmd_draft, sync_github=cmd_sync_github, replies=cmd_replies,
            dashboard=cmd_dashboard, export=cmd_export, verify_mx=cmd_verify_mx, autopilot=cmd_autopilot,
        )[args.cmd.replace("-", "_")](cfg, args)
    except (ValueError, RuntimeError) as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
