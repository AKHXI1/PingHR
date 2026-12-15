import hashlib
from html.parser import HTMLParser
import ipaddress
import json
import re
import socket
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from datetime import date, datetime

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from backend.config import PREMIUM_SOURCES, ROOT_DIR
from backend.database import db_write_lock, safe_commit
from backend.models import DEFAULT_ENABLED_SOURCES, JobListing, SentHash, UserDismissedJob, UserJob, UserProfile, utcnow
from backend.services.matcher import (
    REGION_DEFS,
    extract_experience,
    find_skills,
    generate_cover_letter,
    get_profile_skills,
    http_json,
    matches_target_regions,
    score_job,
    strip_html,
)

ALL_SOURCES = (
    "infopark",
    "technopark",
    "cyberpark",
    "remotive",
    "remoteok",
    "arbeitnow",
    "jobicy",
    "weworkremotely",
    "himalayas",
    "workingnomads",
    "hn_hiring",
    "greenhouse",
    "lever",
    "ashby",
    "smartrecruiters",
    "workday",
    "adzuna",
    "jsearch",
    "jooble",
    "linkedin",
    "partners",
    "company_careers",
)

DEFAULT_CAREER_SITES: list[dict] = []

ROLE_PRESETS = {
    "python": ["python developer", "django developer", "fastapi developer"],
    "fullstack": ["full stack developer", "software engineer", "node.js developer"],
    "backend": ["backend developer", "backend engineer", "api developer"],
    "frontend": ["frontend developer", "react developer", "typescript developer"],
    "ai": ["ai engineer", "ml engineer", "machine learning", "data scientist"],
    "data": ["data analyst", "data engineer", "analytics engineer"],
    "devops": ["devops engineer", "cloud engineer", "site reliability engineer"],
    "mobile": ["flutter developer", "mobile developer", "android developer"],
    "fresher": ["junior developer", "graduate engineer", "software engineer intern"],
}

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

VERIFIED_PARTNER_DIRECTORY = [
    {"company": "GitLab", "location": "Remote - Worldwide", "url": "https://about.gitlab.com/jobs/all-jobs/", "email": "", "title": "Backend / Full Stack Engineer", "desc": "All-remote DevSecOps platform hiring Python, Go, Ruby, React, TypeScript, and PostgreSQL engineers worldwide."},
    {"company": "Canonical", "location": "Remote - Global", "url": "https://canonical.com/careers", "email": "", "title": "Python / Cloud Software Engineer", "desc": "Distributed open-source infrastructure team hiring Python, Go, Kubernetes, Linux, and DevOps engineers globally."},
    {"company": "Automattic", "location": "Remote - Worldwide", "url": "https://automattic.com/work-with-us/", "email": "", "title": "JavaScript / Full Stack Developer", "desc": "Distributed product engineering company building web platforms with React, TypeScript, Node.js, PHP, and MySQL."},
    {"company": "Grafana Labs", "location": "Remote - North America & Europe", "url": "https://grafana.com/about/careers/open-positions/", "email": "", "title": "Frontend / Go / DevOps Engineer", "desc": "Remote-first observability company hiring React, TypeScript, Go, Kubernetes, and cloud engineers."},
    {"company": "Stripe", "location": "United States / UK / Ireland / Singapore / Remote", "url": "https://stripe.com/jobs/search", "email": "", "title": "Software Engineer (Backend / Full Stack)", "desc": "Global payments infrastructure engineering across Python, Java, Go, Ruby, React, TypeScript, and distributed systems."},
    {"company": "Cloudflare", "location": "United States / UK / Germany / Singapore / Remote", "url": "https://www.cloudflare.com/careers/jobs/", "email": "", "title": "Systems / Backend / Security Engineer", "desc": "Edge network and cloud security engineering using Go, Rust, Python, TypeScript, Kubernetes, and Linux."},
    {"company": "Databricks", "location": "United States / Netherlands / India / Remote", "url": "https://www.databricks.com/company/careers/open-positions", "email": "", "title": "Data / ML / Backend Engineer", "desc": "Data & AI platform teams hiring Python, SQL, Spark, Scala, Kubernetes, and machine learning engineers."},
    {"company": "Postman", "location": "Bengaluru, India / San Francisco, US / Remote", "url": "https://www.postman.com/company/careers/", "email": "", "title": "Full Stack / Node.js / React Engineer", "desc": "API platform engineering teams building Node.js, TypeScript, React, microservices, and cloud tooling."},
    {"company": "BrowserStack", "location": "Mumbai / Remote, India / Global", "url": "https://www.browserstack.com/careers", "email": "", "title": "Software / QA Automation / DevOps Engineer", "desc": "Developer testing cloud hiring JavaScript, Node.js, Python, Java, Docker, and cloud infrastructure engineers."},
    {"company": "Careem", "location": "Dubai, United Arab Emirates / Remote", "url": "https://www.careem.com/en-ae/careers/", "email": "", "title": "Software / Data / Mobile Engineer", "desc": "MENA super-app engineering teams hiring Python, Java, Go, Kotlin, Swift, React, and AWS engineers."},
]

_INFOPARK_IT_WORDS = {
    "python", "odoo", "django", "fastapi", "flask", "erp", "backend", "full stack", "fullstack",
    "software", "developer", "engineer", "programmer", "ai", "ml", "trainee", "intern",
    "junior", "jr", "api", "web", "data", "react", "node", "java", "devops", "qa",
}


