import json
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from datetime import date, datetime

from sqlalchemy.orm import Session

from backend.config import PREMIUM_SOURCES, ROOT_DIR
from backend.database import db_write_lock, safe_commit
from backend.models import JobListing, SentHash, UserJob, UserProfile, utcnow
from backend.services.matcher import (
    find_skills,
    generate_cover_letter,
    get_profile_skills,
    http_json,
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
)

REGION_DEFS = {
    "kochi": {"label": "Kochi (Infopark)", "keywords": ["kochi", "infopark", "ernakulam", "kakkanad"], "sources": ["infopark", "linkedin", "jsearch", "jooble"]},
    "trivandrum": {"label": "Trivandrum (Technopark)", "keywords": ["trivandrum", "thiruvananthapuram", "technopark"], "sources": ["technopark", "linkedin", "jsearch", "jooble"]},
    "kozhikode": {"label": "Kozhikode (CyberPark)", "keywords": ["kozhikode", "calicut", "cyberpark"], "sources": ["cyberpark", "linkedin", "jsearch", "jooble"]},
    "bengaluru": {"label": "Bengaluru", "keywords": ["bengaluru", "bangalore"], "sources": ["linkedin", "adzuna", "jsearch", "jooble", "workday", "smartrecruiters", "greenhouse", "lever", "ashby", "arbeitnow", "remotive"], "adzuna_where": "Bengaluru"},
    "chennai": {"label": "Chennai", "keywords": ["chennai"], "sources": ["linkedin", "adzuna", "jsearch", "jooble", "workday", "smartrecruiters", "greenhouse", "arbeitnow", "remotive"], "adzuna_where": "Chennai"},
    "hyderabad": {"label": "Hyderabad", "keywords": ["hyderabad"], "sources": ["linkedin", "adzuna", "jsearch", "jooble", "workday", "smartrecruiters", "greenhouse", "arbeitnow", "remotive"], "adzuna_where": "Hyderabad"},
    "pune_mumbai_ncr": {"label": "Pune / Mumbai / Delhi", "keywords": ["pune", "mumbai", "delhi", "ncr", "noida", "gurgaon", "gurugram"], "sources": ["linkedin", "adzuna", "jsearch", "jooble", "workday", "smartrecruiters", "greenhouse", "arbeitnow", "remotive"]},
    "uae_gulf": {"label": "UAE / Saudi / Gulf", "keywords": ["uae", "dubai", "emirates", "abu dhabi", "saudi", "riyadh", "qatar", "oman"], "sources": ["linkedin", "jsearch", "jooble", "workday", "smartrecruiters", "jobicy", "remotive", "remoteok", "himalayas"]},
    "europe_uk": {"label": "Europe / UK", "keywords": ["switzerland", "germany", "united kingdom", "uk", "london", "netherlands", "belgium", "france", "europe"], "sources": ["linkedin", "arbeitnow", "jsearch", "jooble", "workday", "smartrecruiters", "greenhouse", "lever", "jobicy", "remotive", "weworkremotely", "himalayas"]},
    "north_america": {"label": "USA / Canada", "keywords": ["united states", "usa", "canada", "north america"], "sources": ["linkedin", "jsearch", "jooble", "workday", "smartrecruiters", "greenhouse", "lever", "ashby", "remotive", "remoteok", "jobicy", "weworkremotely", "himalayas", "workingnomads", "hn_hiring"]},
    "apac": {"label": "Singapore / Australia", "keywords": ["singapore", "australia", "apac"], "sources": ["linkedin", "jsearch", "jooble", "workday", "smartrecruiters", "greenhouse", "remotive", "remoteok", "jobicy", "himalayas"]},
    "remote": {"label": "Remote / Worldwide", "keywords": ["remote", "worldwide", "anywhere", "homeoffice", "global", "work from home"], "sources": ["linkedin", "remotive", "remoteok", "arbeitnow", "jobicy", "weworkremotely", "himalayas", "workingnomads", "hn_hiring", "greenhouse", "lever", "ashby", "workday", "smartrecruiters", "jsearch", "jooble"]},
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

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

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

_INFOPARK_IT_WORDS = {
    "python", "odoo", "django", "fastapi", "flask", "erp", "backend", "full stack", "fullstack",
    "software", "developer", "engineer", "programmer", "ai", "ml", "trainee", "intern",
    "junior", "jr", "api", "web", "data", "react", "node", "java", "devops", "qa",
}


def find_email_in_text(text: str) -> str:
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


def _http_get_text(url: str, headers: dict | None = None, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _src_remotive(queries: list[str], **_):
    seen = {}
    for q in queries[:3]:
        try:
            data = http_json("https://remotive.com/api/remote-jobs?search=" + urllib.parse.quote(q), timeout=15)
        except Exception:
            continue
        for j in data.get("jobs", []):
            seen[str(j["id"])] = dict(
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


def _src_remoteok(queries: list[str], **_):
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


def _src_arbeitnow(queries: list[str], **_):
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


def _src_jobicy(queries: list[str], **_):
    seen = {}
    tags = ["python", "dev", "react"]
    for tag in tags:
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


def _src_adzuna(queries: list[str], adzuna_cfg: dict | None = None, **_):
    a = adzuna_cfg or {}
    if not a.get("app_id") or not a.get("app_key"):
        return []
    seen = {}
    for q in queries[:6]:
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


def _src_infopark(queries: list[str], exclude: list[str] | None = None, **_):
    excl = [x.lower() for x in (exclude or [])]
    title_words = {w.lower() for q in queries for w in q.split() if len(w) > 1} | _INFOPARK_IT_WORDS
    candidates = {}
    campuses = (
        ("https://infopark.in/companies-job/infopark-kochi-phase-1", "Infopark Kochi Phase 1, Kerala, India"),
        ("https://infopark.in/companies-job/infopark-kochi-phase-2", "Infopark Kochi Phase 2, Kerala, India"),
        ("https://infopark.in/companies-job/i-by-infopark-ernakulam-south-metro-station", "i by Infopark, Kochi, Kerala, India"),
    )
    for campus_url, campus_loc in campuses:
        try:
            first_html = _http_get_text(campus_url)
            for row in _parse_infopark_rows(first_html):
                row["location"] = campus_loc
                candidates.setdefault(row["url"], row)
            page_nums = [int(p) for p in re.findall(r"page=(\d+)", first_html)]
            max_page = min(max(page_nums, default=1), 5)
            if max_page > 1:
                with ThreadPoolExecutor(max_workers=5) as pool:
                    for page_rows in pool.map(lambda p: _parse_infopark_rows(_http_get_text(f"{campus_url}?page={p}", timeout=12)), range(2, max_page + 1)):
                        for row in page_rows:
                            row["location"] = campus_loc
                            candidates.setdefault(row["url"], row)
        except Exception:
            pass

    filtered = [
        row for row in candidates.values()
        if not any(x in row["title"].lower() for x in excl)
        and _not_expired(row["deadline"])
        and any(re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", row["title"].lower()) for w in title_words)
    ]

    def _detail(row):
        ext_id = row["url"].rstrip("/").split("/")[-1]
        desc = f"Deadline: {row['deadline']}."
        try:
            raw = _http_get_text(row["url"])
            body_m = re.search(r"<body[^>]*>(.*?)(?:<footer|$)", raw, re.S | re.I)
            body = re.sub(r"<(header|nav|script|style).*?</\1>", " ", body_m.group(1) if body_m else raw, flags=re.S | re.I)
            detail_text = strip_html(re.sub(r"<img[^>]*>", " ", body, flags=re.I))
            if detail_text:
                desc = f"Deadline: {row['deadline']}. {detail_text}"
        except Exception:
            pass
        return dict(
            source="infopark", ext_id=ext_id, title=row["title"], company=row["company"],
            location=row.get("location", "Infopark, Kochi, Kerala, India"),
            url=row["url"], description=desc, posted=row["posted"],
        )

    with ThreadPoolExecutor(max_workers=5) as pool:
        return list(pool.map(_detail, filtered[:35]))


def _src_technopark(queries: list[str], exclude: list[str] | None = None, **_):
    import html
    excl = [x.lower() for x in (exclude or [])]
    title_words = {w.lower() for q in queries for w in q.split() if len(w) > 1} | _INFOPARK_IT_WORDS
    first_page = json.loads(_http_get_text("https://technopark.in/api/paginated-jobs?page=1&search=&type=", timeout=15))
    last_page = min(int(first_page.get("last_page", 1)), 5)
    raw_jobs = list(first_page.get("data", []))
    if last_page > 1:
        with ThreadPoolExecutor(max_workers=6) as pool:
            for items in pool.map(lambda p: json.loads(_http_get_text(f"https://technopark.in/api/paginated-jobs?page={p}&search=&type=")).get("data", []), range(2, last_page + 1)):
                raw_jobs.extend(items)

    candidates = []
    for item in raw_jobs:
        jid = str(item.get("id", ""))
        title = item.get("job_title", "")
        if not jid or not _not_expired(item.get("closing_date") or ""):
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
            raw = _http_get_text(f"https://technopark.in/job-details/{jid}")
            m = re.search(r'data-page="([^"]+)"', raw)
            if m:
                jl = (json.loads(html.unescape(m.group(1))).get("props", {}) or {}).get("jobListing") or {}
                email_addr = jl.get("contact_email") or ""
                body_txt = strip_html(jl.get("job_description") or "")
                if body_txt:
                    desc = f"Closing date: {item.get('closing_date', '')}. Email: {email_addr}. {body_txt}"
        except Exception:
            pass
        return dict(
            source="technopark", ext_id=jid, title=item.get("job_title", ""), company=comp,
            location="Technopark, Trivandrum, Kerala, India", url=url,
            description=desc, posted=item.get("posted_date", ""), email=email_addr,
        )

    with ThreadPoolExecutor(max_workers=5) as pool:
        return list(pool.map(_detail, candidates[:35]))


def _src_cyberpark(queries: list[str], exclude: list[str] | None = None, **_):
    excl = [x.lower() for x in (exclude or [])]
    title_words = {w.lower() for q in queries for w in q.split() if len(w) > 1} | _INFOPARK_IT_WORDS
    raw = _http_get_text("https://ulcyberpark.com/jobs")
    candidates = []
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
        if not _not_expired(closing):
            continue
        t_low = title.lower()
        if any(x in t_low for x in excl):
            continue
        if any(re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", t_low) for w in title_words):
            candidates.append(dict(ext_id=m_url.group(2), title=title, company=strip_html(tds[1]), closing=closing, url=m_url.group(1)))

    def _detail(item):
        desc = f"Closing date: {item['closing']}."
        try:
            d_html = _http_get_text(item["url"])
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
            url=item["url"], description=desc, posted="",
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(_detail, candidates[:30]))


def _src_weworkremotely(**_):
    import xml.etree.ElementTree as ET
    feeds = (
        "https://weworkremotely.com/categories/remote-programming-jobs.rss",
        "https://weworkremotely.com/categories/remote-full-stack-programming-jobs.rss",
        "https://weworkremotely.com/categories/remote-back-end-programming-jobs.rss",
        "https://weworkremotely.com/categories/remote-front-end-programming-jobs.rss",
        "https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss",
    )
    seen = {}
    for feed_url in feeds:
        try:
            raw_xml = _http_get_text(feed_url, timeout=15)
            root = ET.fromstring(raw_xml)
        except Exception:
            continue
        for item in root.findall("./channel/item"):
            link = (item.findtext("link") or item.findtext("guid") or "").strip()
            raw_title = (item.findtext("title") or "").strip()
            if not link or not raw_title:
                continue
            if ":" in raw_title:
                company, title = [x.strip() for x in raw_title.split(":", 1)]
            else:
                company, title = "", raw_title
            ext_id = link.rstrip("/").split("/")[-1]
            region = (item.findtext("region") or "Remote").strip() or "Remote"
            seen[ext_id] = dict(
                source="weworkremotely",
                ext_id=ext_id,
                title=title,
                company=company,
                location=f"Remote ({region})",
                url=link,
                description=strip_html(item.findtext("description") or ""),
                posted=(item.findtext("pubDate") or "").strip(),
            )
    return list(seen.values())


def _src_himalayas(**_):
    seen = {}
    for offset in (0, 50):
        try:
            data = http_json(f"https://himalayas.app/jobs/api?limit=50&offset={offset}")
        except Exception:
            continue
        for j in data.get("jobs", []):
            ext_id = str(j.get("guid") or j.get("applicationLink") or "").rstrip("/").split("/")[-1]
            if not ext_id:
                continue
            locs = [str(x).strip() for x in (j.get("locationRestrictions") or []) if x]
            loc_str = "Remote - " + ", ".join(locs[:3]) if locs else "Remote (Worldwide)"
            cats = " ".join(j.get("categories") or [])
            seen[ext_id] = dict(
                source="himalayas",
                ext_id=ext_id,
                title=j.get("title") or "",
                company=j.get("companyName") or "",
                location=loc_str,
                url=j.get("applicationLink") or j.get("guid") or "",
                description=strip_html(j.get("description") or j.get("excerpt") or "") + (f" {cats}" if cats else ""),
                posted=str(j.get("pubDate") or ""),
            )
    return list(seen.values())


def _src_hn_hiring(**_):
    data = http_json("https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=1")
    hits = data.get("hits") or []
    if not hits:
        return []
    story_id = str(hits[0].get("objectID") or "")
    if not story_id:
        return []
    thread = http_json(f"https://hn.algolia.com/api/v1/items/{story_id}")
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
            email=find_email_in_text(text),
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
                items.append(dict(
                    source="greenhouse",
                    ext_id=f"{clean}-{j.get('id')}",
                    title=j.get("title") or "",
                    company=j.get("company_name") or clean.capitalize(),
                    location=loc,
                    url=j.get("absolute_url") or "",
                    description=strip_html(j.get("content") or ""),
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
                    items_out.append(dict(
                        source="lever",
                        ext_id=f"{clean}-{j.get('id')}",
                        title=j.get("text") or "",
                        company=clean.capitalize(),
                        location=loc,
                        url=j.get("hostedUrl") or j.get("applyUrl") or "",
                        description=strip_html(j.get("description") or j.get("descriptionPlain") or ""),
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
                items_out.append(dict(
                    source="ashby",
                    ext_id=f"{clean}-{j.get('id')}",
                    title=j.get("title") or "",
                    company=clean.capitalize(),
                    location=loc,
                    url=j.get("jobUrl") or j.get("applyUrl") or "",
                    description=j.get("descriptionPlain") or strip_html(j.get("descriptionHtml") or ""),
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


def _http_post_json(url: str, payload: dict, headers: dict | None = None, timeout: int = 18):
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
    data = http_json("https://www.workingnomads.com/api/exposed_jobs/")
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


def _src_smartrecruiters(ats_boards: dict | None = None, queries: list[str] | None = None, **_):
    slugs = (ats_boards or {}).get("smartrecruiters") or ["BoschGroup", "ServiceNow"]
    q_words = {w.lower() for q in (queries or []) for w in q.split() if len(w) > 2}
    raw_candidates = []
    for slug in slugs[:12]:
        clean = str(slug).strip()
        if not clean:
            continue
        try:
            data = http_json(f"https://api.smartrecruiters.com/v1/companies/{urllib.parse.quote(clean)}/postings?limit=50", timeout=15)
        except Exception:
            continue
        for item in data.get("content") or []:
            title = item.get("name") or ""
            if q_words and not any(w in title.lower() for w in q_words):
                continue
            raw_candidates.append((clean, item))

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
        try:
            det = http_json(f"https://api.smartrecruiters.com/v1/companies/{urllib.parse.quote(slug)}/postings/{pid}", timeout=12)
            url = det.get("applyUrl") or det.get("postingUrl") or url
            secs = (det.get("jobAd") or {}).get("sections") or {}
            parts = [
                strip_html((secs.get(k) or {}).get("text") or "")
                for k in ("jobDescription", "qualifications", "additionalInformation")
            ]
            desc = " ".join(p for p in parts if p)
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
            posted=str(item.get("releasedDate") or ""),
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(_detail, raw_candidates[:25]))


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


def _src_workday(ats_boards: dict | None = None, queries: list[str] | None = None, **_):
    urls = (ats_boards or {}).get("workday") or [
        "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite",
        "https://adobe.wd5.myworkdayjobs.com/external_experienced",
        "https://salesforce.wd12.myworkdayjobs.com/External_Career_Site",
        "https://cisco.wd5.myworkdayjobs.com/Cisco_Careers",
        "https://intel.wd1.myworkdayjobs.com/External",
        "https://mastercard.wd1.myworkdayjobs.com/CorporateCareers",
    ]
    q_words = {w.lower() for q in (queries or []) for w in q.split() if len(w) > 2}
    search_term = (queries or [""])[0].split()[0] if queries else ""
    candidates = []
    for u in urls[:12]:
        parsed = _parse_workday_base(str(u))
        if not parsed:
            continue
        origin, tenant, site = parsed
        api_url = f"{origin}/wday/cxs/{tenant}/{site}/jobs"
        try:
            res = _http_post_json(api_url, {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": search_term})
        except Exception:
            continue
        for post in res.get("jobPostings") or []:
            title = post.get("title") or ""
            if q_words and not any(w in title.lower() for w in q_words):
                continue
            candidates.append((origin, tenant, site, post))

    def _detail(item):
        origin, tenant, site, post = item
        ext_path = post.get("externalPath") or ""
        job_url = f"{origin}/{site}{ext_path}"
        desc = ""
        try:
            det = http_json(f"{origin}/wday/cxs/{tenant}/{site}{ext_path}", timeout=12)
            info = det.get("jobPostingInfo") or {}
            desc = strip_html(info.get("jobDescription") or "")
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
            posted=str(post.get("postedOn") or ""),
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(_detail, candidates[:25]))


def _src_jsearch(queries: list[str], secrets_dict: dict | None = None, locations: list[str] | None = None, **_):
    api_key = (secrets_dict or {}).get("jsearch_api_key", "")
    if not api_key:
        return []
    loc_hint = f" {locations[0]}" if locations else ""
    seen = {}
    for q in queries[:4]:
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
    for q in queries[:4]:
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


def _src_linkedin(queries=None, locations=None, **_):
    """Fetch public LinkedIn Easy Apply (f_AL=true) job listings."""
    out = []
    seen = set()
    q_list = list(queries or ["software engineer"])[:2]
    loc_list = list(locations or ["India", "Remote"])[:2]
    for q in q_list:
        for loc in loc_list:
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
                with urllib.request.urlopen(req, timeout=10) as r:
                    html_txt = r.read().decode("utf-8", "replace")
            except Exception:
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
                if jid in seen:
                    continue
                seen.add(jid)
                title = strip_html(m_title.group(1)).strip()
                company = strip_html(m_comp.group(1)).strip() if m_comp else "Company"
                jloc = strip_html(m_loc.group(1)).strip() if m_loc else str(loc)
                jurl = (m_link.group(1).split("?")[0] if m_link else f"https://www.linkedin.com/jobs/view/{jid}")
                posted = m_date.group(1) if m_date else ""
                out.append({
                    "source": "linkedin",
                    "ext_id": f"li-{jid}",
                    "title": title,
                    "company": company,
                    "location": jloc,
                    "url": jurl,
                    "description": f"LinkedIn Easy Apply: {title} at {company} ({jloc}). Query: {q}.",
                    "posted": posted,
                    "email": "",
                })
                if len(out) >= 25:
                    return out
    return out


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
    "demo": _src_demo,
}


def _clean_str(val, max_len: int | None = None) -> str:
    s = str(val or "").replace("\x00", "").strip()
    return s[:max_len] if max_len is not None else s


def _upsert_listing(db: Session, item: dict) -> JobListing:
    src = _clean_str(item.get("source") or "unknown", 50)
    ext_id = _clean_str(item.get("ext_id"), 255)
    existing = db.query(JobListing).filter(JobListing.source == src, JobListing.ext_id == ext_id).first()
    desc_clean = _clean_str(item.get("description"), 6000)
    raw_email = _clean_str(item.get("email") or find_email_in_text(desc_clean), 255)
    title_val = _clean_str(item.get("title"), 300)
    company_val = _clean_str(item.get("company"), 200)
    loc_val = _clean_str(item.get("location"), 250)
    url_val = _clean_str(item.get("url"))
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
        if desc_clean:
            existing.description = desc_clean
        if raw_email and not existing.email:
            existing.email = raw_email
        if posted_val and not existing.posted:
            existing.posted = posted_val
        existing.fetched_at = utcnow()
        return existing
    listing = JobListing(
        source=src,
        ext_id=ext_id,
        title=title_val,
        company=company_val,
        location=loc_val,
        url=url_val,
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

    titles = _loads_list(profile.search_titles_json) or ["software engineer", "developer"]
    exclude = _loads_list(profile.search_exclude_json)
    locations = _loads_list(profile.search_locations_json)
    configured_enabled = _loads_list(profile.enabled_sources_json) or ["remotive", "remoteok", "arbeitnow", "jobicy"]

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
    adzuna_country = profile.adzuna_country or "in"
    adzuna_where = profile.adzuna_where or ""
    ats_boards = _loads_dict(getattr(profile, "ats_boards_json", "{}") or "{}")
    # Close any open read transaction before network scraping so SQLite never holds a shared lock
    db.commit()

    if not use_cache_only:
        adzuna_cfg = {
            "app_id": secrets_dict.get("adzuna_app_id", ""),
            "app_key": secrets_dict.get("adzuna_app_key", ""),
            "country": adzuna_country,
            "where": adzuna_where,
        }
        if sel_regions:
            city = next((REGION_DEFS[r].get("adzuna_where") for r in sel_regions if REGION_DEFS[r].get("adzuna_where")), "")
            if city:
                adzuna_cfg["where"] = city

        def _fetch_one(name):
            try:
                items = SOURCES[name](
                    queries=queries,
                    exclude=exclude,
                    adzuna_cfg=adzuna_cfg,
                    ats_boards=ats_boards,
                    secrets_dict=secrets_dict,
                    locations=region_locs,
                )
                return name, items, None
            except Exception as exc:
                return name, [], str(exc)

        fetched_seen_keys = set()
        valid_sources = [n for n in enabled if n in SOURCES]
        pool = ThreadPoolExecutor(max_workers=5)
        fut_map = {pool.submit(_fetch_one, name): name for name in valid_sources}
        try:
            for fut in as_completed(fut_map, timeout=35):
                name, raw_items, err = fut.result()
                if err:
                    source_stats[name] = f"error: {err}"
                    continue
                with db_write_lock:
                    cnt = 0
                    try:
                        for item in raw_items:
                            raw_ext = _clean_str(item.get("ext_id"), 255)
                            raw_src = _clean_str(item.get("source") or name or "unknown", 50)
                            if not raw_ext or (raw_src, raw_ext) in fetched_seen_keys:
                                continue
                            fetched_seen_keys.add((raw_src, raw_ext))
                            listing = _upsert_listing(db, item)
                            catalog_listings.append(listing)
                            cnt += 1
                        safe_commit(db)
                        source_stats[name] = cnt
                    except Exception as db_exc:
                        db.rollback()
                        source_stats[name] = f"db_error: {db_exc}"
        except FuturesTimeoutError:
            for fut, name in fut_map.items():
                if not fut.done():
                    source_stats[name] = "timed_out"
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    # Also include existing shared catalog items matching enabled sources so new users get instant matches
    all_listings = (
        db.query(JobListing)
        .filter(JobListing.source.in_(enabled if not demo else ["demo"]))
        .order_by(JobListing.id.desc())
        .limit(600)
        .all()
    )
    by_id = {l.id: l for l in catalog_listings}
    for l in all_listings:
        by_id.setdefault(l.id, l)

    existing_job_ids = {
        r[0] for r in db.query(UserJob.job_id).filter(UserJob.user_id == user_id).all()
    }
    sent_hashes = {r[0] for r in db.query(SentHash.hash_val).filter(SentHash.user_id == user_id).all()}

    added = 0
    skipped_location = 0
    skipped_score = 0
    new_user_jobs: list[tuple[UserJob, JobListing, list[str]]] = []
    with db_write_lock:
        for listing in by_id.values():
            if listing.id in existing_job_ids:
                continue
            j_dict = {
                "source": listing.source,
                "title": listing.title,
                "company": listing.company,
                "location": listing.location,
                "description": listing.description,
                "email": listing.email,
            }
            if sel_regions and "remote" in sel_regions and listing.source in ("remotive", "remoteok", "arbeitnow"):
                loc_check = region_locs + ["india"]
            else:
                loc_check = region_locs
            sc, matched, exp_label = score_job(j_dict, skills, score_titles, exclude, loc_check, max_exp=max_exp)
            if sc is None:
                skipped_location += 1
                continue
            if sc < min_score:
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

        # Draft fast initial cover letters (AI runs on Redraft or Send so scanning stays fast)
        for uj, listing, matched in sorted(new_user_jobs, key=lambda x: x[0].score, reverse=True)[:150]:
            j_dict = {
                "id": uj.id,
                "title": listing.title,
                "company": listing.company,
                "location": listing.location,
                "description": listing.description,
                "exp_label": uj.exp_label,
            }
            letter, subject, fit_reason = generate_cover_letter(
                profile, secrets_dict, j_dict, matched, gh, sent_hashes=sent_hashes, use_ai=False
            )
            uj.cover_letter = letter
            uj.email_subject = subject
            uj.fit_reason = fit_reason
        safe_commit(db)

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
            j_dict = {
                "title": listing.title,
                "description": listing.description,
                "location": listing.location,
            }
            sc, matched, exp_label = score_job(j_dict, skills, titles, exclude, locations, max_exp=max_exp)
            if sc is None or sc < min_score:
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
        ok, _ = verify_email_deliverability(db, user_id, p["email"], excluded_domains=excluded_domains, check_mx=True)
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
            "description": p["desc"],
            "posted": date.today().isoformat(),
            "email": p["email"],
        })
        existing_uj = db.query(UserJob).filter(UserJob.user_id == user_id, UserJob.job_id == listing.id).first()
        if existing_uj:
            continue
        sc, matched, _ = score_job(
            {"title": p["title"], "description": p["desc"], "location": p["location"]},
            skills, titles, [], [], max_exp=profile.max_experience_years or 3,
        )
        uj = UserJob(
            user_id=user_id,
            job_id=listing.id,
            score=max(sc or 0.0, 75.0),
            matched_skills_json=json.dumps(matched),
            exp_label="0-2 yrs (Partner)",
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