def find_email_in_text(text: str) -> str:
    from backend.services.outreach import extract_emails_from_html

    raw = text or ""
    body = re.sub(r"<(header|nav|footer|script|style)\b[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    for candidate_text in (body, raw):
        for m in extract_emails_from_html(candidate_text, allow_freemail=True):
            if re.search(r"@(infopark\.in|ulcyberpark\.com|technopark\.in|cyberparkkerala\.org)$", m, re.I):
                continue
            return m
    return ""


_SOURCE_CACHE_TTL = 240.0  # 4 minutes so 5-minute refresh cycles fetch live jobs
_SOURCE_CACHE_LOCK = threading.Lock()
_SOURCE_CACHE: dict[tuple, tuple[float, list[dict]]] = {}


def _http_get_text(url: str, headers: dict | None = None, timeout: int = 10) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _src_remotive(queries: list[str], **_):
    def _one(q: str):
        try:
            return http_json("https://remotive.com/api/remote-jobs?search=" + urllib.parse.quote(q), timeout=10).get("jobs", [])
        except Exception:
            return []

    seen = {}
    qs = (queries or ["software developer"])[:3]
    with ThreadPoolExecutor(max_workers=max(1, len(qs))) as pool:
        for batch in pool.map(_one, qs):
            for j in batch:
                raw_desc = j.get("description") or ""
                seen[str(j["id"])] = dict(
                    source="remotive",
                    ext_id=str(j["id"]),
                    title=j["title"],
                    company=j["company_name"],
                    location=j.get("candidate_required_location", "Remote"),
                    url=j["url"],
                    description=strip_html(raw_desc),
                    email=find_email_in_text(raw_desc),
                    posted=j.get("publication_date", ""),
                )
    return list(seen.values())


def _src_remoteok(queries: list[str], **_):
    data = http_json("https://remoteok.com/api", timeout=10)
    out = []
    for j in data:
        if not isinstance(j, dict) or "position" not in j:
            continue
        raw_desc = j.get("description") or ""
        out.append(dict(
            source="remoteok",
            ext_id=str(j["id"]),
            title=j["position"],
            company=j.get("company", ""),
            location=j.get("location") or "Remote",
            url=j.get("url", ""),
            description=strip_html(raw_desc) + " " + " ".join(j.get("tags", [])),
            email=find_email_in_text(raw_desc),
            posted=j.get("date", ""),
        ))
    return out


def _src_arbeitnow(queries: list[str], **_):
    data = http_json("https://www.arbeitnow.com/api/job-board-api", timeout=10)
    out = []
    for j in data.get("data", []):
        raw_desc = j.get("description") or ""
        out.append(dict(
            source="arbeitnow",
            ext_id=j["slug"],
            title=j["title"],
            company=j["company_name"],
            location=("Remote - " if j.get("remote") else "") + j.get("location", ""),
            url=j["url"],
            description=strip_html(raw_desc) + " " + " ".join(j.get("tags", [])),
            email=find_email_in_text(raw_desc),
            posted=str(j.get("created_at", "")),
        ))
    return out


def _src_jobicy(queries: list[str], **_):
    tags = ["python", "dev", "react"]

    def _one(tag: str):
        try:
            return http_json(f"https://jobicy.com/api/v2/remote-jobs?count=30&tag={tag}", timeout=10).get("jobs", [])
        except Exception:
            return []

    seen = {}
    with ThreadPoolExecutor(max_workers=len(tags)) as pool:
        for batch in pool.map(_one, tags):
            for j in batch:
                jid = str(j.get("id") or j.get("url") or "")
                if not jid:
                    continue
                raw_desc = j.get("jobDescription") or ""
                seen[jid] = dict(
                    source="jobicy",
                    ext_id=jid,
                    title=j.get("jobTitle", ""),
                    company=j.get("companyName", ""),
                    location=j.get("jobGeo") or "Remote",
                    url=j.get("url", ""),
                    description=strip_html(raw_desc),
                    email=find_email_in_text(raw_desc),
                    posted=j.get("pubDate", ""),
                )
    return list(seen.values())


def _src_adzuna(queries: list[str], adzuna_cfg: dict | None = None, **_):
    a = adzuna_cfg or {}
    if not a.get("app_id") or not a.get("app_key"):
        return []

    def _one(q: str):
        country = (a.get("country") or "").strip().lower() or "us"
        url = (
            f"https://api.adzuna.com/v1/api/jobs/{country}/search/1"
            f"?app_id={urllib.parse.quote(a['app_id'])}&app_key={urllib.parse.quote(a['app_key'])}"
            f"&results_per_page=50&what={urllib.parse.quote(q)}"
            + (f"&where={urllib.parse.quote(a['where'])}" if a.get("where") else "")
        )
        try:
            return http_json(url, timeout=10).get("results", [])
        except Exception:
            return []

    seen = {}
    qs = (queries or ["software developer"])[:4]
    with ThreadPoolExecutor(max_workers=max(1, len(qs))) as pool:
        for batch in pool.map(_one, qs):
            for j in batch:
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


def _parse_infopark_rows(raw_html: str):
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


def _not_expired(deadline_str: str) -> bool:
    if not deadline_str:
        return True
    for fmt in ("%d %b %Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(deadline_str.strip(), fmt).date() >= date.today()
        except ValueError:
            pass
    return True


def _src_infopark(queries: list[str], exclude: list[str] | None = None, known_ext_ids: set[str] | None = None, **_):
    excl = [x.lower() for x in (exclude or [])]
    title_words = {w.lower() for q in queries for w in q.split() if len(w) > 1} | _INFOPARK_IT_WORDS
    known = known_ext_ids or set()
    candidates = {}
    campuses = (
        ("https://infopark.in/companies-job/infopark-kochi-phase-1", "Infopark Kochi Phase 1, Kerala, India"),
        ("https://infopark.in/companies-job/infopark-kochi-phase-2", "Infopark Kochi Phase 2, Kerala, India"),
        ("https://infopark.in/companies-job/i-by-infopark-ernakulam-south-metro-station", "i by Infopark, Kochi, Kerala, India"),
    )

    def _fetch_campus(pair):
        campus_url, campus_loc = pair
        rows_out = []
        try:
            first_html = _http_get_text(campus_url, timeout=9)
            for row in _parse_infopark_rows(first_html):
                row["location"] = campus_loc
                rows_out.append(row)
            page_nums = [int(p) for p in re.findall(r"page=(\d+)", first_html)]
            max_page = min(max(page_nums, default=1), 10)
            if max_page > 1:
                with ThreadPoolExecutor(max_workers=4) as pool:
                    for page_rows in pool.map(
                        lambda p: _parse_infopark_rows(_http_get_text(f"{campus_url}?page={p}", timeout=8)),
                        range(2, max_page + 1),
                    ):
                        for row in page_rows:
                            row["location"] = campus_loc
                            rows_out.append(row)
        except Exception:
            pass
        return rows_out

    with ThreadPoolExecutor(max_workers=3) as pool:
        for batch in pool.map(_fetch_campus, campuses):
            for row in batch:
                candidates.setdefault(row["url"], row)

    filtered = [
        row for row in candidates.values()
        if not any(x in row["title"].lower() for x in excl)
        and _not_expired(row["deadline"])
        and any(re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", row["title"].lower()) for w in title_words)
        and row["url"].rstrip("/").split("/")[-1] not in known
    ]

    def _detail(row):
        ext_id = row["url"].rstrip("/").split("/")[-1]
        desc = f"Deadline: {row['deadline']}."
        email_addr = ""
        apply_u = ""
        try:
            raw = _http_get_text(row["url"], timeout=8)
            email_addr = find_email_in_text(raw)
            body_m = re.search(r"<body[^>]*>(.*?)(?:<footer|$)", raw, re.S | re.I)
            body = re.sub(r"<(header|nav|script|style).*?</\1>", " ", body_m.group(1) if body_m else raw, flags=re.S | re.I)
            if not email_addr:
                email_addr = find_email_in_text(body)
            detail_text = strip_html(re.sub(r"<img[^>]*>", " ", body, flags=re.I))
            if detail_text:
                desc = f"Deadline: {row['deadline']}. {detail_text}"
        except Exception:
            pass
        return dict(
            source="infopark", ext_id=ext_id, title=row["title"], company=row["company"],
            location=row.get("location", "Infopark, Kochi, Kerala, India"),
            url=row["url"], apply_url=apply_u, description=desc, posted=row["posted"], email=email_addr,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(_detail, filtered[:60]))


def _src_technopark(queries: list[str], exclude: list[str] | None = None, known_ext_ids: set[str] | None = None, **_):
    import html
    excl = [x.lower() for x in (exclude or [])]
    title_words = {w.lower() for q in queries for w in q.split() if len(w) > 1} | _INFOPARK_IT_WORDS
    known = known_ext_ids or set()
    first_page = json.loads(_http_get_text("https://technopark.in/api/paginated-jobs?page=1&search=&type=", timeout=10))
    last_page = min(int(first_page.get("last_page", 1)), 10)
    raw_jobs = list(first_page.get("data", []))
    if last_page > 1:
        with ThreadPoolExecutor(max_workers=4) as pool:
            for items in pool.map(
                lambda p: json.loads(_http_get_text(f"https://technopark.in/api/paginated-jobs?page={p}&search=&type=", timeout=8)).get("data", []),
                range(2, last_page + 1),
            ):
                raw_jobs.extend(items)

    candidates = []
    for item in raw_jobs:
        jid = str(item.get("id", ""))
        title = item.get("job_title", "")
        if not jid or jid in known or not _not_expired(item.get("closing_date") or ""):
            continue
        t_low = title.lower()
        if any(x in t_low for x in excl):
            continue
        if any(re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", t_low) for w in title_words):
            candidates.append(item)

    def _detail(item):
        jid = str(item["id"])
        url = f"https://technopark.in/job-details/{jid}?job={urllib.parse.quote(item.get('job_title', ''))}"
        comp = (item.get("company") or {}).get("company", "")
        email_addr = ""
        desc = f"Closing date: {item.get('closing_date', '')}."
        try:
            raw = _http_get_text(f"https://technopark.in/job-details/{jid}", timeout=8)
            m = re.search(r'data-page="([^"]+)"', raw)
            if m:
                jl = (json.loads(html.unescape(m.group(1))).get("props", {}) or {}).get("jobListing") or {}
                raw_body = jl.get("job_description") or ""
                email_addr = (jl.get("contact_email") or "").strip() or find_email_in_text(raw_body)
                body_txt = strip_html(raw_body)
                if body_txt:
                    desc = f"Closing date: {item.get('closing_date', '')}. Email: {email_addr}. {body_txt}"
            if not email_addr:
                email_addr = find_email_in_text(raw)
        except Exception:
            pass
        return dict(
            source="technopark", ext_id=jid, title=item.get("job_title", ""), company=comp,
            location="Technopark, Trivandrum, Kerala, India", url=url,
            description=desc, posted=item.get("posted_date", ""), email=email_addr,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(_detail, candidates[:60]))


def _src_cyberpark(queries: list[str], exclude: list[str] | None = None, known_ext_ids: set[str] | None = None, **_):
    excl = [x.lower() for x in (exclude or [])]
    title_words = {w.lower() for q in queries for w in q.split() if len(w) > 1} | _INFOPARK_IT_WORDS
    known = known_ext_ids or set()
    raw = _http_get_text("https://ulcyberpark.com/jobs", timeout=10)
    candidates = []
    for tr in re.findall(r"<tr>(.*?)</tr>", raw, re.S | re.I):
        tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)
        if len(tds) < 3:
            continue
        m_url = re.search(r'href=["\']([^"\']*job_vacancy\?job_id=(\d+))["\']', tds[2], re.I)
        if not m_url or m_url.group(2) in known:
            continue
        title_block = strip_html(tds[0])
        m_date = re.search(r"closing date:\s*([0-9-]+)", title_block, re.I)
        closing = m_date.group(1) if m_date else ""
        title = re.sub(r"closing date:.*$", "", title_block, flags=re.I).strip()
        if not _not_expired(closing):
            continue
        t_low = title.lower()
        if any(x in t_low for x in excl):
            continue
        if any(re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", t_low) for w in title_words):
            candidates.append(dict(ext_id=m_url.group(2), title=title, company=strip_html(tds[1]), closing=closing, url=m_url.group(1)))

    def _detail(item):
        desc = f"Closing date: {item['closing']}."
        email_addr = ""
        try:
            d_html = _http_get_text(item["url"], timeout=8)
            email_addr = find_email_in_text(d_html)
            idx = d_html.find("Job Details")
            body = re.sub(r"<(script|style).*?</\1>", " ", d_html[idx:] if idx != -1 else d_html, flags=re.S | re.I)
            txt = strip_html(body)
            if txt:
                desc = f"Closing date: {item['closing']}. {txt}"
        except Exception:
            pass
        return dict(
            source="cyberpark", ext_id=item["ext_id"], title=item["title"], company=item["company"],
            location="UL CyberPark, Kozhikode (Calicut), Kerala, India",
            url=item["url"], description=desc, posted="", email=email_addr,
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(_detail, candidates[:40]))


def _src_weworkremotely(**_):
    import xml.etree.ElementTree as ET
    feeds = (
        "https://weworkremotely.com/categories/remote-programming-jobs.rss",
        "https://weworkremotely.com/categories/remote-full-stack-programming-jobs.rss",
        "https://weworkremotely.com/categories/remote-back-end-programming-jobs.rss",
        "https://weworkremotely.com/categories/remote-front-end-programming-jobs.rss",
        "https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss",
    )

    def _one(feed_url: str):
        try:
            raw_xml = _http_get_text(feed_url, timeout=9)
            return ET.fromstring(raw_xml).findall("./channel/item")
        except Exception:
            return []

    seen = {}
    with ThreadPoolExecutor(max_workers=len(feeds)) as pool:
        for items in pool.map(_one, feeds):
            for item in items:
                link = (item.findtext("link") or item.findtext("guid") or "").strip()
                clean_link = link.split("?", 1)[0].strip()
                raw_title = (item.findtext("title") or "").strip()
                if not clean_link or not raw_title:
                    continue
                if ":" in raw_title:
                    company, title = [x.strip() for x in raw_title.split(":", 1)]
                else:
                    company, title = "", raw_title
                ext_id = clean_link.rstrip("/").split("/")[-1]
                region = (item.findtext("region") or "Remote").strip() or "Remote"
                raw_desc = item.findtext("description") or ""
                seen[ext_id] = dict(
                    source="weworkremotely",
                    ext_id=ext_id,
                    title=title,
                    company=company,
                    location=f"Remote ({region})",
                    url=clean_link,
                    description=strip_html(raw_desc),
                    email=find_email_in_text(raw_desc),
                    posted=(item.findtext("pubDate") or "").strip(),
                )
    return list(seen.values())


def _src_himalayas(**_):
    def _one(offset: int):
        try:
            return http_json(f"https://himalayas.app/jobs/api?limit=50&offset={offset}", timeout=10).get("jobs", [])
        except Exception:
            return []

    seen = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        for batch in pool.map(_one, (0, 50)):
            for j in batch:
                ext_id = str(j.get("guid") or j.get("applicationLink") or "").rstrip("/").split("/")[-1]
                if not ext_id:
                    continue
                locs = [str(x).strip() for x in (j.get("locationRestrictions") or []) if x]
                loc_str = "Remote - " + ", ".join(locs[:3]) if locs else "Remote (Worldwide)"
                cats = " ".join(j.get("categories") or [])
                raw_desc = j.get("description") or j.get("excerpt") or ""
                seen[ext_id] = dict(
                    source="himalayas",
                    ext_id=ext_id,
                    title=j.get("title") or "",
                    company=j.get("companyName") or "",
                    location=loc_str,
                    url=j.get("applicationLink") or j.get("guid") or "",
                    description=strip_html(raw_desc) + (f" {cats}" if cats else ""),
                    email=find_email_in_text(raw_desc),
                    posted=str(j.get("pubDate") or ""),
                )
    return list(seen.values())


def _src_hn_hiring(**_):
    data = http_json("https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=1", timeout=10)
    hits = data.get("hits") or []
    if not hits:
        return []
    story_id = str(hits[0].get("objectID") or "")
    if not story_id:
        return []
    thread = http_json(f"https://hn.algolia.com/api/v1/items/{story_id}", timeout=10)
    out = []
    for child in (thread.get("children") or [])[:160]:
        raw_html = child.get("text") or ""
        if not raw_html:
            continue
        text = strip_html(raw_html)
        if len(text) < 40:
            continue
        first_line = re.split(r"[\n\r]| {2,}", raw_html.split("<p>")[0])[0]
        header = strip_html(first_line)
        parts = [p.strip() for p in header.split("|") if p.strip()]
        company = parts[0][:120] if parts else "YC / HN Startup"
        title = parts[1][:160] if len(parts) >= 2 else "Software Engineer"
        loc = next((p for p in parts[1:] if any(k in p.lower() for k in ("remote", "onsite", "hybrid", "usa", "uk", "eu", "india", "sf", "ny", "london", "berlin"))), "Remote / Startup")
        cid = str(child.get("id") or "")
        out.append(dict(
            source="hn_hiring",
            ext_id=cid,
            title=title,
            company=company,
            location=loc[:150],
            url=f"https://news.ycombinator.com/item?id={cid}",
            description=text,
            posted=str(child.get("created_at") or ""),
            email=find_email_in_text(raw_html) or find_email_in_text(text),
        ))
    return out


def _src_greenhouse(ats_boards: dict | None = None, **_):
    slugs = (ats_boards or {}).get("greenhouse") or ["gitlab", "stripe", "figma", "postman", "databricks", "cloudflare", "datadog", "airbnb", "discord"]
    clean_slugs = [str(s).strip().lower() for s in slugs[:12] if str(s).strip()]

    def _board(clean: str):
        items = []
        try:
            data = http_json(f"https://boards-api.greenhouse.io/v1/boards/{urllib.parse.quote(clean)}/jobs?content=true", timeout=12)
            for j in (data.get("jobs") or [])[:40]:
                loc = (j.get("location") or {}).get("name") or ""
                raw_content = j.get("content") or ""
                items.append(dict(
                    source="greenhouse",
                    ext_id=f"{clean}-{j.get('id')}",
                    title=j.get("title") or "",
                    company=j.get("company_name") or clean.capitalize(),
                    location=loc,
                    url=j.get("absolute_url") or "",
                    description=strip_html(raw_content),
                    email=find_email_in_text(raw_content),
                    posted=str(j.get("updated_at") or j.get("first_published") or ""),
                ))
        except Exception:
            pass
        return items

    out = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for batch in pool.map(_board, clean_slugs[:8]):
            out.extend(batch)
    return out


def _src_lever(ats_boards: dict | None = None, **_):
    slugs = (ats_boards or {}).get("lever") or ["spotify", "palantir"]
    clean_slugs = [str(s).strip().lower() for s in slugs[:12] if str(s).strip()]

    def _board(clean: str):
        items_out = []
        try:
            items = http_json(f"https://api.lever.co/v0/postings/{urllib.parse.quote(clean)}?mode=json", timeout=12)
            if isinstance(items, list):
                for j in items[:40]:
                    cats = j.get("categories") or {}
                    loc = cats.get("location") or ", ".join(cats.get("allLocations") or []) or j.get("workplaceType") or ""
                    raw_desc = j.get("description") or j.get("descriptionPlain") or ""
                    items_out.append(dict(
                        source="lever",
                        ext_id=f"{clean}-{j.get('id')}",
                        title=j.get("text") or "",
                        company=clean.capitalize(),
                        location=loc,
                        url=j.get("hostedUrl") or j.get("applyUrl") or "",
                        apply_url=j.get("applyUrl") or "",
                        description=strip_html(raw_desc),
                        email=find_email_in_text(raw_desc),
                        posted=str(j.get("createdAt") or ""),
                    ))
        except Exception:
            pass
        return items_out

    out = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for batch in pool.map(_board, clean_slugs[:8]):
            out.extend(batch)
    return out


def _src_ashby(ats_boards: dict | None = None, **_):
    slugs = (ats_boards or {}).get("ashby") or ["linear", "ramp"]
    clean_slugs = [str(s).strip().lower() for s in slugs[:12] if str(s).strip()]

    def _board(clean: str):
        items_out = []
        try:
            data = http_json(f"https://api.ashbyhq.com/posting-api/job-board/{urllib.parse.quote(clean)}", timeout=12)
            for j in (data.get("jobs") or [])[:40]:
                loc = j.get("location") or ("Remote" if j.get("isRemote") else "")
                raw_html_desc = j.get("descriptionHtml") or ""
                plain_desc = j.get("descriptionPlain") or ""
                items_out.append(dict(
                    source="ashby",
                    ext_id=f"{clean}-{j.get('id')}",
                    title=j.get("title") or "",
                    company=clean.capitalize(),
                    location=loc,
                    url=j.get("jobUrl") or j.get("applyUrl") or "",
                    apply_url=j.get("applyUrl") or "",
                    description=plain_desc or strip_html(raw_html_desc),
                    email=find_email_in_text(raw_html_desc) or find_email_in_text(plain_desc),
                    posted=str(j.get("publishedAt") or ""),
                ))
        except Exception:
            pass
        return items_out

    out = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for batch in pool.map(_board, clean_slugs[:8]):
            out.extend(batch)
    return out


def _http_post_json(url: str, payload: dict, headers: dict | None = None, timeout: int = 10):
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "User-Agent": "Mozilla/5.0",
            "Content-Type": "application/json",
            "Accept": "application/json",
            **(headers or {}),
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _src_workingnomads(**_):
    data = http_json("https://www.workingnomads.com/api/exposed_jobs/", timeout=10)
    out = []
    for j in (data if isinstance(data, list) else [])[:150]:
        url = j.get("url") or ""
        if not url:
            continue
        ext_id = url.rstrip("/").split("/")[-1]
        tags = j.get("tags") or ""
        out.append(dict(
            source="workingnomads",
            ext_id=ext_id,
            title=j.get("title") or "",
            company=j.get("company_name") or "",
            location=j.get("location") or "Remote",
            url=url,
            description=strip_html(j.get("description") or "") + (f" {tags}" if tags else ""),
            posted=str(j.get("pub_date") or ""),
        ))
    return out


def _src_smartrecruiters(ats_boards: dict | None = None, queries: list[str] | None = None, known_ext_ids: set[str] | None = None, **_):
    slugs = [str(s).strip() for s in ((ats_boards or {}).get("smartrecruiters") or ["BoschGroup", "ServiceNow"])[:10] if str(s).strip()]
    q_words = {w.lower() for q in (queries or []) for w in q.split() if len(w) > 2}
    known = known_ext_ids or set()

    def _fetch_board(clean: str):
        found = []
        try:
            data = http_json(f"https://api.smartrecruiters.com/v1/companies/{urllib.parse.quote(clean)}/postings?limit=50", timeout=9)
        except Exception:
            return found
        for item in data.get("content") or []:
            pid = item.get("id") or ""
            if f"{clean}-{pid}" in known:
                continue
            title = item.get("name") or ""
            if q_words and not any(w in title.lower() for w in q_words):
                continue
            found.append((clean, item))
        return found

    raw_candidates = []
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(slugs)))) as pool:
        for batch in pool.map(_fetch_board, slugs):
            raw_candidates.extend(batch)

    def _detail(pair):
        slug, item = pair
        pid = item.get("id") or ""
        loc_obj = item.get("location") or {}
        loc = loc_obj.get("fullLocation") or ", ".join(x for x in (loc_obj.get("city"), loc_obj.get("country")) if x) or "Global"
        if loc_obj.get("remote"):
            loc = f"Remote - {loc}"
        comp = (item.get("company") or {}).get("name") or slug
        url = f"https://jobs.smartrecruiters.com/{slug}/{pid}"
        desc = ""
        raw_parts_html = ""
        try:
            det = http_json(f"https://api.smartrecruiters.com/v1/companies/{urllib.parse.quote(slug)}/postings/{pid}", timeout=8)
            url = det.get("applyUrl") or det.get("postingUrl") or url
            secs = (det.get("jobAd") or {}).get("sections") or {}
            raw_parts = [(secs.get(k) or {}).get("text") or "" for k in ("jobDescription", "qualifications", "additionalInformation")]
            raw_parts_html = " ".join(raw_parts)
            desc = " ".join(strip_html(p) for p in raw_parts if p)
        except Exception:
            pass
        return dict(
            source="smartrecruiters",
            ext_id=f"{slug}-{pid}",
            title=item.get("name") or "",
            company=comp,
            location=loc,
            url=url,
            description=desc or item.get("name") or "",
            email=find_email_in_text(raw_parts_html),
            posted=str(item.get("releasedDate") or ""),
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(_detail, raw_candidates[:20]))


def _parse_workday_base(board_url: str):
    raw = (board_url or "").strip().rstrip("/")
    if not raw.startswith("http"):
        return None
    p = urllib.parse.urlparse(raw)
    host = p.netloc
    tenant = host.split(".")[0]
    parts = [seg for seg in p.path.split("/") if seg]
    site = parts[-1] if parts else "External"
    origin = f"{p.scheme}://{host}"
    return origin, tenant, site


def _src_workday(ats_boards: dict | None = None, queries: list[str] | None = None, known_ext_ids: set[str] | None = None, **_):
    urls = (ats_boards or {}).get("workday") or [
        "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite",
        "https://adobe.wd5.myworkdayjobs.com/external_experienced",
        "https://salesforce.wd12.myworkdayjobs.com/External_Career_Site",
        "https://cisco.wd5.myworkdayjobs.com/Cisco_Careers",
        "https://intel.wd1.myworkdayjobs.com/External",
        "https://mastercard.wd1.myworkdayjobs.com/CorporateCareers",
    ]
    q_words = {w.lower() for q in (queries or []) for w in q.split() if len(w) > 2}
    first_q = next((q.strip() for q in (queries or []) if (q or "").strip()), "")
    search_term = first_q.split()[0] if first_q else ""
    known = known_ext_ids or set()

    def _fetch_site(u: str):
        parsed = _parse_workday_base(str(u))
        if not parsed:
            return []
        origin, tenant, site = parsed
        api_url = f"{origin}/wday/cxs/{tenant}/{site}/jobs"
        try:
            res = _http_post_json(api_url, {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": search_term}, timeout=9)
        except Exception:
            return []
        out_c = []
        for post in res.get("jobPostings") or []:
            title = post.get("title") or ""
            ext_path = post.get("externalPath") or ""
            req_id = (post.get("bulletFields") or [ext_path.split("/")[-1]])[0]
            if f"{tenant}-{req_id}" in known:
                continue
            if q_words and not any(w in title.lower() for w in q_words):
                continue
            out_c.append((origin, tenant, site, post))
        return out_c

    candidates = []
    site_list = [str(u) for u in urls[:10]]
    with ThreadPoolExecutor(max_workers=min(6, max(1, len(site_list)))) as pool:
        for batch in pool.map(_fetch_site, site_list):
            candidates.extend(batch)

    def _detail(item):
        origin, tenant, site, post = item
        ext_path = post.get("externalPath") or ""
        job_url = f"{origin}/{site}{ext_path}"
        desc = ""
        raw_desc_html = ""
        try:
            det = http_json(f"{origin}/wday/cxs/{tenant}/{site}{ext_path}", timeout=8)
            info = det.get("jobPostingInfo") or {}
            raw_desc_html = info.get("jobDescription") or ""
            desc = strip_html(raw_desc_html)
            job_url = info.get("externalUrl") or job_url
        except Exception:
            pass
        req_id = (post.get("bulletFields") or [ext_path.split("/")[-1]])[0]
        return dict(
            source="workday",
            ext_id=f"{tenant}-{req_id}",
            title=post.get("title") or "",
            company=tenant.capitalize(),
            location=post.get("locationsText") or "Global",
            url=job_url,
            description=desc or post.get("title") or "",
            email=find_email_in_text(raw_desc_html),
            posted=str(post.get("postedOn") or ""),
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(_detail, candidates[:20]))


def _src_jsearch(queries: list[str], secrets_dict: dict | None = None, locations: list[str] | None = None, **_):
    api_key = (secrets_dict or {}).get("jsearch_api_key", "")
    if not api_key:
        return []
    loc_hint = f" {locations[0]}" if locations else ""
    seen = {}
    for q in (queries or ["software developer"])[:4]:
        url = f"https://jsearch.p.rapidapi.com/search?query={urllib.parse.quote(q + loc_hint)}&page=1&num_pages=1"
        try:
            data = http_json(url, headers={
                "X-RapidAPI-Key": api_key,
                "X-RapidAPI-Host": "jsearch.p.rapidapi.com",
            }, timeout=20)
        except Exception:
            continue
        for j in data.get("data") or []:
            jid = str(j.get("job_id") or "")
            if not jid:
                continue
            loc = ", ".join(x for x in (j.get("job_city"), j.get("job_state"), j.get("job_country")) if x) or ("Remote" if j.get("job_is_remote") else "Global")
            seen[jid] = dict(
                source="jsearch",
                ext_id=jid,
                title=j.get("job_title") or "",
                company=j.get("employer_name") or "",
                location=("Remote - " + loc if j.get("job_is_remote") and "remote" not in loc.lower() else loc),
                url=j.get("job_apply_link") or j.get("job_google_link") or "",
                description=strip_html(j.get("job_description") or ""),
                posted=str(j.get("job_posted_at_datetime_utc") or ""),
            )
    return list(seen.values())


def _src_jooble(queries: list[str], secrets_dict: dict | None = None, locations: list[str] | None = None, **_):
    api_key = (secrets_dict or {}).get("jooble_api_key", "")
    if not api_key:
        return []
    loc = locations[0] if locations else ""
    seen = {}
    for q in (queries or ["software developer"])[:4]:
        try:
            data = _http_post_json(f"https://jooble.org/api/{urllib.parse.quote(api_key)}", {"keywords": q, "location": loc})
        except Exception:
            continue
        for j in data.get("jobs") or []:
            jid = str(j.get("id") or j.get("link") or "")
            if not jid:
                continue
            seen[jid] = dict(
                source="jooble",
                ext_id=jid,
                title=j.get("title") or "",
                company=j.get("company") or "",
                location=j.get("location") or "Global",
                url=j.get("link") or "",
                description=strip_html(j.get("snippet") or ""),
                posted=str(j.get("updated") or ""),
            )
    return list(seen.values())


def _src_demo(**_):
    demo_path = ROOT_DIR / "demo_jobs.json"
    if not demo_path.exists():
        return []
    return json.loads(demo_path.read_text(encoding="utf-8"))


def _src_linkedin(queries=None, locations=None, known_ext_ids: set[str] | None = None, **_):
    """Fetch public LinkedIn Easy Apply (f_AL=true) job listings & job descriptions concurrently."""
    q_list = list(queries or ["software engineer"])[:2]
    loc_list = list(locations or ["Remote"])[:2]
    pairs = [(q, loc) for q in q_list for loc in loc_list]
    known = known_ext_ids or set()

    def _fetch_pair(pair):
        q, loc = pair
        try:
            url = (
                "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
                f"?keywords={urllib.parse.quote_plus(str(q))}"
                f"&location={urllib.parse.quote_plus(str(loc))}"
                "&f_TPR=r604800&f_AL=true"
            )
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/125.0 Safari/537.36",
                    "Accept-Language": "en-US,en;q=0.9",
                },
            )
            with urllib.request.urlopen(req, timeout=8) as r:
                return q, loc, r.read().decode("utf-8", "replace")
        except Exception:
            return q, loc, ""

    cards = []
    seen = set()
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(pairs)))) as pool:
        for q, loc, html_txt in pool.map(_fetch_pair, pairs):
            if not html_txt:
                continue
            for card in html_txt.split("<li>"):
                m_id = re.search(r"urn:li:jobPosting:(\d+)", card)
                m_title = re.search(r'class="base-search-card__title[^"]*"[^>]*>(.*?)</h3>', card, re.S)
                m_comp = re.search(r'class="base-search-card__subtitle[^"]*"[^>]*>(.*?)</h4>', card, re.S)
                m_loc = re.search(r'class="job-search-card__location[^"]*"[^>]*>(.*?)</span>', card, re.S)
                m_link = re.search(r'class="base-card__full-link[^"]*"[^>]*href="([^"]+)"', card, re.S)
                m_date = re.search(r'datetime="([^"]+)"', card)
                if not m_id or not m_title:
                    continue
                jid = m_id.group(1)
                if jid in seen or f"li-{jid}" in known:
                    continue
                seen.add(jid)
                title = strip_html(m_title.group(1)).strip()
                company = strip_html(m_comp.group(1)).strip() if m_comp else "Company"
                jloc = strip_html(m_loc.group(1)).strip() if m_loc else str(loc)
                jurl = (m_link.group(1).split("?")[0] if m_link else f"https://www.linkedin.com/jobs/view/{jid}")
                posted = m_date.group(1) if m_date else ""
                cards.append((jid, q, title, company, jloc, jurl, posted))
                if len(cards) >= 25:
                    break
            if len(cards) >= 25:
                break

    def _enrich_linkedin(entry):
        jid, q, title, company, jloc, jurl, posted = entry
        desc = f"LinkedIn Easy Apply: {title} at {company} ({jloc}). Query: {q}."
        email_addr = ""
        try:
            det_html = _http_get_text(
                f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{jid}",
                headers={"Accept-Language": "en-US,en;q=0.9"},
                timeout=7,
            )
            email_addr = find_email_in_text(det_html)
            m_desc = re.search(r'class="[^"]*description__text[^"]*"[^>]*>(.*?)</div>', det_html, re.S | re.I)
            body_txt = strip_html(m_desc.group(1) if m_desc else det_html)
            if len(body_txt) > 80:
                desc = body_txt
        except Exception:
            pass
        return {
            "source": "linkedin",
            "ext_id": f"li-{jid}",
            "title": title,
            "company": company,
            "location": jloc,
            "url": jurl,
            "description": desc,
            "posted": posted,
            "email": email_addr,
        }

    with ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(_enrich_linkedin, cards))


SOURCES = {
    "infopark": _src_infopark,
    "technopark": _src_technopark,
    "cyberpark": _src_cyberpark,
    "remotive": _src_remotive,
    "remoteok": _src_remoteok,
    "arbeitnow": _src_arbeitnow,
    "jobicy": _src_jobicy,
    "weworkremotely": _src_weworkremotely,
    "himalayas": _src_himalayas,
    "workingnomads": _src_workingnomads,
    "hn_hiring": _src_hn_hiring,
    "greenhouse": _src_greenhouse,
    "lever": _src_lever,
    "ashby": _src_ashby,
    "smartrecruiters": _src_smartrecruiters,
    "workday": _src_workday,
    "adzuna": _src_adzuna,
    "jsearch": _src_jsearch,
    "jooble": _src_jooble,
    "linkedin": _src_linkedin,
    "company_careers": None,
    "demo": _src_demo,
}


def _clean_str(val, max_len: int | None = None) -> str:
    s = str(val or "").replace("\x00", "").strip()
    return s[:max_len] if max_len is not None else s


def _upsert_listings_batch(
    db: Session,
    items: list[dict],
    default_source: str,
    seen_keys: set[tuple[str, str]],
    owner_user_id: int | None = None,
) -> list[JobListing]:
    """Batch upsert scraped listings using a single IN query instead of N+1 SELECT+flush loops."""
    prepared: list[tuple[str, str, int | None, dict]] = []
    by_bucket: dict[tuple[str, int | None], list[str]] = {}
    for item in items:
        raw_src = _clean_str(item.get("source") or default_source or "unknown", 50)
        raw_ext = _clean_str(item.get("ext_id"), 255)
        row_owner = owner_user_id if raw_src == "company_careers" else None
        if not raw_ext or (raw_src, raw_ext) in seen_keys:
            continue
        seen_keys.add((raw_src, raw_ext))
        prepared.append((raw_src, raw_ext, row_owner, item))
        by_bucket.setdefault((raw_src, row_owner), []).append(raw_ext)

    if not prepared:
        return []

    existing_map: dict[tuple[str, str, int | None], JobListing] = {}
    for (src, row_owner), ext_ids in by_bucket.items():
        # Chunk to stay well within SQLite variable limits
        for i in range(0, len(ext_ids), 400):
            chunk = ext_ids[i : i + 400]
            q = db.query(JobListing).filter(JobListing.source == src, JobListing.ext_id.in_(chunk))
            if row_owner is None:
                q = q.filter(JobListing.owner_user_id.is_(None))
            else:
                q = q.filter(JobListing.owner_user_id == row_owner)
            for row in q.all():
                existing_map[(row.source, row.ext_id, row.owner_user_id)] = row

    now = utcnow()
    out: list[JobListing] = []
    new_objs: list[JobListing] = []
    for raw_src, raw_ext, row_owner, item in prepared:
        raw_desc_full = str(item.get("description") or "")
        desc_clean = _clean_str(raw_desc_full, 3000)
        raw_email = _clean_str(item.get("email") or find_email_in_text(raw_desc_full), 255)
        title_val = _clean_str(item.get("title"), 300)
        company_val = _clean_str(item.get("company"), 200)
        loc_val = _clean_str(item.get("location"), 250)
        url_val = _clean_str(item.get("url"))
        apply_url_val = _clean_str(item.get("apply_url"))
        posted_val = _clean_str(item.get("posted"), 100)

        existing = existing_map.get((raw_src, raw_ext, row_owner))
        if existing:
            if title_val:
                existing.title = title_val
            if company_val:
                existing.company = company_val
            if loc_val:
                existing.location = loc_val
            if url_val:
                existing.url = url_val
            if apply_url_val and not existing.apply_url:
                existing.apply_url = apply_url_val
            if desc_clean:
                existing.description = desc_clean
            if raw_email and not existing.email:
                existing.email = raw_email
            if posted_val and not existing.posted:
                existing.posted = posted_val
            existing.fetched_at = now
            out.append(existing)
        else:
            listing = JobListing(
                owner_user_id=row_owner,
                source=raw_src,
                ext_id=raw_ext,
                title=title_val,
                company=company_val,
                location=loc_val,
                url=url_val,
                apply_url=apply_url_val,
                description=desc_clean,
                posted=posted_val,
                email=raw_email,
            )
            new_objs.append(listing)
            out.append(listing)

    if new_objs:
        db.add_all(new_objs)
    return out


def _upsert_listing(db: Session, item: dict, owner_user_id: int | None = None) -> JobListing:
    src = _clean_str(item.get("source") or "unknown", 50)
    ext_id = _clean_str(item.get("ext_id"), 255)
    row_owner = owner_user_id if src == "company_careers" else None
    q = db.query(JobListing).filter(JobListing.source == src, JobListing.ext_id == ext_id)
    q = q.filter(JobListing.owner_user_id.is_(None) if row_owner is None else JobListing.owner_user_id == row_owner)
    existing = q.first()
    desc_clean = _clean_str(item.get("description"), 3000)
    raw_email = _clean_str(item.get("email") or find_email_in_text(desc_clean), 255)
    title_val = _clean_str(item.get("title"), 300)
    company_val = _clean_str(item.get("company"), 200)
    loc_val = _clean_str(item.get("location"), 250)
    url_val = _clean_str(item.get("url"))
    apply_url_val = _clean_str(item.get("apply_url"))
    posted_val = _clean_str(item.get("posted"), 100)
    if existing:
        if title_val:
            existing.title = title_val
        if company_val:
            existing.company = company_val
        if loc_val:
            existing.location = loc_val
        if url_val:
            existing.url = url_val
        if apply_url_val and not existing.apply_url:
            existing.apply_url = apply_url_val
        if desc_clean:
            existing.description = desc_clean
        if raw_email and not existing.email:
            existing.email = raw_email
        if posted_val and not existing.posted:
            existing.posted = posted_val
        existing.fetched_at = utcnow()
        return existing
    listing = JobListing(
        owner_user_id=row_owner,
        source=src,
        ext_id=ext_id,
        title=title_val,
        company=company_val,
        location=loc_val,
        url=url_val,
        apply_url=apply_url_val,
        description=desc_clean,
        posted=posted_val,
        email=raw_email,
    )
    db.add(listing)
    db.flush()
    return listing


def _loads_list(raw: str) -> list:
    try:
        v = json.loads(raw or "[]")
        return v if isinstance(v, list) else []
    except Exception:
        return []


def _loads_dict(raw: str) -> dict:
    try:
        v = json.loads(raw or "{}")
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}


def _effective_min_score(listing: JobListing, uj_email_override: str, base_min_score: int, max_exp: int) -> float:
    from backend.services.outreach import is_non_hr_email

    em = (uj_email_override or listing.email or "").strip()
    if em and not is_non_hr_email(em):
        exp_yrs, _ = extract_experience({"title": listing.title, "description": listing.description})
        if exp_yrs <= max_exp:
            return float(min(base_min_score, 25))
    return float(base_min_score)


def fetch_and_score_for_user(
    db: Session,
    user_id: int,
    profile: UserProfile,
    secrets_dict: dict,
    regions: list[str] | None = None,
    role: str = "",
    use_cache_only: bool = False,
    demo: bool = False,
    allow_premium_sources: bool = True,
) -> dict:
    skills = get_profile_skills(profile)
    if not skills:
        raise RuntimeError("No skills detected yet. Upload your resume or add custom skills in your Profile first.")

    titles = _loads_list(profile.search_titles_json)
    exclude = _loads_list(profile.search_exclude_json)
    locations = _loads_list(profile.search_locations_json)
    configured_enabled = _loads_list(profile.enabled_sources_json) or list(DEFAULT_ENABLED_SOURCES)

    clean_role = (role or "").strip()
    if clean_role:
        queries = ROLE_PRESETS.get(clean_role.lower(), [clean_role])
        score_titles = list(dict.fromkeys(list(queries) + list(titles)))
    else:
        queries = titles
        score_titles = titles

    sel_regions = [r for r in (regions or []) if r in REGION_DEFS]
    if demo:
        enabled = ["demo"]
        region_locs = locations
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
        region_locs = locations

    if not demo and not allow_premium_sources:
        enabled = [s for s in enabled if s not in PREMIUM_SOURCES]

    source_stats = {}
    catalog_listings: list[JobListing] = []
    gh = _loads_dict(profile.github_cache_json)
    min_score = profile.min_score or 20
    max_exp = profile.max_experience_years or 3
    adzuna_country = (profile.adzuna_country or "").strip().lower()
    adzuna_where = profile.adzuna_where or ""
    ats_boards = _loads_dict(getattr(profile, "ats_boards_json", "{}") or "{}")
    # Close any open read transaction before network scraping so SQLite never holds a shared lock
    db.commit()

    if not use_cache_only:
        adzuna_cfg = {
            "app_id": secrets_dict.get("adzuna_app_id", ""),
            "app_key": secrets_dict.get("adzuna_app_key", ""),
            "country": adzuna_country or "us",
            "where": adzuna_where,
        }
        if sel_regions:
            city = next((REGION_DEFS[r].get("adzuna_where") for r in sel_regions if REGION_DEFS[r].get("adzuna_where")), "")
            if city:
                adzuna_cfg["where"] = city

        valid_sources = [n for n in enabled if n in SOURCES]

        # Pre-load known ext_ids for detail-heavy scrapers so they skip already-indexed job detail pages
        known_by_source: dict[str, set[str]] = {}
        detail_sources = [s for s in valid_sources if s in ("infopark", "technopark", "cyberpark", "company_careers", "workday", "smartrecruiters", "linkedin")]
        if detail_sources:
            public_detail = [s for s in detail_sources if s != "company_careers"]
            if public_detail:
                for src_val, ext_val in (
                    db.query(JobListing.source, JobListing.ext_id)
                    .filter(JobListing.source.in_(public_detail), JobListing.owner_user_id.is_(None))
                    .all()
                ):
                    known_by_source.setdefault(src_val, set()).add(ext_val)
            if "company_careers" in detail_sources:
                for src_val, ext_val in (
                    db.query(JobListing.source, JobListing.ext_id)
                    .filter(JobListing.source == "company_careers", JobListing.owner_user_id == user_id)
                    .all()
                ):
                    known_by_source.setdefault(src_val, set()).add(ext_val)

        # Close read txn before network scraping
        db.commit()

        q_key = tuple(queries[:3])
        loc_key = tuple(region_locs[:2])

        def _cache_key(name: str):
            if name in ("remotive", "adzuna", "jsearch", "jooble", "linkedin", "workday", "smartrecruiters"):
                return (name, q_key, loc_key)
            if name == "company_careers":
                c_urls = tuple(
                    sorted(
                        (s.strip() if isinstance(s, str) else str(s.get("url") or "").strip())
                        for s in (ats_boards.get("career_sites") or [])
                        if isinstance(s, (str, dict))
                    )
                )
                return (name, user_id, c_urls)
            return (name,)

        def _fetch_one(name):
            ck = _cache_key(name)
            if name != "demo":
                now_ts = time.monotonic()
                with _SOURCE_CACHE_LOCK:
                    cached = _SOURCE_CACHE.get(ck)
                if cached and (now_ts - cached[0]) < _SOURCE_CACHE_TTL:
                    return name, cached[1], None, True
            try:
                items = SOURCES[name](
                    queries=queries,
                    exclude=exclude,
                    adzuna_cfg=adzuna_cfg,
                    ats_boards=ats_boards,
                    secrets_dict=secrets_dict,
                    locations=region_locs,
                    known_ext_ids=known_by_source.get(name),
                    owner_user_id=user_id,
                )
                if name != "demo":
                    with _SOURCE_CACHE_LOCK:
                        _SOURCE_CACHE[ck] = (time.monotonic(), items)
                return name, items, None, False
            except Exception as exc:
                return name, [], str(exc), False

        fetched_seen_keys = set()
        pool = ThreadPoolExecutor(max_workers=min(12, max(1, len(valid_sources))))
        fut_map = {pool.submit(_fetch_one, name): name for name in valid_sources}
        try:
            for fut in as_completed(fut_map, timeout=25):
                name, raw_items, err, was_cached = fut.result()
                if err:
                    source_stats[name] = f"error: {err}"
                    continue
                with db_write_lock:
                    try:
                        upserted = _upsert_listings_batch(
                            db,
                            raw_items,
                            name,
                            fetched_seen_keys,
                            owner_user_id=(user_id if name == "company_careers" else None),
                        )
                        safe_commit(db)
                        catalog_listings.extend(upserted)
                        source_stats[name] = f"{len(upserted)} (cached)" if was_cached else len(upserted)
                    except Exception as db_exc:
                        db.rollback()
                        source_stats[name] = f"db_error: {db_exc}"
        except FuturesTimeoutError:
            for fut, name in fut_map.items():
                if not fut.done():
                    source_stats[name] = "timed_out"
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    # Include shared public catalog items plus only this user's own company_careers listings
    target_sources = enabled if not demo else ["demo"]
    public_sources = [s for s in target_sources if s != "company_careers"]
    ownership_filters = []
    if public_sources:
        ownership_filters.append(
            and_(JobListing.source.in_(public_sources), JobListing.owner_user_id.is_(None))
        )
    if not demo and "company_careers" in target_sources:
        ownership_filters.append(
            and_(JobListing.source == "company_careers", JobListing.owner_user_id == user_id)
        )
    all_listings = (
        db.query(JobListing)
        .filter(or_(*ownership_filters))
        .order_by(JobListing.id.desc())
        .limit(5000)
        .all()
    ) if ownership_filters else []
    by_id = {l.id: l for l in catalog_listings}
    for l in all_listings:
        by_id.setdefault(l.id, l)

    from backend.services.outreach import (
        _build_eval_ctx,
        compute_profile_match_sig,
        evaluate_job_applyability,
        record_dismissed_job,
    )

    existing_job_ids = {
        r[0] for r in db.query(UserJob.job_id).filter(UserJob.user_id == user_id).all()
    }
    dismissed_map = {
        d.job_id: d for d in db.query(UserDismissedJob).filter(UserDismissedJob.user_id == user_id).all()
    }
    sent_hashes = {r[0] for r in db.query(SentHash.hash_val).filter(SentHash.user_id == user_id).all()}
    cur_sig = compute_profile_match_sig(profile, sel_regions)
    eval_ctx = _build_eval_ctx(db, user_id, profile, regions=sel_regions) if dismissed_map else None

    added = 0
    skipped_location = 0
    skipped_score = 0
    skipped_dismissed = 0
    rechecked_returned = 0
    rechecked_discarded = 0
    new_user_jobs: list[tuple[UserJob, JobListing, list[str]]] = []
    loc_check = region_locs
    with db_write_lock:
        for listing in by_id.values():
            if listing.id in existing_job_ids:
                continue
            d_row = dismissed_map.get(listing.id)
            if d_row is not None and eval_ctx is not None:
                em_now = (listing.email or "").strip()
                aurl_now = (getattr(listing, "apply_url", "") or "").strip()
                changed_to_check = (
                    (em_now and em_now != d_row.email_snap and em_now.lower() not in eval_ctx["bounced_set"])
                    or (aurl_now and aurl_now != d_row.apply_url_snap)
                    or (cur_sig and cur_sig != d_row.profile_sig)
                )
                if not changed_to_check:
                    skipped_dismissed += 1
                    continue
                ev = evaluate_job_applyability(
                    db,
                    user_id,
                    profile,
                    listing,
                    regions=sel_regions,
                    check_mx=bool(profile.verify_mx),
                    ctx=eval_ctx,
                )
                if not ev["applyable"]:
                    record_dismissed_job(db, user_id, listing, ev["reason"], cur_sig)
                    rechecked_discarded += 1
                    continue
                db.delete(d_row)
                dismissed_map.pop(listing.id, None)
                rechecked_returned += 1
            if sel_regions and not matches_target_regions(
                listing.location,
                description=listing.description,
                title=listing.title,
                regions=sel_regions,
                source=listing.source,
            ):
                skipped_location += 1
                continue
            j_dict = {
                "source": listing.source,
                "title": listing.title,
                "company": listing.company,
                "location": listing.location,
                "description": listing.description,
                "email": listing.email,
            }
            sc, matched, exp_label = score_job(j_dict, skills, score_titles, exclude, [] if sel_regions else loc_check, max_exp=max_exp)
            if sc is None:
                skipped_location += 1
                continue
            eff_min = _effective_min_score(listing, "", min_score, max_exp)
            if sc < eff_min:
                skipped_score += 1
                continue
            uj = UserJob(
                user_id=user_id,
                job_id=listing.id,
                score=sc,
                matched_skills_json=json.dumps(matched),
                exp_label=exp_label,
                status="new",
            )
            db.add(uj)
            new_user_jobs.append((uj, listing, matched))
            added += 1
        safe_commit(db)

        # Store lightweight fit_reason only; cover letters draft lazily on view/send to save DB storage
        for uj, listing, matched in new_user_jobs:
            top_sk = ", ".join(matched[:5]) or "general fit"
            uj.fit_reason = f"Skills: {top_sk} | Level: {uj.exp_label or 'Any'}"[:240]
        safe_commit(db)
        try:
            from backend.services.outreach import maybe_sync_user_sent_mail, reconcile_queue_with_sent_history
            sm = maybe_sync_user_sent_mail(db, user_id, profile, secrets_dict, min_interval_sec=45, time_budget_sec=5.0) if not use_cache_only else None
            if sm is None:
                reconcile_queue_with_sent_history(db, user_id)
        except Exception:
            pass
        try:
            from backend.services.storage import prune_compact_storage
            prune_compact_storage(db, user_id=user_id, force=False)
        except Exception:
            pass

    return {
        "added": added,
        "skills": skills,
        "sources": source_stats,
        "regions": sel_regions,
        "role": clean_role,
        "diagnostics": {
            "catalog_checked": len(by_id),
            "fetched_fresh": len(catalog_listings),
            "skipped_location_or_exclude": skipped_location,
            "skipped_min_score": skipped_score,
            "dismissed_unchanged": skipped_dismissed,
            "rechecked_returned": rechecked_returned,
            "rechecked_discarded": rechecked_discarded,
            "active_location_filter": loc_check if 'loc_check' in locals() else region_locs,
            "min_score": min_score,
        },
    }


def rescore_user_jobs(db: Session, user_id: int, profile: UserProfile) -> dict:
    skills = get_profile_skills(profile)
    titles = _loads_list(profile.search_titles_json)
    exclude = _loads_list(profile.search_exclude_json)
    locations = _loads_list(profile.search_locations_json)
    min_score = profile.min_score or 20
    max_exp = profile.max_experience_years or 3

    rows = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == user_id, UserJob.status.in_(["new", "skip"]))
        .all()
    )
    updated, skipped = 0, 0
    with db_write_lock:
        for uj, listing in rows:
            notes_str = uj.notes or ""
            if uj.status == "skip" and any(tag in notes_str for tag in ("[Auto-Skipped:", "[Auto-Archived:")):
                skipped += 1
                continue
            j_dict = {
                "title": listing.title,
                "description": listing.description,
                "location": listing.location,
            }
            sc, matched, exp_label = score_job(j_dict, skills, titles, exclude, locations, max_exp=max_exp)
            eff_min = _effective_min_score(listing, uj.email_override or "", min_score, max_exp)
            if sc is None or sc < eff_min:
                uj.status = "skip"
                uj.exp_label = exp_label or "Filtered"
                skipped += 1
            else:
                uj.status = "new"
                uj.score = sc
                uj.matched_skills_json = json.dumps(matched)
                uj.exp_label = exp_label
                updated += 1
        safe_commit(db)
    return {"updated": updated, "skipped": skipped, "skills": skills}


def seed_partners_for_user(db: Session, user_id: int, profile: UserProfile, secrets_dict: dict, regions: list[str] | None = None) -> dict:
    from backend.services.outreach import verify_email_deliverability

    skills = get_profile_skills(profile)
    titles = _loads_list(profile.search_titles_json)
    excluded_domains = _loads_list(profile.excluded_domains_json)
    gh = _loads_dict(profile.github_cache_json)
    sel_regs = [r for r in (regions or []) if r in REGION_DEFS]
    reg_kws = [kw for r in sel_regs for kw in REGION_DEFS[r]["keywords"]]

    added, skipped = 0, 0
    for p in VERIFIED_PARTNER_DIRECTORY:
        if reg_kws and not any(kw in p["location"].lower() for kw in reg_kws):
            continue
        p_email = (p.get("email") or "").strip()
        if p_email:
            ok, _ = verify_email_deliverability(db, user_id, p_email, excluded_domains=excluded_domains, check_mx=bool(profile.verify_mx))
            if not ok:
                skipped += 1
                continue
        ext_id = f"partner-{re.sub(r'[^a-z0-9]+', '-', p['company'].lower()).strip('-')}"
        listing = _upsert_listing(db, {
            "source": "partners",
            "ext_id": ext_id,
            "title": p["title"],
            "company": p["company"],
            "location": p["location"],
            "url": p["url"],
            "apply_url": p.get("apply_url") or p["url"],
            "description": p["desc"],
            "posted": date.today().isoformat(),
            "email": p_email,
        })
        existing_uj = db.query(UserJob).filter(UserJob.user_id == user_id, UserJob.job_id == listing.id).first()
        if existing_uj:
            continue
        sc, matched, exp_lbl = score_job(
            {"title": p["title"], "description": p["desc"], "location": p["location"]},
            skills, titles, [], [], max_exp=profile.max_experience_years or 3,
        )
        uj = UserJob(
            user_id=user_id,
            job_id=listing.id,
            score=round(float(sc or 0.0), 1),
            matched_skills_json=json.dumps(matched),
            exp_label=exp_lbl or "All Levels",
            status="new",
        )
        letter, subject, fit_reason = generate_cover_letter(
            profile, secrets_dict,
            {"title": p["title"], "company": p["company"], "location": p["location"], "description": p["desc"], "exp_label": uj.exp_label},
            matched, gh,
        )
        uj.cover_letter = letter
        uj.email_subject = subject
        uj.fit_reason = fit_reason
        db.add(uj)
        added += 1
    db.commit()
    return {"added": added, "skipped": skipped}


_HTML_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr",
})


class _CareerHTMLParser(HTMLParser):
    """Extract clean job body text, headings, meta tags, JSON-LD blocks, and links without sidebar/nav noise."""

    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.meta: dict[str, str] = {}
        self.jsonld: list[str] = []
        self.h1s: list[str] = []
        self.h2s: list[str] = []
        self.page_title = ""
        self.links: list[tuple[str, str]] = []
        self.body_chunks: list[str] = []
        self.main_chunks: list[str] = []
        self._skip_stack: list[str] = []
        self._aside_stack: list[str] = []
        self._main_stack: list[str] = []
        self._capture_tag: str | None = None
        self._capture_buf: list[str] = []
        self._link_href: str | None = None
        self._link_buf: list[str] = []
        self._jsonld_buf: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        cls = attr_map.get("class", "").lower()
        el_id = attr_map.get("id", "").lower()

        if t == "meta":
            key = (attr_map.get("property") or attr_map.get("name") or "").lower()
            content = attr_map.get("content", "").strip()
            if key and content and key not in self.meta:
                self.meta[key] = content
        elif t == "script":
            if "ld+json" in attr_map.get("type", "").lower():
                self._jsonld_buf = []
            else:
                self._skip_stack.append(t)
        elif t in ("style", "noscript", "svg"):
            self._skip_stack.append(t)
        elif t not in _HTML_VOID_TAGS:
            tokens = f"{cls} {el_id}".split()
            in_aside = t in ("nav", "footer", "aside") or any(
                "elementor" not in tok
                and (
                    tok in ("footer", "nav", "aside", "sidebar", "navbar", "cookie", "cookies")
                    or any(k in tok for k in ("sidebar", "current-jobs", "related-jobs", "widget-area", "wp-widget", "site-footer", "page-footer", "cookie-banner", "cookie-notice"))
                )
                for tok in tokens
            )
            if self._aside_stack or in_aside:
                self._aside_stack.append(t)
            if self._main_stack or t in ("main", "article") or any(
                k in cls for k in ("entry-content", "job-detail", "job-description")
            ):
                if not self._aside_stack:
                    self._main_stack.append(t)

        if t == "title" and not self.page_title:
            self._capture_tag = "title"
            self._capture_buf = []
        elif t in ("h1", "h2") and not self._skip_stack and not self._aside_stack:
            self._capture_tag = t
            self._capture_buf = []

        if t == "a" and not self._skip_stack:
            href = attr_map.get("href", "").strip()
            if href:
                self._link_href = urllib.parse.urljoin(self.base_url, href)
                self._link_buf = []

    def handle_endtag(self, tag: str):
        t = tag.lower()
        if t == "script" and self._jsonld_buf is not None:
            raw = "".join(self._jsonld_buf).strip()
            if raw:
                self.jsonld.append(raw)
            self._jsonld_buf = None
            return
        if self._skip_stack and self._skip_stack[-1] == t:
            self._skip_stack.pop()
        if t not in _HTML_VOID_TAGS:
            aside_active = bool(self._aside_stack)
            if aside_active and t in self._aside_stack:
                idx = len(self._aside_stack) - 1 - self._aside_stack[::-1].index(t)
                del self._aside_stack[idx:]
            if t in self._main_stack and (not aside_active or t in ("main", "article")):
                idx = len(self._main_stack) - 1 - self._main_stack[::-1].index(t)
                del self._main_stack[idx:]

        if self._capture_tag == t:
            txt = re.sub(r"\s+", " ", "".join(self._capture_buf)).strip()
            if txt:
                if t == "title" and not self.page_title:
                    self.page_title = txt
                elif t == "h1":
                    self.h1s.append(txt)
                elif t == "h2":
                    self.h2s.append(txt)
            self._capture_tag = None
            self._capture_buf = []

        if t == "a" and self._link_href is not None:
            txt = re.sub(r"\s+", " ", "".join(self._link_buf)).strip()
            self.links.append((self._link_href, txt))
            self._link_href = None
            self._link_buf = []

        if t in ("p", "li", "br", "tr", "div", "h1", "h2", "h3", "h4") and not self._skip_stack:
            if not self._aside_stack:
                self.body_chunks.append("\n")
                if self._main_stack:
                    self.main_chunks.append("\n")

    def handle_data(self, data: str):
        if self._jsonld_buf is not None:
            self._jsonld_buf.append(data)
            return
        if self._skip_stack:
            return
        if self._capture_tag:
            self._capture_buf.append(data)
        if self._link_href is not None:
            self._link_buf.append(data)
        if not self._aside_stack:
            self.body_chunks.append(data)
            if self._main_stack:
                self.main_chunks.append(data)


def _norm_host(host: str) -> str:
    return re.sub(r"^www\.", "", (host or "").lower().strip())


def _company_from_host(url: str) -> str:
    host = _norm_host(urllib.parse.urlparse(url).netloc)
    root = host.split(".")[0] if host else "Company"
    # Humanize slug/camel domains like citrusinformatics -> Citrusinformatics / citrus-tech -> Citrus Tech
    words = re.sub(r"([a-z])([A-Z])", r"\1 \2", root.replace("-", " ").replace("_", " "))
    return " ".join(w.capitalize() for w in words.split()) or "Company"


def _career_ext_id(url: str, owner_user_id: int | None = None) -> str:
    norm = url.split("#")[0].rstrip("/")
    digest = hashlib.sha1(norm.encode("utf-8", errors="ignore")).hexdigest()[:16]
    if owner_user_id is not None:
        return f"u{owner_user_id}-career-{digest}"
    return f"career-{digest}"


def _extract_jsonld_job(jsonld_blocks: list[str]) -> dict:
    def _walk(node):
        if isinstance(node, dict):
            t = node.get("@type")
            types = [t] if isinstance(t, str) else (t if isinstance(t, list) else [])
            if any(str(x).lower() == "jobposting" for x in types):
                return node
            for v in node.values():
                found = _walk(v)
                if found:
                    return found
        elif isinstance(node, list):
            for item in node:
                found = _walk(item)
                if found:
                    return found
        return None

    for raw in jsonld_blocks:
        try:
            data = json.loads(raw)
        except Exception:
            continue
        jp = _walk(data)
        if jp:
            return jp
    return {}


def _looks_like_job_link(href: str, link_text: str, base_url: str) -> bool:
    p_href = urllib.parse.urlparse(href)
    p_base = urllib.parse.urlparse(base_url)
    if p_href.scheme not in ("http", "https"):
        return False
    if _norm_host(p_href.netloc) != _norm_host(p_base.netloc):
        return False
    norm_href = f"{p_href.scheme}://{p_href.netloc}{p_href.path}".rstrip("/")
    norm_base = f"{p_base.scheme}://{p_base.netloc}{p_base.path}".rstrip("/")
    if norm_href == norm_base:
        return False
    low_path = p_href.path.lower().rstrip("/")
    if not low_path or any(low_path.endswith(ext) for ext in (".pdf", ".png", ".jpg", ".jpeg", ".svg", ".zip", ".doc", ".docx")):
        return False
    if low_path in ("/jobs", "/careers", "/career", "/contact", "/contact-us", "/about", "/about-us", "/news"):
        return False
    txt = (link_text or "").strip()
    if len(txt) < 4 or len(txt) > 160:
        return False
    in_job_path = bool(re.search(r"/(jobs|job|careers|career|openings|positions|vacancies)/.+", low_path))
    has_role_word = bool(re.search(
        r"\b(engineer|developer|programmer|analyst|architect|designer|tester|qa|devops|sre|intern|manager|lead|specialist|administrator|consultant|python|java|react|angular|node|php|sql|android|ios|rpa|\.net|full[\s-]*stack|backend|frontend)\b",
        txt,
        re.I,
    ))
    return in_job_path or has_role_word


def _parse_career_page_single(
    page_url: str,
    raw_html: str,
    title_hint: str = "",
    company_hint: str = "",
    location_hint: str = "",
    owner_user_id: int | None = None,
) -> tuple[dict | None, list[tuple[str, str]]]:
    parser = _CareerHTMLParser(page_url)
    try:
        parser.feed(raw_html or "")
        parser.close()
    except Exception:
        pass

    jp = _extract_jsonld_job(parser.jsonld)
    main_text = re.sub(r"[ \t\r\f\v]+", " ", "".join(parser.main_chunks)).strip()
    body_text = re.sub(r"[ \t\r\f\v]+", " ", "".join(parser.body_chunks)).strip()
    clean_text = main_text if len(main_text) >= 120 else (body_text if len(body_text) >= 100 else strip_html(raw_html))
    # Remove embedded "Current Jobs" sidebar tail if theme rendered it without aside tags
    clean_body = re.split(r"\n\s*Current Jobs\s*\n", clean_text, maxsplit=1, flags=re.I)[0].strip()
    if len(clean_body) >= 80:
        clean_text = clean_body

    # Extract email prioritizing main body over header/footer
    body_without_sidebar = re.sub(r"<aside\b[^>]*>.*?</aside>", " ", raw_html or "", flags=re.S | re.I)
    email = find_email_in_text(body_without_sidebar)
    if not email and isinstance(jp.get("email"), str):
        email = find_email_in_text(jp["email"])

    # Determine title cleanly
    raw_page_title = re.split(r"\s+[|\-\u2013\u2014]\s+", parser.page_title)[0].strip() if parser.page_title else ""
    og_title = re.split(r"\s+[|\-\u2013\u2014]\s+", parser.meta.get("og:title", ""))[0].strip()
    title = ""
    for cand in (jp.get("title") or "", title_hint, *(h for h in parser.h1s if len(h) > 4), raw_page_title, og_title, *(h for h in parser.h2s if len(h) > 4)):
        cand_clean = re.sub(r"\s+", " ", str(cand or "")).strip()
        if cand_clean and not re.fullmatch(r"(home|jobs|careers|current jobs|openings)", cand_clean, re.I):
            title = cand_clean
            break
    if not title:
        slug = urllib.parse.urlparse(page_url).path.rstrip("/").split("/")[-1]
        title = slug.replace("-", " ").strip().title() if slug else ""

    # Determine company
    company = (company_hint or "").strip()
    if not company:
        org = jp.get("hiringOrganization")
        if isinstance(org, dict):
            company = str(org.get("name") or "").strip()
    if not company:
        company = (parser.meta.get("og:site_name") or "").strip()
    if not company and parser.page_title:
        parts = re.split(r"\s+[|\-\u2013\u2014]\s+", parser.page_title)
        if len(parts) >= 2:
            company = parts[-1].strip()
    if not company:
        company = _company_from_host(page_url)

    # Determine location
    location = ""
    m_loc = re.search(
        r"(?:Job\s*Location|Work\s*Location|Location|Office)\s*[:\-]\s*([A-Za-z0-9 ,./()\-]{2,60}?)(?=\s*(?:\n|Job\s*Code|Job\s*Type|Experience|Education|Desired|Skills|$))",
        clean_text,
        re.I,
    )
    if m_loc:
        location = re.sub(r"\s+", " ", m_loc.group(1)).strip(" ,|-")
    if not location and isinstance(jp.get("jobLocation"), (dict, list)):
        jl = jp["jobLocation"][0] if isinstance(jp["jobLocation"], list) and jp["jobLocation"] else jp["jobLocation"]
        if isinstance(jl, dict):
            addr = jl.get("address") if isinstance(jl.get("address"), dict) else {}
            parts = [addr.get("addressLocality"), addr.get("addressRegion"), addr.get("addressCountry")]
            location = ", ".join(str(p).strip() for p in parts if p)
    if not location:
        location = (location_hint or "").strip()

    # Collect sibling job links from full page
    seen_links: set[str] = set()
    sibling_links: list[tuple[str, str]] = []
    for href, ltxt in parser.links:
        if _looks_like_job_link(href, ltxt, page_url):
            norm = href.split("#")[0]
            if norm not in seen_links:
                seen_links.add(norm)
                sibling_links.append((norm, ltxt))

    is_detail = bool(
        jp
        or email
        or re.search(r"\b(job\s*code|desired\s*skills|qualifications|responsibilities|experience\s*:|send\s+your\s+resume|apply\s+now)\b", clean_text, re.I)
    )
    generic_dir_url = bool(re.search(r"/(jobs|careers|career|openings)/?$", urllib.parse.urlparse(page_url).path, re.I))
    if not title or (generic_dir_url and not is_detail and sibling_links):
        return None, sibling_links

    desc = strip_html(jp["description"]) if isinstance(jp.get("description"), str) else clean_text
    if len(desc) < 40:
        desc = f"{title} at {company}. {clean_text}"

    posted = str(jp.get("datePosted") or "")[:32] or date.today().isoformat()
    item = {
        "source": "company_careers",
        "ext_id": _career_ext_id(page_url, owner_user_id=owner_user_id),
        "title": title[:250],
        "company": company[:200],
        "location": location[:180],
        "url": page_url.split("#")[0][:500],
        "description": desc[:8000],
        "posted": posted,
        "email": email[:200],
    }
    return item, sibling_links


def _validate_public_http_url(url: str, resolve_dns: bool = False) -> None:
    parsed = urllib.parse.urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Please enter a valid http:// or https:// URL.")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".home", ".arpa")):
        raise ValueError("Internal or private hostnames are not allowed.")

    def _check_ip(ip_str: str):
        ip_obj = ipaddress.ip_address(ip_str.split("%")[0])
        if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_reserved or ip_obj.is_unspecified:
            raise ValueError("Internal or private IP addresses are not allowed.")

    try:
        _check_ip(host)
        return
    except ValueError as ve:
        if "not allowed" in str(ve):
            raise

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, None)
            for info in infos:
                if info and info[4]:
                    _check_ip(info[4][0])
        except ValueError:
            raise
        except Exception:
            pass


def scrape_career_page_items(
    url: str,
    raw_html: str = "",
    title_hint: str = "",
    company_hint: str = "",
    location_hint: str = "",
    scan_directory: bool = True,
    exclude: list[str] | None = None,
    known_ext_ids: set[str] | None = None,
    max_siblings: int = 18,
    owner_user_id: int | None = None,
) -> list[dict]:
    """Scrape a direct company career/job URL and optionally crawl sibling job links on the same domain."""
    clean_url = (url or "").strip()
    _validate_public_http_url(clean_url, resolve_dns=not bool(raw_html))

    html_doc = raw_html
    if not html_doc:
        try:
            html_doc = _http_get_text(clean_url, timeout=10)
        except Exception:
            return []

    primary, sibling_links = _parse_career_page_single(
        clean_url,
        html_doc,
        title_hint=title_hint,
        company_hint=company_hint,
        location_hint=location_hint,
        owner_user_id=owner_user_id,
    )

    known = known_ext_ids or set()
    ex_low = [e.strip().lower() for e in (exclude or []) if e and e.strip()]
    results: list[dict] = []
    seen_ext: set[str] = set()

    if primary:
        seen_ext.add(primary["ext_id"])
        results.append(primary)

    if scan_directory and sibling_links:
        candidates = []
        for sub_url, sub_title in sibling_links:
            eid = _career_ext_id(sub_url, owner_user_id=owner_user_id)
            if eid in seen_ext or eid in known:
                continue
            if ex_low and any(ex in sub_title.lower() for ex in ex_low):
                continue
            candidates.append((sub_url, sub_title, eid))
            if len(candidates) >= max_siblings:
                break

        inferred_company = (primary or {}).get("company") or company_hint or _company_from_host(clean_url)
        inferred_loc = (primary or {}).get("location") or location_hint or ""
        if not inferred_loc and html_doc:
            m_dir_loc = re.search(
                r"(?:Job\s*Location|Work\s*Location|Location|Office)\s*[:\-]\s*([A-Za-z0-9 ,./()\-]{2,50})",
                strip_html(html_doc),
                re.I,
            )
            if m_dir_loc:
                inferred_loc = re.sub(r"\s+", " ", m_dir_loc.group(1)).strip(" ,|-")

        def _fetch_sub(entry):
            s_url, s_title, _ = entry
            try:
                _validate_public_http_url(s_url, resolve_dns=True)
                sub_html = _http_get_text(s_url, timeout=8)
                sub_item, _ = _parse_career_page_single(
                    s_url,
                    sub_html,
                    title_hint=s_title,
                    company_hint=inferred_company,
                    location_hint=inferred_loc,
                    owner_user_id=owner_user_id,
                )
                return sub_item
            except Exception:
                return None

        if candidates:
            with ThreadPoolExecutor(max_workers=min(5, len(candidates))) as pool:
                for sub_item in pool.map(_fetch_sub, candidates):
                    if sub_item and sub_item["ext_id"] not in seen_ext:
                        seen_ext.add(sub_item["ext_id"])
                        results.append(sub_item)

    return results


def _get_user_career_sites(profile: UserProfile | None) -> list[dict]:
    ats_cfg = _loads_dict(profile.ats_boards_json if profile else "")
    raw_sites = ats_cfg.get("career_sites") or []
    out: list[dict] = []
    seen_urls: set[str] = set()
    for entry in raw_sites:
        if isinstance(entry, str):
            u = entry.strip()
            meta = {"url": u, "company": _company_from_host(u), "location": ""}
        elif isinstance(entry, dict):
            u = str(entry.get("url") or "").strip()
            meta = {
                "url": u,
                "company": str(entry.get("company") or _company_from_host(u)).strip(),
                "location": str(entry.get("location") or "").strip(),
            }
        else:
            continue
        if not u.startswith(("http://", "https://")):
            continue
        norm = u.split("#")[0].rstrip("/")
        if norm in seen_urls:
            continue
        seen_urls.add(norm)
        out.append(meta)
    return out


def _save_user_career_site(db: Session, profile: UserProfile, url: str, company: str = "", location: str = "") -> bool:
    clean_url = (url or "").strip().split("#")[0]
    if not clean_url.startswith(("http://", "https://")):
        return False
    ats_cfg = _loads_dict(profile.ats_boards_json)
    sites = ats_cfg.get("career_sites")
    if not isinstance(sites, list):
        sites = []
    norm_new = clean_url.rstrip("/")
    if not any(
        (s.rstrip("/") if isinstance(s, str) else str(s.get("url") or "").rstrip("/")) == norm_new
        for s in sites
        if isinstance(s, (str, dict))
    ):
        sites.insert(0, {"url": clean_url, "company": company or _company_from_host(clean_url), "location": location or ""})
        ats_cfg["career_sites"] = sites[:25]
        profile.ats_boards_json = json.dumps(ats_cfg)
    enabled = _loads_list(profile.enabled_sources_json)
    if "company_careers" not in enabled:
        enabled.append("company_careers")
        profile.enabled_sources_json = json.dumps(enabled)
    return True


def _src_company_careers(
    ats_boards: dict | None = None,
    exclude: list[str] | None = None,
    known_ext_ids: set[str] | None = None,
    owner_user_id: int | None = None,
    **_,
):
    raw_sites = (ats_boards or {}).get("career_sites") or []
    merged: list[dict] = []
    seen_urls: set[str] = set()
    for entry in raw_sites:
        if isinstance(entry, str):
            u, comp, loc = entry.strip(), _company_from_host(entry), ""
        elif isinstance(entry, dict):
            u = str(entry.get("url") or "").strip()
            comp = str(entry.get("company") or _company_from_host(u)).strip()
            loc = str(entry.get("location") or "").strip()
        else:
            continue
        if not u.startswith(("http://", "https://")):
            continue
        norm = u.split("#")[0].rstrip("/")
        if norm not in seen_urls:
            seen_urls.add(norm)
            merged.append({"url": u, "company": comp, "location": loc})
        if len(merged) >= 15:
            break

    out: list[dict] = []
    seen_ext: set[str] = set()

    def _one(site: dict):
        try:
            return scrape_career_page_items(
                site["url"],
                company_hint=site["company"],
                location_hint=site["location"],
                scan_directory=True,
                exclude=exclude,
                known_ext_ids=known_ext_ids,
                max_siblings=12,
                owner_user_id=owner_user_id,
            )
        except Exception:
            return []

    if merged:
        with ThreadPoolExecutor(max_workers=min(4, len(merged))) as pool:
            for batch in pool.map(_one, merged):
                for item in batch:
                    if item["ext_id"] not in seen_ext:
                        seen_ext.add(item["ext_id"])
                        out.append(item)
    return out


SOURCES["company_careers"] = _src_company_careers


def import_and_match_job_url(
    db: Session,
    user_id: int,
    profile: UserProfile,
    secrets_dict: dict,
    url: str,
    raw_html: str = "",
    title_hint: str = "",
    scan_directory: bool = True,
    auto_apply_now: bool = True,
    save_career_site: bool = False,
    allow_ai: bool = False,
) -> dict:
    """Import a company career/job URL (and optional sibling postings), score, generate outreach, and optionally send immediately."""
    from backend.services.matcher import extract_experience
    from backend.services.outreach import apply_user_jobs_batch, refresh_job_next_step_notes

    clean_url = (url or "").strip()
    if not clean_url.startswith(("http://", "https://")):
        raise ValueError("Please enter a valid http:// or https:// job or careers URL.")

    skills = get_profile_skills(profile)
    titles = _loads_list(profile.search_titles_json)
    exclude = _loads_list(profile.search_exclude_json)
    locations = _loads_list(profile.search_locations_json)
    max_exp = profile.max_experience_years if profile.max_experience_years is not None else 3
    base_min_score = profile.min_score if profile.min_score is not None else 40
    gh = _loads_dict(profile.github_cache_json)

    items = scrape_career_page_items(
        clean_url,
        raw_html=raw_html,
        title_hint=title_hint,
        scan_directory=scan_directory,
        exclude=None,
        max_siblings=18,
        owner_user_id=user_id,
    )
    if not items:
        raise ValueError("No readable job postings found at that URL. Try opening the page in Chrome and using the PingHR extension button.")

    single_explicit = len(items) == 1
    added = 0
    matched_ids: list[int] = []
    auto_apply_ids: list[int] = []
    summary_items: list[dict] = []

    for item in items:
        listing = _upsert_listing(db, item, owner_user_id=user_id)
        if not listing.email and item.get("email"):
            listing.email = _clean_str(item["email"], 255)

        j_dict = {
            "title": listing.title,
            "description": listing.description,
            "location": listing.location,
            "company": listing.company,
            "email": listing.email or "",
            "source": listing.source or "company_careers",
        }
        sc, matched, exp_label = score_job(
            j_dict,
            skills,
            titles,
            exclude,
            [] if single_explicit else locations,
            max_exp=max_exp,
        )
        sc_val = float(sc) if sc is not None else 0.0
        excluded = (sc is None) or (sc_val <= 0)
        eff_min = _effective_min_score(listing, "", base_min_score, max_exp)
        if not single_explicit and (excluded or sc_val < eff_min):
            continue

        if not exp_label:
            _, exp_label = extract_experience({"title": listing.title, "description": listing.description})

        existing_uj = db.query(UserJob).filter(UserJob.user_id == user_id, UserJob.job_id == listing.id).first()
        if existing_uj:
            uj = existing_uj
            uj.score = sc_val
            uj.matched_skills_json = json.dumps(matched)
            uj.exp_label = exp_label
        else:
            uj = UserJob(
                user_id=user_id,
                job_id=listing.id,
                score=sc_val,
                matched_skills_json=json.dumps(matched),
                exp_label=exp_label,
                status="new",
            )
            db.add(uj)
            db.flush()
            added += 1

        if not uj.cover_letter or not uj.email_subject:
            letter, subject, fit_reason = generate_cover_letter(
                profile,
                secrets_dict,
                {
                    "title": listing.title,
                    "company": listing.company,
                    "location": listing.location,
                    "description": listing.description,
                    "exp_label": uj.exp_label,
                },
                matched,
                gh,
                use_ai=allow_ai,
            )
            uj.cover_letter = letter
            uj.email_subject = subject
            uj.fit_reason = fit_reason

        matched_ids.append(uj.id)
        if not excluded and (sc_val >= eff_min or single_explicit) and (uj.email_override or listing.email) and uj.status == "new":
            auto_apply_ids.append(uj.id)
        summary_items.append({
            "id": uj.id,
            "title": listing.title,
            "company": listing.company,
            "location": listing.location,
            "email": uj.email_override or listing.email or "",
            "score": round(sc_val, 1),
            "status": uj.status,
            "url": listing.url,
        })

    site_saved = False
    if save_career_site:
        first = items[0]
        parsed_u = urllib.parse.urlparse(clean_url)
        m_jobs = re.search(r"^(.*?/(?:jobs|careers))(?:/|$)", parsed_u.path, re.I)
        watch_url = f"{parsed_u.scheme}://{parsed_u.netloc}{m_jobs.group(1)}/" if (m_jobs and scan_directory) else clean_url
        site_saved = _save_user_career_site(db, profile, watch_url, company=first.get("company", ""), location=first.get("location", ""))

    safe_commit(db)

    send_res: dict = {"sent": [], "skipped": [], "errors": []}
    if auto_apply_now and auto_apply_ids:
        send_res = apply_user_jobs_batch(
            db,
            user_id,
            profile,
            secrets_dict,
            auto_apply_ids,
            ignore_limit=False,
            verify_mx=bool(profile.verify_mx),
            allow_ai=allow_ai,
        )
        if send_res.get("sent"):
            from backend.services.autopilot import autopilot_manager
            autopilot_manager.schedule_post_send_reply_check(user_id)

    if matched_ids:
        refresh_job_next_step_notes(db, user_id)
        refreshed = {
            r.id: r.status
            for r in db.query(UserJob).filter(UserJob.id.in_(matched_ids)).all()
        }
        for s_it in summary_items:
            s_it["status"] = refreshed.get(s_it["id"], s_it["status"])

    return {
        "url": clean_url,
        "scanned": len(items),
        "added": added,
        "matched": len(matched_ids),
        "matched_ids": matched_ids,
        "applied": len(send_res.get("sent", [])),
        "sent_ids": send_res.get("sent", []),
        "apply_skipped": len(send_res.get("skipped", [])),
        "apply_errors": len(send_res.get("errors", [])),
        "site_saved": site_saved,
        "items": summary_items,
    }
