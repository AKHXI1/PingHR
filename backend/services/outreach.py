import base64
import email as email_pkg
import hashlib
import html as html_lib
import imaplib
import json
import os
import quopri
import random
import re
import smtplib
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from email.header import decode_header
from email.message import EmailMessage
from email.utils import make_msgid, parseaddr, parsedate_to_datetime
from pathlib import Path

from sqlalchemy import or_
from sqlalchemy.orm import Session

from backend.config import GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET
from backend.database import safe_commit
from backend.models import BouncedEmail, JobListing, SentHash, SentRecipient, UserAutopilotState, UserDismissedJob, UserJob, UserProfile, UserSecrets, utcnow
from backend.security import encrypt_secret
from backend.services.matcher import generate_cover_letter, strip_html
from backend.services.storage import compact_user_job_row, prune_compact_storage, unpack_resume_blob

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

EMAIL_STRICT_RE = re.compile(r"^[A-Za-z0-9_.+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9-.]+$")
EMAIL_SCAN_RE = re.compile(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9-.]+")

BLOCKED_PREFIXES = {
    "noreply", "no-reply", "donotreply", "do-not-reply", "postmaster",
    "abuse", "mailer-daemon", "root", "webmaster", "privacy", "compliance",
    "bounce", "spam", "unsubscribe", "security", "infosec", "legal", "gdpr",
    "dpo", "dmca", "support", "helpdesk", "sales", "billing", "press", "pr",
    "media", "publicrelations", "comms", "editorial", "marketing", "newsletter", "notifications",
}

_NON_HR_LOCAL_RE = re.compile(
    r"(?:accommodat|accessib|eeo|diversity|inclusion|belonging|recruiting-?support|"
    r"candidate-?support|talent-?support|helpdesk|servicedesk|infosec|"
    r"whistleblower|unsubscribe|newsletter|no[-_.]?reply|donotreply|"
    r"press|public[-_.]?relations|mediarelations)",
    re.I,
)

_FORM_BUILDER_HOSTS = (
    "tally.so", "typeform.com", "airtable.com", "forms.gle",
    "docs.google.com", "jotform.com", "calendly.com", "notion.site",
)

BLOCKED_DOMAINS = {
    "example.com", "example.org", "domain.com", "email.com", "test.com",
    "sentry.io", "w3.org", "schema.org", "wixpress.com", "cloudflare.com",
    "gravatar.com", "wordpress.org", "localhost",
    "infopark.in", "ulcyberpark.com", "technopark.in", "cyberparkkerala.org",
    "ycombinator.com", "workingnomads.com", "weworkremotely.com", "himalayas.app", "arbeitnow.com",
    "jobicy.com", "remoteok.com", "remoteok.io", "remotive.com", "remotive.io",
    "indeed.com", "linkedin.com", "glassdoor.com", "monster.com",
    "ziprecruiter.com", "wellfound.com", "angel.co", "simplyhired.com",
    *_FORM_BUILDER_HOSTS,
}

_CLOSED_POSTING_RE = re.compile(
    r"\b(no longer taking applications|no longer accepting applications|"
    r"applications are (?:now )?closed|position has been filled|role has been filled)\b",
    re.I,
)


def is_closed_job_posting(title: str = "", description: str = "") -> bool:
    head = f"{title or ''} {(description or '')[:500]}"
    return bool(_CLOSED_POSTING_RE.search(head))

_FREEMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "outlook.com",
    "hotmail.com", "live.com", "icloud.com", "proton.me", "protonmail.com", "zoho.com",
}

IGNORE_ASSET_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js", ".woff", ".ico")
_MX_CACHE: dict[str, list[str]] = {}


def extract_domain(email_or_url: str) -> str:
    val = (email_or_url or "").strip().lower()
    if not val:
        return ""
    if "@" in val:
        return val.split("@")[-1].strip().rstrip(".")
    parsed = urllib.parse.urlparse(val if "://" in val else f"https://{val}")
    return parsed.netloc.lower().removeprefix("www.").strip()


def quarantine_email(db: Session, user_id: int, email_addr: str, reason: str = ""):
    clean = (email_addr or "").strip().lower().rstrip(".")
    if not clean or "@" not in clean:
        return
    exists = db.query(BouncedEmail).filter(BouncedEmail.user_id == user_id, BouncedEmail.email == clean).first()
    if not exists:
        db.add(BouncedEmail(user_id=user_id, email=clean, reason=reason[:250]))
        safe_commit(db)


def get_mx_records(domain: str, timeout: float = 4.0) -> list[str]:
    clean = (domain or "").strip().lower().rstrip(".")
    if not clean:
        return []
    if clean in _MX_CACHE:
        return _MX_CACHE[clean]
    mx_hosts = []
    try:
        kwargs = {"capture_output": True, "text": True, "timeout": timeout}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(["nslookup", "-type=mx", clean], **kwargs)
        out = (res.stdout or "") + "\n" + (res.stderr or "")
        mx_hosts = [h.rstrip(".") for h in re.findall(r"mail exchanger\s*=\s*([^\s,;]+)", out, re.I) if h.rstrip(".")]
    except Exception:
        pass
    if not mx_hosts:
        try:
            infos = socket.getaddrinfo(clean, None)
            mx_hosts = sorted({info[4][0] for info in infos if info and info[4]})
        except Exception:
            mx_hosts = []
    _MX_CACHE[clean] = mx_hosts
    return mx_hosts


def is_non_hr_email(email_addr: str) -> bool:
    clean = (email_addr or "").strip().lower().rstrip(".")
    if "@" not in clean:
        return True
    user_part = clean.split("@", 1)[0]
    if user_part in BLOCKED_PREFIXES or user_part.startswith(("no-reply", "noreply", "donotreply")):
        return True
    return bool(_NON_HR_LOCAL_RE.search(user_part))


def verify_email_deliverability(
    db: Session | None,
    user_id: int | None,
    email_addr: str,
    excluded_domains: list[str] | None = None,
    check_mx: bool = True,
    allow_freemail: bool = True,
) -> tuple[bool, str]:
    clean = (email_addr or "").strip().lower().rstrip(".")
    if not clean or not EMAIL_STRICT_RE.match(clean):
        return False, f"Invalid email syntax: {clean or '(empty)'}"
    if any(clean.endswith(ext) for ext in IGNORE_ASSET_EXTS):
        return False, "Asset filename matched instead of email"

    user_part, domain = clean.split("@", 1)
    if db is not None and user_id is not None:
        bounced = db.query(BouncedEmail).filter(BouncedEmail.user_id == user_id, BouncedEmail.email == clean).first()
        if bounced:
            return False, f"Email '{clean}' is quarantined (previous bounce)"
    if is_non_hr_email(clean):
        return False, f"Blocked non-HR / ADA / automated prefix: {user_part}@"
    if domain in BLOCKED_DOMAINS:
        return False, f"Blocked or aggregator domain: {domain}"
    if not allow_freemail and domain in _FREEMAIL_DOMAINS:
        return False, f"Skipped freemail domain during web crawl: {domain}"
    for exc in (excluded_domains or []):
        ex = (exc or "").strip().lower()
        if ex and (ex == domain or domain.endswith("." + ex)):
            return False, f"Excluded domain in settings: {domain}"

    if check_mx:
        mx = get_mx_records(domain)
        if not mx:
            return False, f"Domain '{domain}' has no active MX/A mail records"
        return True, f"Deliverable (MX/A: {mx[0]})"
    return True, "Syntax & blocklist checks passed"


def _root_domain(host: str) -> str:
    h = (host or "").lower().removeprefix("www.").strip(".")
    parts = [p for p in h.split(".") if p]
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "ac", "gov") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else h


def _email_matches_site_or_company(
    email_addr: str,
    site_host: str,
    company: str = "",
    allow_company_freemail: bool = False,
) -> bool:
    if "@" not in email_addr:
        return False
    local_part, em_dom = email_addr.lower().split("@", 1)
    comp_key = normalize_company_key(company)
    if em_dom in _FREEMAIL_DOMAINS:
        if allow_company_freemail and comp_key and len(comp_key) >= 4:
            clean_local = re.sub(r"[^a-z0-9]+", "", local_part)
            return comp_key in clean_local
        return False
    site_root = _root_domain(site_host)
    em_root = _root_domain(em_dom)
    if site_root and em_root and em_root == site_root:
        return True
    if comp_key and len(comp_key) >= 4 and comp_key in re.sub(r"[^a-z0-9]+", "", em_root):
        return True
    return False


def _score_email(email_addr: str) -> int:
    e = email_addr.lower()
    if any(k in e for k in ("careers", "career", "jobs", "job", "hiring", "recruit", "talent", "hr")):
        return 100
    if any(k in e for k in ("apply", "resume", "cv", "join")):
        return 90
    if any(k in e for k in ("team", "people")):
        return 70
    if any(k in e for k in ("info", "contact", "hello")):
        return 45
    return 25


def decode_cfemail(hex_str: str) -> str:
    """Decode Cloudflare's hex-encoded data-cfemail string into an email address."""
    clean = re.sub(r"[^0-9a-fA-F]", "", hex_str or "")
    if len(clean) < 4 or len(clean) % 2 != 0:
        return ""
    try:
        key = int(clean[:2], 16)
        decoded = "".join(chr(int(clean[i : i + 2], 16) ^ key) for i in range(2, len(clean), 2))
        return decoded.strip() if "@" in decoded else ""
    except Exception:
        return ""


def normalize_obfuscated_emails(raw_text: str) -> str:
    """Decode HTML entities, unicode escapes, Cloudflare cfemail, and [at]/[dot] obfuscations."""
    if not raw_text:
        return ""
    s = re.sub(r"(?:\\?u003[ce])+", " ", raw_text, flags=re.I)
    s = html_lib.unescape(s)
    s = re.sub(
        r'data-cfemail=["\']([0-9a-fA-F]+)["\']',
        lambda m: f" {decode_cfemail(m.group(1))} ",
        s,
        flags=re.I,
    )
    s = re.sub(
        r"/cdn-cgi/l/email-protection#([0-9a-fA-F]+)",
        lambda m: f" {decode_cfemail(m.group(1))} ",
        s,
        flags=re.I,
    )
    s = re.sub(r"\s*(?:\[at\]|\(at\)|\{at\}|\[@\])\s*", "@", s, flags=re.I)
    s = re.sub(r"\s*(?:\[dot\]|\(dot\)|\{dot\})\s*", ".", s, flags=re.I)
    return s


def extract_emails_from_html(raw_html: str, allow_freemail: bool = True) -> list[str]:
    raw = raw_html or ""
    found = set()
    for hex_str in re.findall(r'(?:data-cfemail=["\']|/cdn-cgi/l/email-protection#)([0-9a-fA-F]+)', raw, re.I):
        dec = decode_cfemail(hex_str).strip().rstrip(".,;:!?").lower()
        if dec:
            ok, _ = verify_email_deliverability(None, None, dec, check_mx=False, allow_freemail=allow_freemail)
            if ok:
                found.add(dec)
    norm = normalize_obfuscated_emails(raw)
    for m in re.findall(r"mailto:([^\"'\s>?&#]+)", norm, re.I):
        clean_m = urllib.parse.unquote(m).strip().rstrip(".,;:!?").lower()
        ok, _ = verify_email_deliverability(None, None, clean_m, check_mx=False, allow_freemail=allow_freemail)
        if ok:
            found.add(clean_m)
    plain = re.sub(r"<[^>]+>", " ", norm)
    for m in EMAIL_SCAN_RE.findall(plain):
        clean_m = m.strip().rstrip(".,;:!?").lower()
        ok, _ = verify_email_deliverability(None, None, clean_m, check_mx=False, allow_freemail=allow_freemail)
        if ok:
            found.add(clean_m)
    return sorted(found, key=_score_email, reverse=True)


def find_emails_for_website(
    base_url: str,
    timeout: int = 5,
    allow_freemail: bool = False,
    company: str = "",
    allow_company_freemail: bool = True,
) -> list[str]:
    if not base_url:
        return []
    url = base_url if base_url.startswith(("http://", "https://")) else f"https://{base_url}"
    parsed = urllib.parse.urlparse(url)
    host = (parsed.netloc or "").lower()
    if not host or any(skip in host for skip in _SKIP_CRAWL_HOSTS):
        return []
    root = f"{parsed.scheme}://{parsed.netloc}"
    found = set()
    for path in ("", "/careers", "/jobs", "/contact", "/contact-us", "/about", "/about-us", "/join-us"):
        try:
            req = urllib.request.Request(
                urllib.parse.urljoin(root, path),
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/125.0 Safari/537.36",
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if "text/html" not in (r.headers.get("Content-Type") or "").lower():
                    continue
                final_host = (urllib.parse.urlparse(r.geturl()).netloc or host).lower()
                raw_html = r.read().decode("utf-8", "replace")[:250000]
                for e in extract_emails_from_html(raw_html, allow_freemail=allow_freemail or allow_company_freemail):
                    if allow_freemail or _email_matches_site_or_company(
                        e, final_host, company=company, allow_company_freemail=allow_company_freemail
                    ):
                        found.add(e)
                if any(_score_email(e) >= 90 for e in found):
                    break
        except Exception:
            continue
    return sorted(found, key=_score_email, reverse=True)


_TYPO_DOMAIN_FIXES = (
    ("gobal.com", "global.com"),
    ("gamil.com", "gmail.com"),
    ("gmial.com", "gmail.com"),
    ("yaho.com", "yahoo.com"),
    ("outlok.com", "outlook.com"),
    ("hotmal.com", "hotmail.com"),
    ("technologes.", "technologies."),
    (".co.im", ".co.in"),
)


_DIRECT_JOB_BOARD_SOURCES = {
    "infopark", "technopark", "cyberpark", "greenhouse", "lever",
    "ashby", "smartrecruiters", "workday", "linkedin", "company_careers", "partners",
}
_AGGREGATOR_REPOST_SOURCES = {
    "remotive", "remoteok", "arbeitnow", "jobicy",
    "weworkremotely", "himalayas", "workingnomads", "hn_hiring",
    "adzuna", "jsearch", "jooble",
}
_INDIAN_PARK_SOURCES = {"infopark", "technopark", "cyberpark"}

_JOB_REF_HDR_RE = re.compile(r"([a-z0-9_.-]+:[^\s,;]+)", re.I)
_JOB_REF_BODY_RE = re.compile(r"(?:^|\s)\[?Ref:\s*#?([A-Za-z0-9_.:/-]{3,120})\]?", re.I | re.M)
_JOB_URL_ID_RES = (
    re.compile(r"technopark\.in/job-details/(\d+)", re.I),
    re.compile(r"infopark\.in/[^\s?#]+/(\d+)(?:$|[/?#])", re.I),
    re.compile(r"ulcyberpark\.com/job_vacancy\?job_id=(\d+)", re.I),
)


def make_job_key(source: str = "", ext_id: str = "") -> str:
    src = (source or "").strip().lower()[:50]
    eid = (ext_id or "").strip()[:200]
    if src and eid:
        return f"{src}:{eid}"[:255]
    return ""


def _extract_job_ref_from_email(subject: str = "", body: str = "", header_ref: str = "") -> str:
    hdr = (header_ref or "").strip()
    if hdr:
        m = _JOB_REF_HDR_RE.search(hdr)
        return (m.group(1) if m else hdr)[:255]
    for txt in (body or "", subject or ""):
        m_ref = _JOB_REF_BODY_RE.search(txt)
        if m_ref:
            return m_ref.group(1).strip().rstrip(".,;)]")[:255]
    # Also detect explicit park URLs in manual Gmail bodies
    combined = f"{subject or ''}\n{body or ''}"
    for src_name, rx in zip(("technopark", "infopark", "cyberpark"), _JOB_URL_ID_RES):
        m_u = rx.search(combined)
        if m_u:
            return f"{src_name}:{m_u.group(1)}"
    return ""


def parse_job_posted_datetime(posted: str, now_naive: datetime | None = None) -> tuple[datetime | None, bool]:
    """Parse JobListing.posted across ISO, DD-MM-YYYY, RFC2822, Unix epoch, and Workday relative strings.
    Returns (utc_naive_datetime_or_None, is_date_only).
    """
    raw = (posted or "").strip()
    if not raw:
        return None, True
    now_dt = now_naive or utcnow()
    low = raw.lower()

    if "today" in low or "just posted" in low:
        return now_dt.replace(hour=0, minute=0, second=0, microsecond=0), True
    if "yesterday" in low:
        d = now_dt - timedelta(days=1)
        return d.replace(hour=0, minute=0, second=0, microsecond=0), True
    m_rel = re.search(r"(\d+)\s*\+?\s*days?\s+ago", low)
    if m_rel:
        d = now_dt - timedelta(days=int(m_rel.group(1)))
        return d.replace(hour=0, minute=0, second=0, microsecond=0), True

    if re.fullmatch(r"\d{10,13}", raw):
        try:
            val = int(raw)
            if len(raw) == 13:
                val = val / 1000.0
            dt = datetime.fromtimestamp(val, tz=timezone.utc).replace(tzinfo=None)
            return dt, False
        except Exception:
            return None, True

    # Date-only formats (Infopark DD-MM-YYYY, Technopark/LinkedIn YYYY-MM-DD, etc.)
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(raw, fmt), True
        except ValueError:
            pass

    # ISO-8601 full timestamp
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt, False
    except Exception:
        pass

    # RFC 2822 / email date string
    try:
        dt = parsedate_to_datetime(raw)
        if dt is not None:
            if dt.tzinfo is not None:
                dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
            return dt, False
    except Exception:
        pass

    return None, True


def normalize_company_key(company: str) -> str:
    s = re.sub(r"\b(pvt|private|ltd|limited|llp|inc|llc|corp|technologies|solutions|india)\b", "", (company or "").lower())
    return re.sub(r"[^a-z0-9]+", "", s).strip()


def normalize_role_key(title: str) -> str:
    s = re.sub(r"\([^)]*\)", " ", (title or "").lower())
    s = re.sub(r"\b(remote|urgent|immediate|hiring|fresher|intern|junior|senior|sr|jr|lead|i|ii|iii)\b", " ", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _roles_match(rk_a: str, rk_b: str) -> bool:
    if not rk_a or not rk_b:
        return False
    if rk_a == rk_b:
        return True
    toks_a = set(rk_a.split())
    toks_b = set(rk_b.split())
    return len(toks_a) >= 2 and toks_a == toks_b


def _is_posted_after_sent(
    posted_str: str,
    sent_at: datetime | None,
    source: str = "",
    location: str = "",
) -> bool | None:
    """Return True if posting is strictly newer than sent_at, False if posted on/before sent_at, None if posted date missing."""
    if not sent_at:
        return None
    posted_dt, is_date_only = parse_job_posted_datetime(posted_str)
    if posted_dt is None:
        return None
    if is_date_only:
        src_low = (source or "").strip().lower()
        loc_low = (location or "").strip().lower()
        # Indian job boards publish date-only strings in IST calendar days
        sent_ref = (sent_at + timedelta(hours=5, minutes=30)) if (src_low in _INDIAN_PARK_SOURCES or "india" in loc_low) else sent_at
        return posted_dt.date() > sent_ref.date()
    return posted_dt > (sent_at + timedelta(minutes=5))


def record_sent_recipient(
    db: Session,
    user_id: int,
    email_addr: str = "",
    company: str = "",
    title: str = "",
    source_tag: str = "direct_send",
    sent_at: datetime | None = None,
    company_key: str = "",
    role_key: str = "",
    job_key: str = "",
    seen_keys: set[str] | None = None,
) -> bool:
    """Persist a compact (~150B) permanent dedupe marker for an applied job or Sent Mail contact."""
    em_low = (email_addr or "").strip().lower()[:255]
    ck = (company_key or normalize_company_key(company))[:120]
    rk = (role_key or normalize_role_key(title))[:120]
    jk = (job_key or "").strip().lower()[:255]
    eff_dt = sent_at or utcnow()

    if jk:
        dkey = f"jk:{jk}"[:255]
    elif em_low:
        dkey = f"er:{em_low}|{rk or ck or '-'}"[:255]
    elif ck and rk:
        dkey = f"rk:{ck}|{rk}"[:255]
    else:
        return False

    sess_bucket = db.info.setdefault("_sr_keys", {}).setdefault(user_id, set())
    if seen_keys is not None and dkey in seen_keys:
        # Refresh existing row timestamp/fields if this is a newer send or has richer metadata
        existing = (
            db.query(SentRecipient)
            .filter(SentRecipient.user_id == user_id, SentRecipient.dedupe_key == dkey)
            .first()
        )
        if existing:
            if eff_dt and (not existing.sent_at or eff_dt > existing.sent_at):
                existing.sent_at = eff_dt
            if ck and not existing.company_key:
                existing.company_key = ck
                existing.company = (company or "")[:160]
            if rk and not existing.role_key:
                existing.role_key = rk
                existing.title = (title or "")[:200]
            if jk and not getattr(existing, "job_key", ""):
                existing.job_key = jk
        return False

    if dkey in sess_bucket:
        return False
    existing = (
        db.query(SentRecipient)
        .filter(SentRecipient.user_id == user_id, SentRecipient.dedupe_key == dkey)
        .first()
    )
    if existing:
        sess_bucket.add(dkey)
        if seen_keys is not None:
            seen_keys.add(dkey)
        if eff_dt and (not existing.sent_at or eff_dt > existing.sent_at):
            existing.sent_at = eff_dt
        if ck and not existing.company_key:
            existing.company_key = ck
            existing.company = (company or "")[:160]
        if rk and not existing.role_key:
            existing.role_key = rk
            existing.title = (title or "")[:200]
        if jk and not getattr(existing, "job_key", ""):
            existing.job_key = jk
        return False

    sess_bucket.add(dkey)
    if seen_keys is not None:
        seen_keys.add(dkey)

    # Upgrade/remove legacy role-less Sent Mail placeholder rows for this email once a role or Job ID is resolved
    if em_low and (rk or jk):
        stale_keys = [k for k in (f"er:{em_low}|-", f"er:{em_low}|{ck}" if ck else "") if k and k != dkey]
        if stale_keys:
            db.query(SentRecipient).filter(
                SentRecipient.user_id == user_id,
                SentRecipient.dedupe_key.in_(stale_keys),
                SentRecipient.role_key == "",
                SentRecipient.source_tag == "sent_mail",
            ).delete(synchronize_session=False)
            for sk in stale_keys:
                sess_bucket.discard(sk)
                if seen_keys is not None:
                    seen_keys.discard(sk)

    db.add(
        SentRecipient(
            user_id=user_id,
            dedupe_key=dkey,
            email=em_low,
            job_key=jk,
            company_key=ck,
            role_key=rk,
            company=(company or "")[:160],
            title=(title or "")[:200],
            source_tag=(source_tag or "direct_send")[:40],
            sent_at=eff_dt,
        )
    )
    return True


def _load_applied_records(
    db: Session,
    user_id: int,
    days: int = 15,
    sent_days: int = 180,
    include_synced_user_jobs: bool = True,
) -> list[dict]:
    """Load unified applied records from UserJob + SentRecipient for accurate Job ID & date-aware matching."""
    now_dt = utcnow()
    cutoff = now_dt - timedelta(days=days)
    sent_cutoff = now_dt - timedelta(days=sent_days)
    records: list[dict] = []

    rows = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == user_id, UserJob.status.in_(["applied", "interview", "offer", "rejected"]))
        .all()
    )
    for uj, listing in rows:
        notes_low = (uj.notes or "").lower()
        is_synced_only = "[synced: already applied" in notes_low and not (uj.message_id or "").strip()
        if not include_synced_user_jobs and is_synced_only:
            continue
        em = (uj.email_override or listing.email or "").strip().lower()
        urls = {u for u in ((getattr(listing, "apply_url", "") or "").strip(), (listing.url or "").strip()) if u}
        dt = uj.applied_at
        within_15d = bool(not dt or dt >= cutoff)
        records.append({
            "source": (listing.source or "").strip().lower(),
            "ext_id": (listing.ext_id or "").strip(),
            "job_key": make_job_key(listing.source, listing.ext_id),
            "urls": urls,
            "email": em,
            "company_key": normalize_company_key(listing.company),
            "role_key": normalize_role_key(listing.title),
            "sent_at": dt,
            "source_tag": "synced_user_job" if is_synced_only else "user_job",
            "within_15d": within_15d,
        })

    sr_rows = (
        db.query(SentRecipient)
        .filter(SentRecipient.user_id == user_id, SentRecipient.sent_at >= sent_cutoff)
        .all()
    )
    for sr in sr_rows:
        jk = (getattr(sr, "job_key", "") or "").strip().lower()
        sr_src = jk.split(":", 1)[0] if ":" in jk else ""
        sr_eid = jk.split(":", 1)[1] if ":" in jk else ""
        dt = sr.sent_at
        within_15d = bool(not dt or dt >= cutoff)
        records.append({
            "source": sr_src,
            "ext_id": sr_eid,
            "job_key": jk,
            "urls": set(),
            "email": (sr.email or "").strip().lower(),
            "company_key": (sr.company_key or "").strip(),
            "role_key": (sr.role_key or "").strip(),
            "sent_at": dt,
            "source_tag": (sr.source_tag or "").strip().lower(),
            "within_15d": within_15d,
        })

    return records


def _match_applied_record(
    listing: JobListing,
    email_override: str,
    records: list[dict],
    allow_cross_source_repost_block: bool = True,
    respect_15d_for_inapp: bool = True,
) -> dict | None:
    """Return the blocking/matching prior applied record for a candidate job, or None if it's a genuinely new opening."""
    cand_src = (listing.source or "").strip().lower()
    cand_eid = (listing.ext_id or "").strip()
    cand_jk = make_job_key(cand_src, cand_eid)
    cand_urls = {u for u in ((getattr(listing, "apply_url", "") or "").strip(), (listing.url or "").strip()) if u}
    cand_em = (email_override or listing.email or "").strip().lower()
    cand_ck = normalize_company_key(listing.company)
    cand_rk = normalize_role_key(listing.title)
    cand_is_direct = cand_src in _DIRECT_JOB_BOARD_SOURCES

    for rec in records:
        rec_jk = rec.get("job_key") or ""
        rec_src = rec.get("source") or ""
        rec_urls = rec.get("urls") or set()
        rec_em = rec.get("email") or ""
        rec_ck = rec.get("company_key") or ""
        rec_rk = rec.get("role_key") or ""
        rec_sent = rec.get("sent_at")
        rec_tag = rec.get("source_tag") or ""
        within_15d = bool(rec.get("within_15d", True))

        # 1. Exact Job ID or URL match -> always already applied
        if rec_jk and cand_jk and rec_jk == cand_jk:
            return {"reason": "exact_job_id", "sent_at": rec_sent, "record": rec}
        if cand_urls and rec_urls and (cand_urls & rec_urls):
            return {"reason": "exact_url", "sent_at": rec_sent, "record": rec}

        # Check role + company/email relation
        same_company = bool(cand_ck and rec_ck and cand_ck == rec_ck)
        same_email = bool(cand_em and rec_em and cand_em == rec_em)
        if not (same_company or same_email):
            continue

        if rec_rk:
            if not _roles_match(cand_rk, rec_rk):
                # Same HR email or company, DIFFERENT role -> allow!
                continue
        else:
            # Generic sent mail without parsed role: only match when email matches directly
            if not same_email:
                continue

        # 2. Both have explicit job_key and they differ
        if rec_jk and cand_jk and rec_jk != cand_jk:
            # On the same direct board (e.g. technopark:34625 vs technopark:34769), different ext_id = different opening!
            if cand_is_direct and rec_src == cand_src:
                continue
            # Cross-source aggregator reposts within 15d are treated as duplicates
            is_agg_repost = (cand_src in _AGGREGATOR_REPOST_SOURCES or rec_src in _AGGREGATOR_REPOST_SOURCES)
            if allow_cross_source_repost_block and is_agg_repost and within_15d:
                return {"reason": "cross_source_repost", "sent_at": rec_sent, "record": rec}
            # Direct board cross-site or direct board with newer posted date -> allow!
            posted_newer = _is_posted_after_sent(listing.posted or "", rec_sent, source=cand_src, location=listing.location or "")
            if posted_newer is True:
                continue
            if cand_is_direct and rec_src in _DIRECT_JOB_BOARD_SOURCES and rec_src != cand_src:
                # Posted on two different direct boards on/before sent date: only block if within 15d & not newer
                if respect_15d_for_inapp and not within_15d:
                    continue
                if posted_newer is False and within_15d:
                    return {"reason": "same_role_prior_or_missing_date", "sent_at": rec_sent, "record": rec}
            continue

        # 3. Prior record has NO explicit job_key (e.g., manual Gmail send or legacy sync)
        posted_newer = _is_posted_after_sent(listing.posted or "", rec_sent, source=cand_src, location=listing.location or "")
        if posted_newer is True:
            # Strictly posted AFTER the prior email was sent -> genuinely new opening!
            continue

        # If posted_newer is False (posted on/before sent_at) OR None (missing posted date e.g. Cyberpark):
        # Safe fallback: prevent re-applying to the older opening!
        if rec_tag in ("user_job", "direct_send", "manual_mark") and respect_15d_for_inapp and not within_15d:
            continue
        return {"reason": "prior_or_missing_date", "sent_at": rec_sent, "record": rec}

    return None


def recent_applied_keys(db: Session, user_id: int, days: int = 15, sent_days: int = 180) -> dict:
    records = _load_applied_records(db, user_id, days=days, sent_days=sent_days, include_synced_user_jobs=True)
    role_company_keys = set()
    recent_emails = set()
    synced_emails = set()
    for rec in records:
        if rec["within_15d"] or rec["source_tag"] in ("sent_mail", "local_sync", "legacy_sync"):
            if rec["email"]:
                recent_emails.add(rec["email"])
            if rec["company_key"] and rec["role_key"]:
                role_company_keys.add((rec["company_key"], rec["role_key"]))
        if rec["email"] and (rec["source_tag"] in ("sent_mail", "local_sync", "legacy_sync") or not rec["role_key"]):
            synced_emails.add(rec["email"])
    return {
        "records": records,
        "role_company_keys": role_company_keys,
        "recent_emails": recent_emails,
        "synced_emails": synced_emails,
    }


def _try_fix_typo_email(email_addr: str) -> str:
    if "@" not in email_addr:
        return ""
    local, dom = email_addr.strip().lower().split("@", 1)
    for bad, good in _TYPO_DOMAIN_FIXES:
        if bad in dom:
            return f"{local}@{dom.replace(bad, good)}"
    return ""


def analyze_and_recover_bounced_jobs(
    db: Session,
    user_id: int,
    profile: UserProfile | None,
    limit: int = 25,
    force: bool = False,
) -> dict:
    """Analyze bounced jobs, fix typos or discover alternate HR emails, or convert to Web-Apply."""
    excluded = json.loads(profile.excluded_domains_json or "[]") if profile else []
    check_mx = bool(profile.verify_mx) if profile else True
    rows = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == user_id, UserJob.status == "bounced")
        .order_by(UserJob.id.asc())
        .all()
    )
    bounced_set = {
        b[0].strip().lower()
        for b in db.query(BouncedEmail.email).filter(BouncedEmail.user_id == user_id).all()
        if b[0]
    }
    stats = {
        "checked": 0,
        "fixed_typo": 0,
        "found_alt_email": 0,
        "converted_web_apply": 0,
        "unrecoverable": 0,
        "details": [],
    }
    for uj, listing in rows:
        if stats["checked"] >= limit:
            break
        if not force and "[Bounce-Analyzed]" in (uj.notes or ""):
            continue
        stats["checked"] += 1
        bad_email = (uj.email_override or listing.email or "").strip().lower()
        bad_dom = extract_domain(bad_email)
        recovered = False
        reply_ctx = f"{uj.reply_subject or ''} {uj.reply_snippet or ''}"
        portal_redirect_only = bool(
            re.search(
                r"do not accept applications|not accept(?:ing)? applications|"
                r"please apply (?:online )?(?:at|via|through) our|use our careers portal",
                reply_ctx,
                re.I,
            )
        )

        # 1. Try domain typo auto-fix (e.g. prompttechgobal.com -> prompttechglobal.com)
        fixed_email = "" if portal_redirect_only else _try_fix_typo_email(bad_email)
        if fixed_email and fixed_email != bad_email and fixed_email not in bounced_set:
            ok, _ = verify_email_deliverability(db, user_id, fixed_email, excluded_domains=excluded, check_mx=check_mx)
            if ok:
                uj.email_override = fixed_email
                uj.status = "new"
                uj.reply_subject = ""
                uj.notes = f"[Bounce-Fixed: typo {bad_email} -> {fixed_email}]"
                stats["fixed_typo"] += 1
                stats["details"].append({"id": uj.id, "company": listing.company, "action": "fixed_typo", "email": fixed_email})
                recovered = True

        # 2. Try crawling company website (or email's domain if listing URL is an aggregator)
        if not recovered and not portal_redirect_only and bad_dom not in BLOCKED_DOMAINS:
            probe_urls = []
            if listing.url and not any(h in listing.url.lower() for h in _SKIP_CRAWL_HOSTS):
                probe_urls.append(listing.url)
            if bad_dom:
                probe_urls.extend([f"https://{bad_dom}", f"https://www.{bad_dom}"])
            for purl in probe_urls:
                for cand in find_emails_for_website(purl, timeout=4, allow_freemail=False, company=listing.company):
                    clow = cand.strip().lower()
                    if not clow or clow == bad_email or clow in bounced_set:
                        continue
                    ok, _ = verify_email_deliverability(db, user_id, clow, excluded_domains=excluded, check_mx=check_mx)
                    if ok:
                        uj.email_override = clow
                        uj.status = "new"
                        uj.reply_subject = ""
                        uj.notes = f"[Bounce-Fixed: replaced {bad_email} -> {clow}]"
                        stats["found_alt_email"] += 1
                        stats["details"].append({"id": uj.id, "company": listing.company, "action": "found_alt_email", "email": clow})
                        recovered = True
                        break
                if recovered:
                    break

        # 3. Fallback: convert to Manual Apply only if a real external ATS/portal URL exists
        if not recovered:
            snippet_url = _extract_apply_url_from_reply(f"{uj.reply_subject or ''} {uj.reply_snippet or ''}")
            if snippet_url and not getattr(listing, "apply_url", ""):
                listing.apply_url = snippet_url
            target_fallback_url = (getattr(listing, "apply_url", "") or listing.url or "").strip()
            if _is_real_external_form_url(listing.source, listing.url, getattr(listing, "apply_url", ""), uj.notes or ""):
                uj.email_override = ""
                listing_em = (listing.email or "").strip().lower()
                if listing_em == bad_email or listing_em in bounced_set:
                    listing.email = ""
                uj.status = "new"
                uj.notes = (
                    f"[Bounce-Analyzed] [Auto-Fill Ready: Email issue ({bad_email or 'failed reply'}) — Apply manually via link]"
                )
                stats["converted_web_apply"] += 1
                stats["details"].append({"id": uj.id, "company": listing.company, "action": "converted_web_apply", "url": target_fallback_url})
                recovered = True

        if not recovered:
            if "[Bounce-Analyzed]" not in (uj.notes or ""):
                uj.notes = ((uj.notes or "") + " [Bounce-Analyzed]").strip()
            compact_user_job_row(uj)
            stats["unrecoverable"] += 1
            stats["details"].append({"id": uj.id, "company": listing.company, "action": "unrecoverable"})

    safe_commit(db)
    return stats


_SKIP_CRAWL_HOSTS = (
    "greenhouse.io", "lever.co", "ashbyhq.com", "smartrecruiters.com",
    "myworkdayjobs.com", "linkedin.com", "indeed.com", "naukri.com",
    "remotive.com", "remoteok.com", "arbeitnow.", "jobicy.com",
    "weworkremotely.com", "himalayas.app", "workingnomads.com",
    "ycombinator.com", "news.ycombinator.com", "technopark.in", "infopark.in", "ulcyberpark.com",
    "cyberparkkerala.org", "adzuna.", "jooble.", "glassdoor.com", "wellfound.com",
    *_FORM_BUILDER_HOSTS,
)

_DIRECT_ATS_HOSTS = (
    "greenhouse.io", "lever.co", "ashbyhq.com", "smartrecruiters.com",
    "myworkdayjobs.com", "workable.com", "breezy.hr", "recruitee.com",
    "pinpointhq.com", "bamboohr.com", "dover.com", "rippling.com",
    *_FORM_BUILDER_HOSTS,
)

_NOISE_URL_HOSTS = (
    "github.com", "youtube.com", "youtu.be", "twitter.com", "x.com",
    "instagram.com", "facebook.com", "fonts.googleapis.com", "fonts.gstatic.com",
    "googletagmanager.com", "google-analytics.com", "cdn.", "cloudflare.com",
    "w3.org", "schema.org", "gravatar.com", "sentry.io", "stripe.com",
    "apple.com", "play.google.com", "apps.apple.com", "trustpilot.com",
    "products.office.com", "support.google.com", "aka.ms", "schemas.microsoft.com",
)

_AGGREGATOR_FOLLOW_HOSTS = (
    "arbeitnow.", "weworkremotely.com", "jobicy.com", "himalayas.app", "remoteok.com", "workingnomads.com",
)

_REPLY_NON_APPLY_URL_RE = re.compile(r"(unsubscribe|optout|preferences|privacy|terms|support\.google|aka\.ms|help\.)", re.I)


def _extract_apply_url_from_reply(text: str) -> str:
    """Extract a valid external career/application link from an HR auto-reply or bounce notice."""
    candidates: list[tuple[int, str]] = []
    for raw_u in re.findall(r"https?://[^\s)>'\"\\<]+", text or ""):
        clean = raw_u.rstrip(".,;:!?]>")
        if _REPLY_NON_APPLY_URL_RE.search(clean) or not _is_valid_external_url(clean, allow_ats=True):
            continue
        low = clean.lower()
        sc = 0
        if any(ats in low for ats in _DIRECT_ATS_HOSTS):
            sc += 50
        if any(kw in low for kw in ("career", "job", "apply", "hiring", "talent", "recruit", "join")):
            sc += 35
        parsed = urllib.parse.urlparse(clean)
        if parsed.path and parsed.path != "/":
            sc += 10
        if sc >= 20:
            candidates.append((sc, clean))
    if not candidates:
        return ""
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


def _is_valid_external_url(clean: str, allow_ats: bool = False) -> bool:
    if not clean or not clean.startswith(("http://", "https://")):
        return False
    low = clean.lower()
    if any(low.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".svg", ".webp", ".css", ".js", ".ico", ".woff", ".woff2", ".pdf")):
        return False
    host = (urllib.parse.urlparse(clean).netloc or "").lower()
    if not host or any(bad in host for bad in _NOISE_URL_HOSTS):
        return False
    is_ats = any(ats in host for ats in _DIRECT_ATS_HOSTS)
    if is_ats:
        return allow_ats
    if any(skip in host for skip in _SKIP_CRAWL_HOSTS):
        return False
    return True


def _extract_company_urls_from_desc(text: str, include_ats: bool = False) -> list[str]:
    urls = []
    for u in re.findall(r"https?://[^\s)>'\"\\<]+", text or ""):
        clean = u.rstrip(".,;:!?")
        if not _is_valid_external_url(clean, allow_ats=include_ats):
            continue
        if clean not in urls:
            urls.append(clean)
        if len(urls) >= 4:
            break
    return urls


def _follow_redirect_url(url: str, timeout: int = 6) -> str:
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/125.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.geturl() or url
    except Exception:
        return url


def _extract_links_from_job_html(raw_html: str, page_url: str) -> tuple[str, list[str]]:
    """Extract (external_apply_url, company_website_urls) from JSON-LD JobPosting & Apply links."""
    import lxml.html as lh

    apply_url = ""
    company_urls: list[str] = []
    base_host = (urllib.parse.urlparse(page_url).netloc or "").lower()

    # 1. JSON-LD JobPosting metadata (hiringOrganization.sameAs/url + external url)
    for m in re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', raw_html or "", re.S | re.I):
        try:
            obj = json.loads(m.strip())
        except Exception:
            continue
        nodes = obj if isinstance(obj, list) else ([obj] + list(obj.get("@graph") or []) if isinstance(obj, dict) else [])
        for node in nodes:
            if not isinstance(node, dict):
                continue
            org = node.get("hiringOrganization")
            if isinstance(org, dict):
                for k in ("sameAs", "url"):
                    val = org.get(k)
                    cand_list = val if isinstance(val, list) else ([val] if isinstance(val, str) else [])
                    for cu in cand_list:
                        cu_clean = str(cu or "").strip()
                        if _is_valid_external_url(cu_clean, allow_ats=False) and cu_clean not in company_urls:
                            company_urls.append(cu_clean)
            for k in ("url", "applyUrl", "applicationContact"):
                uval = str(node.get(k) or "").strip()
                if not apply_url and _is_valid_external_url(uval, allow_ats=True):
                    if (urllib.parse.urlparse(uval).netloc or "").lower() != base_host:
                        apply_url = uval

    # 2. Explicit Apply / Company Website links only (never random footer/sponsor links)
    try:
        doc = lh.fromstring(raw_html or "")
    except Exception:
        return apply_url, company_urls

    apply_candidates: list[tuple[int, str]] = []
    for a in doc.xpath("//a[@href]"):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "javascript:", "tel:")):
            continue
        full = urllib.parse.urljoin(page_url, href)
        txt = re.sub(r"\s+", " ", (a.text_content() or "")).strip().lower()
        attrs = " ".join(filter(None, [a.get("class"), a.get("id"), a.get("aria-label"), a.get("data-testid")])).lower()
        h_low = full.lower()
        host = (urllib.parse.urlparse(full).netloc or "").lower()
        is_same_agg = host == base_host or _root_domain(host) == _root_domain(base_host)

        if any(k in txt for k in ("company website", "visit website", "employer website", "homepage", "about company", "learn more")) and not is_same_agg:
            if _is_valid_external_url(full, allow_ats=False) and full not in company_urls:
                company_urls.append(full)
            continue

        # Logo links on ATS/job pages pointing directly to the employer root homepage
        if not is_same_agg and _is_valid_external_url(full, allow_ats=False):
            parsed_f = urllib.parse.urlparse(full)
            if (parsed_f.path or "/") in ("", "/") and a.xpath(".//img"):
                if full not in company_urls:
                    company_urls.append(full)
                continue

        score = 0
        if any(k in txt for k in ("apply for this job", "apply now", "apply on company", "apply externally", "apply")):
            score += 50
        if any(k in attrs for k in ("apply", "job-apply", "application")):
            score += 35
        if any(ats in host for ats in _DIRECT_ATS_HOSTS):
            score += 45
        if is_same_agg and any(seg in h_low for seg in ("/apply", "/go/", "/l/", "/redirect", "/outbound")):
            score += 30
        elif not is_same_agg and _is_valid_external_url(full, allow_ats=True) and ("career" in h_low or "job" in h_low or "apply" in h_low):
            score += 20
        if score >= 35:
            apply_candidates.append((score, full))

    apply_candidates.sort(key=lambda x: x[0], reverse=True)
    for _, cand_url in apply_candidates[:3]:
        resolved = _follow_redirect_url(cand_url) if _root_domain(urllib.parse.urlparse(cand_url).netloc) == _root_domain(base_host) else cand_url
        if _is_valid_external_url(resolved, allow_ats=True):
            if not apply_url:
                apply_url = resolved
            if _is_valid_external_url(resolved, allow_ats=False) and resolved not in company_urls:
                company_urls.append(resolved)
            break

    return apply_url, company_urls


def _fetch_html_simple(url: str, timeout: int = 6) -> tuple[str, str]:
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/125.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if "text/html" not in (r.headers.get("Content-Type") or "").lower():
                return "", r.geturl() or url
            return r.read().decode("utf-8", "replace")[:250000], r.geturl() or url
    except Exception:
        return "", url


def _fetch_html_playwright(url: str, timeout_ms: int = 15000) -> tuple[str, str]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return "", url
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel="chrome", headless=True)
            except Exception:
                browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                page.wait_for_timeout(1200)
                return (page.content() or "")[:250000], page.url or url
            finally:
                browser.close()
    except Exception:
        return "", url


def resolve_job_destination_url(
    listing_url: str,
    description: str = "",
    timeout: int = 6,
    use_browser_fallback: bool = False,
) -> dict:
    """Resolve an aggregator or ATS listing URL into {'apply_url': str, 'company_urls': list[str], 'inline_emails': list[str]}."""
    url = (listing_url or "").strip()
    apply_url = ""
    company_urls: list[str] = []
    inline_emails: list[str] = []

    for u in _extract_company_urls_from_desc(description or "", include_ats=True):
        host = (urllib.parse.urlparse(u).netloc or "").lower()
        if any(ats in host for ats in _DIRECT_ATS_HOSTS):
            if not apply_url:
                apply_url = u
        elif u not in company_urls:
            company_urls.append(u)

    if url:
        host = (urllib.parse.urlparse(url).netloc or "").lower()
        if any(ats in host for ats in _DIRECT_ATS_HOSTS):
            apply_url = apply_url or url
        elif not any(skip in host for skip in _SKIP_CRAWL_HOSTS):
            if not apply_url:
                apply_url = url
            if url not in company_urls:
                company_urls.append(url)

        is_agg_or_ats = any(agg in host for agg in _AGGREGATOR_FOLLOW_HOSTS) or any(
            ats in host for ats in ("greenhouse.io", "lever.co", "ashbyhq.com", "smartrecruiters.com")
        )
        is_job_portal = any(p in host for p in ("infopark.in", "technopark.in", "ulcyberpark.com", "cyberparkkerala.org", "linkedin.com"))
        fetch_target = url
        if "linkedin.com/jobs/view/" in url.lower():
            m_li = re.search(r"(\d{6,})", url)
            if m_li:
                fetch_target = f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{m_li.group(1)}"

        if is_agg_or_ats or is_job_portal:
            raw_html, final_u = _fetch_html_simple(fetch_target, timeout=timeout)
            if not raw_html and use_browser_fallback and is_agg_or_ats:
                raw_html, final_u = _fetch_html_playwright(url)
            if raw_html:
                if is_job_portal or any(ats in host for ats in ("greenhouse.io", "lever.co", "ashbyhq.com", "smartrecruiters.com")):
                    inline_emails.extend(extract_emails_from_html(raw_html, allow_freemail=is_job_portal))
                found_apply, found_comp = _extract_links_from_job_html(raw_html, final_u or url)
                if found_apply and (not apply_url or any(agg in apply_url.lower() for agg in _AGGREGATOR_FOLLOW_HOSTS)):
                    apply_url = found_apply
                for cu in found_comp:
                    if cu not in company_urls:
                        company_urls.append(cu)

    return {"apply_url": apply_url, "company_urls": company_urls[:4], "inline_emails": inline_emails[:5]}


def _extract_company_urls_from_aggregator(page_url: str, timeout: int = 5) -> list[str]:
    """Fetch a single aggregator job page to find the employer's external Apply/Website URL."""
    res = resolve_job_destination_url(page_url, "", timeout=timeout)
    out = list(res["company_urls"])
    if res["apply_url"] and _is_valid_external_url(res["apply_url"], allow_ats=False) and res["apply_url"] not in out:
        out.insert(0, res["apply_url"])
    return out


def probe_hr_email_data(
    primary_url: str,
    listing_url: str,
    description: str,
    company: str = "",
    use_browser_fallback: bool = True,
) -> dict:
    """Thread-safe pure-network probe returning candidate emails and resolved URLs without touching a DB session."""
    desc_emails = extract_emails_from_html(description or "", allow_freemail=True)
    primary = (primary_url or listing_url or "").strip()
    resolved = resolve_job_destination_url(primary, description or "", use_browser_fallback=use_browser_fallback)
    if (not resolved["company_urls"] and not resolved["inline_emails"]) and listing_url and listing_url != primary:
        resolved_orig = resolve_job_destination_url(listing_url, description or "", use_browser_fallback=use_browser_fallback)
        if resolved_orig["apply_url"] and not resolved["apply_url"]:
            resolved["apply_url"] = resolved_orig["apply_url"]
        for cu in resolved_orig["company_urls"]:
            if cu not in resolved["company_urls"]:
                resolved["company_urls"].append(cu)
        for ie in resolved_orig["inline_emails"]:
            if ie not in resolved["inline_emails"]:
                resolved["inline_emails"].append(ie)

    probe_urls = list(resolved["company_urls"])
    site_emails: list[str] = []
    for purl in probe_urls[:3]:
        site_emails.extend(find_emails_for_website(purl, allow_freemail=False, company=company, allow_company_freemail=True))
    return {
        "desc_emails": desc_emails,
        "inline_emails": resolved.get("inline_emails") or [],
        "site_emails": site_emails,
        "apply_url": resolved.get("apply_url") or "",
        "had_probe_urls": bool(probe_urls),
    }


def apply_probe_result_to_job(
    db: Session,
    user_id: int,
    uj: UserJob,
    listing: JobListing,
    probe: dict,
    excluded_domains: list[str] | None = None,
    check_mx: bool = True,
    mark_attempted: bool = False,
) -> str:
    """Validate probe candidates on the main DB session and update JobListing / UserJob."""
    if probe.get("apply_url") and not getattr(listing, "apply_url", ""):
        listing.apply_url = probe["apply_url"]

    all_cands = list(probe.get("desc_emails") or []) + list(probe.get("inline_emails") or []) + list(probe.get("site_emails") or [])
    for cand in all_cands:
        ok, _ = verify_email_deliverability(
            db, user_id, cand, excluded_domains=excluded_domains or [], check_mx=check_mx, allow_freemail=True
        )
        if ok:
            uj.email_override = cand
            if not listing.email:
                listing.email = cand
            safe_commit(db)
            return cand

    if mark_attempted and "[Email-Probe:" not in (uj.notes or ""):
        tag = "[Email-Probe: none]" if probe.get("had_probe_urls") else "[Email-Probe: ats-portal]"
        uj.notes = ((uj.notes or "") + f" {tag}").strip()
        safe_commit(db)
    elif probe.get("apply_url"):
        safe_commit(db)
    return ""


def discover_and_assign_hr_email(
    db: Session,
    user_id: int,
    uj: UserJob,
    listing: JobListing,
    excluded_domains: list[str] | None = None,
    check_mx: bool = True,
    mark_attempted: bool = False,
    use_browser_fallback: bool = True,
) -> str:
    """Resolve external Apply/company links, decode obfuscated emails, and crawl company pages for HR emails."""
    desc_emails = extract_emails_from_html(listing.description or "", allow_freemail=True)
    for cand in desc_emails:
        ok, _ = verify_email_deliverability(
            db, user_id, cand, excluded_domains=excluded_domains or [], check_mx=check_mx, allow_freemail=True
        )
        if ok:
            uj.email_override = cand
            if not listing.email:
                listing.email = cand
            safe_commit(db)
            return cand
    probe = probe_hr_email_data(
        (getattr(listing, "apply_url", "") or listing.url or "").strip(),
        listing.url or "",
        listing.description or "",
        company=listing.company or "",
        use_browser_fallback=use_browser_fallback,
    )
    return apply_probe_result_to_job(
        db,
        user_id,
        uj,
        listing,
        probe,
        excluded_domains=excluded_domains,
        check_mx=check_mx,
        mark_attempted=mark_attempted,
    )


# ----------------------------------------------------------------- timezone radar
_TZ_INFO_MAP = {
    "india": ("Asia/Kolkata", 5.5, "India (IST)", (5, 6), "Sat–Sun Wknd"),
    "uae": ("Asia/Dubai", 4.0, "UAE (Dubai)", (5, 6), "Sat–Sun Wknd"),
    "saudi": ("Asia/Riyadh", 3.0, "GCC (Saudi/Qatar/Kuwait)", (4, 5), "Sun–Thu · Fri–Sat Wknd"),
    "oman": ("Asia/Muscat", 4.0, "Oman (Muscat)", (4, 5), "Sun–Thu · Fri–Sat Wknd"),
    "switzerland": ("Europe/Zurich", 1.0, "Europe (CET)", (5, 6), "Sat–Sun Wknd"),
    "uk": ("Europe/London", 0.0, "UK (London)", (5, 6), "Sat–Sun Wknd"),
    "us": ("America/New_York", -5.0, "US (EST)", (5, 6), "Sat–Sun Wknd"),
    "singapore": ("Asia/Singapore", 8.0, "Singapore (SGT)", (5, 6), "Sat–Sun Wknd"),
    "australia": ("Australia/Sydney", 10.0, "Australia (AEST)", (5, 6), "Sat–Sun Wknd"),
    "remote": ("UTC", 0.0, "Remote (UTC)", (5, 6), "Sat–Sun Wknd"),
}

_ENTERPRISE_FIVE_DAY_SOURCES = {"workday", "greenhouse", "lever", "ashby", "smartrecruiters"}
_SATURDAY_FRIENDLY_SOURCES = {"infopark", "technopark", "cyberpark"}


def classify_company_workweek(
    source: str = "",
    company: str = "",
    location: str = "",
    description: str = "",
    override: str = "auto",
) -> str:
    """Classify a company/job as strict 'five_day' or 'weekend_ok' (6-day / Saturday-working)."""
    ov = (override or "auto").strip().lower()
    if ov in ("five_day", "weekend_ok"):
        return ov
    low_desc = f"{company or ''} {description or ''}".lower()
    if any(k in low_desc for k in (
        "5 days working", "5-day work", "five days a week", "monday to friday", "monday - friday", "mon-fri", "mon to fri",
        "saturdays & sundays off", "weekends off",
    )):
        return "five_day"
    if any(k in low_desc for k in (
        "6 days working", "6-day work", "six days a week", "monday to saturday", "monday - saturday", "mon-sat",
        "saturday working", "saturdays working", "alternate saturday", "working on saturday", "weekend shift", "rotational off",
    )):
        return "weekend_ok"
    src = (source or "").strip().lower()
    if src in _ENTERPRISE_FIVE_DAY_SOURCES:
        return "five_day"
    if src in _SATURDAY_FRIENDLY_SOURCES:
        return "weekend_ok"
    return "five_day"


_TZ_OBJ_CACHE: dict[str, object] = {}


def _get_tz_obj(iana_name: str, offset_hrs: float):
    tz = _TZ_OBJ_CACHE.get(iana_name)
    if tz is not None:
        return tz
    if ZoneInfo is not None:
        try:
            tz = ZoneInfo(iana_name)
        except Exception:
            tz = None
    if tz is None:
        tz = timezone(timedelta(hours=offset_hrs), name=iana_name)
    _TZ_OBJ_CACHE[iana_name] = tz
    return tz


def _resolve_tz(location_str: str):
    low = (location_str or "").lower()
    key = "remote"
    if any(k in low for k in ("india", "kochi", "infopark", "trivandrum", "technopark", "kozhikode", "calicut", "cyberpark", "bengaluru", "bangalore", "chennai", "hyderabad", "pune", "mumbai", "delhi")):
        key = "india"
    elif any(k in low for k in ("uae", "dubai", "emirates", "abu dhabi", "sharjah", "ajman")):
        key = "uae"
    elif any(k in low for k in ("oman", "muscat")):
        key = "oman"
    elif any(k in low for k in ("saudi", "ksa", "riyadh", "jeddah", "dammam", "qatar", "doha", "bahrain", "manama", "kuwait")):
        key = "saudi"
    elif any(k in low for k in ("switzerland", "zurich", "geneva", "germany", "berlin", "munich", "austria", "belgium", "netherlands", "france", "europe")):
        key = "switzerland"
    elif any(k in low for k in ("united kingdom", "uk", "london", "manchester", "ireland")):
        key = "uk"
    elif any(k in low for k in ("united states", "usa", "canada", "austin", "new york", "san francisco")):
        key = "us"
    elif "singapore" in low:
        key = "singapore"
    elif any(k in low for k in ("australia", "sydney", "melbourne")):
        key = "australia"

    iana_name, offset_hrs, label, weekend_days, workweek_rule = _TZ_INFO_MAP[key]
    return key, _get_tz_obj(iana_name, offset_hrs), label, weekend_days, workweek_rule


def get_region_schedule_info(
    location_str: str,
    *,
    source: str = "",
    company: str = "",
    description: str = "",
    workweek_override: str = "auto",
    weekend_policy: str = "smart",
    now_utc: datetime | None = None,
) -> dict:
    key, tz, label, weekend_days, workweek_rule = _resolve_tz(location_str)
    local_dt = now_utc.astimezone(tz) if now_utc is not None else datetime.now(tz)
    wd = local_dt.weekday()  # Mon=0 .. Fri=4, Sat=5, Sun=6
    hr = local_dt.hour + local_dt.minute / 60.0
    policy = (weekend_policy or "smart").strip().lower()
    if policy not in ("smart", "pause_all", "allow_all"):
        policy = "smart"

    workweek_type = classify_company_workweek(
        source=source, company=company, location=location_str, description=description, override=workweek_override
    )
    in_hr_hours = 8.0 <= hr <= 18.0
    in_morning_hours = 8.5 <= hr <= 13.0
    is_workweek_weekend = wd in weekend_days
    is_saturday_open = (wd == 5) and in_hr_hours  # 6-day / Saturday-working office hours

    is_morning = (not is_workweek_weekend) and in_morning_hours
    is_business = (not is_workweek_weekend) and in_hr_hours

    if is_morning:
        window, badge, weight, eligible = "morning", "Morning Prime", 100, True
    elif is_business:
        window, badge, weight, eligible = "business", "Business Hours", 50, True
    elif is_workweek_weekend:
        if policy == "smart" and workweek_type == "weekend_ok" and is_saturday_open:
            window, badge, weight, eligible = "saturday_open", "Sat · 6-Day Open", 40, True
        elif policy == "allow_all":
            window = "saturday_open" if is_saturday_open else "weekend"
            badge = "Sat · Override" if is_saturday_open else ("Weekend · Fri–Sat" if weekend_days == (4, 5) else "Weekend · Override")
            weight = 35 if is_saturday_open else 10
            eligible = True
        else:
            window = "weekend"
            if weekend_days == (4, 5):
                badge = "Weekend · Fri–Sat"
            elif is_saturday_open:
                badge = "Sat · 5-Day Paused"
            else:
                badge = "Weekend · Sat–Sun"
            weight, eligible = 0, False
    else:
        window = "night"
        badge = "After Hours"
        if policy == "allow_all":
            weight, eligible = 20, True
        else:
            weight, eligible = 10, False

    return {
        "hub": key,
        "label": label,
        "local_time": local_dt.strftime("%I:%M %p"),
        "window": window,
        "badge": badge,
        "is_morning": is_morning,
        "is_business": is_business,
        "is_weekend": is_workweek_weekend,
        "sat_open": is_saturday_open,
        "workweek_type": workweek_type,
        "workweek_rule": workweek_rule,
        "autopilot_eligible": eligible,
        "weight": weight,
    }


def get_radar_hubs(now_utc: datetime | None = None) -> list[dict]:
    hubs = [
        ("India", "Bengaluru, India"),
        ("UAE / Dubai", "Dubai, UAE"),
        ("Saudi / Qatar / Kuwait", "Riyadh, Saudi Arabia"),
        ("Oman (Muscat)", "Muscat, Oman"),
        ("Europe (CET)", "Zurich, Switzerland"),
        ("UK (London)", "London, United Kingdom"),
        ("Singapore", "Singapore"),
        ("US (EST)", "New York, United States"),
    ]
    out = []
    for title, loc in hubs:
        # For radar summary, reflect Sat 6-Day HR window when local Saturday is inside 8am-6pm
        info = get_region_schedule_info(loc, source="infopark", weekend_policy="smart", now_utc=now_utc)
        info["title"] = title
        out.append(info)
    return out


# ----------------------------------------------------------------- SMTP & IMAP
def _smtp_connect_and_login(profile: UserProfile, secrets_dict: dict):
    user = (profile.smtp_user or profile.contact_email or "").strip()
    pwd = (secrets_dict.get("smtp_password") or "").replace(" ", "").strip()
    if not (user and pwd):
        raise RuntimeError("SMTP not configured: save your Email & App Password in Settings & Keys.")
    host = (profile.smtp_host or "smtp.gmail.com").strip()
    port = int(profile.smtp_port or 465)
    try:
        if port == 587:
            s = smtplib.SMTP(host, port, timeout=25)
            s.starttls(context=ssl.create_default_context())
        else:
            s = smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=25)
        s.login(user, pwd)
        return s, user
    except smtplib.SMTPAuthenticationError as e:
        raise RuntimeError("SMTP authentication rejected (535). Use a Gmail App Password or valid SMTP credentials.") from e
    except Exception as e:
        raise RuntimeError(
            f"SMTP connection failed ({host}:{port}): {e}. "
            "If hosted on cloud/serverless platforms (like Vercel), outbound SMTP ports 465/587 are blocked — use 1-Click Connect Gmail, or a Brevo/Resend API key in Settings & Keys."
        ) from e


def _parse_gmail_oauth_dict(raw) -> dict:
    if isinstance(raw, dict):
        data = dict(raw)
    elif isinstance(raw, str) and raw.strip():
        try:
            data = json.loads(raw)
        except Exception:
            return {}
    else:
        return {}
    if not isinstance(data, dict):
        return {}
    if not (data.get("refresh_token") or data.get("access_token")):
        return {}
    return data


def has_gmail_oauth_credentials(secrets_dict: dict | None) -> bool:
    tok = _parse_gmail_oauth_dict((secrets_dict or {}).get("gmail_oauth_json"))
    return bool((tok.get("refresh_token") or "").strip() or (tok.get("access_token") or "").strip())


def has_inbox_monitoring_configured(profile: UserProfile | None, secrets_dict: dict | None) -> bool:
    if has_gmail_oauth_credentials(secrets_dict):
        return True
    if not profile or not secrets_dict:
        return False
    return bool((profile.smtp_user or profile.contact_email or "").strip() and (secrets_dict.get("smtp_password") or "").strip())


def _refresh_gmail_access_token(refresh_token: str) -> dict:
    if not (GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET):
        raise RuntimeError("Google OAuth is not configured on this server (missing GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET).")
    form_data = urllib.parse.urlencode({
        "client_id": GOOGLE_CLIENT_ID,
        "client_secret": GOOGLE_CLIENT_SECRET,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://oauth2.googleapis.com/token",
        data=form_data,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json", "User-Agent": "PingHR/2.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            res = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as he:
        err_txt = he.read().decode("utf-8", "replace")
        if "invalid_grant" in err_txt.lower():
            raise RuntimeError("Gmail authorization expired or was revoked. Click 'Connect Gmail' again to reconnect.") from he
        raise RuntimeError(f"Google OAuth refresh failed (HTTP {he.code}): {err_txt[:200]}") from he
    if not res.get("access_token"):
        raise RuntimeError("Google OAuth token refresh response missing access_token.")
    return res


def _ensure_gmail_oauth_access_token(
    db: Session | None,
    user_id: int | None,
    secrets_dict: dict,
    force_refresh: bool = False,
) -> tuple[str, dict]:
    tok = _parse_gmail_oauth_dict(secrets_dict.get("gmail_oauth_json"))
    if not tok:
        raise RuntimeError("Gmail is not connected yet. Click 'Connect Gmail' in Onboarding or Settings.")
    now_ts = time.time()
    access_token = (tok.get("access_token") or "").strip()
    expires_at = float(tok.get("expires_at") or 0)
    if access_token and not force_refresh and (now_ts + 90) < expires_at:
        return access_token, tok
    refresh_token = (tok.get("refresh_token") or "").strip()
    if not refresh_token:
        if access_token and not force_refresh:
            return access_token, tok
        raise RuntimeError("Gmail refresh token missing. Click 'Connect Gmail' to re-authorize.")
    refreshed = _refresh_gmail_access_token(refresh_token)
    tok["access_token"] = refreshed["access_token"]
    tok["expires_at"] = now_ts + int(refreshed.get("expires_in", 3600))
    if refreshed.get("scope"):
        tok["scope"] = refreshed["scope"]
    tok_json = json.dumps(tok)
    secrets_dict["gmail_oauth_json"] = tok_json
    if db is not None and user_id is not None:
        sec_row = db.query(UserSecrets).filter(UserSecrets.user_id == user_id).first()
        if sec_row is not None:
            sec_row.gmail_oauth_json_enc = encrypt_secret(tok_json)
            safe_commit(db)
    return tok["access_token"], tok


def _gmail_api_http(access_token: str, path: str, payload: dict | None = None, method: str = "GET") -> dict:
    url = f"https://gmail.googleapis.com/gmail/v1/users/me/{path.lstrip('/')}"
    return _https_email_request(url, {"Authorization": f"Bearer {access_token}"}, payload=payload, method=method)


def _gmail_api_request(
    db: Session | None,
    user_id: int | None,
    secrets_dict: dict,
    path: str,
    payload: dict | None = None,
    method: str = "GET",
) -> dict:
    token, _ = _ensure_gmail_oauth_access_token(db, user_id, secrets_dict)
    try:
        return _gmail_api_http(token, path, payload=payload, method=method)
    except RuntimeError as exc:
        if "HTTP 401" in str(exc):
            token, _ = _ensure_gmail_oauth_access_token(db, user_id, secrets_dict, force_refresh=True)
            return _gmail_api_http(token, path, payload=payload, method=method)
        raise


def _resolve_email_transport(profile: UserProfile, secrets_dict: dict) -> str:
    pref = (getattr(profile, "email_provider", "auto") or "auto").strip().lower()
    has_oauth = has_gmail_oauth_credentials(secrets_dict)
    has_bridge = bool((secrets_dict.get("gmail_bridge_url") or "").strip())
    has_brevo = bool((secrets_dict.get("brevo_api_key") or "").strip())
    has_resend = bool((secrets_dict.get("resend_api_key") or "").strip())
    has_smtp = bool((profile.smtp_user or profile.contact_email) and (secrets_dict.get("smtp_password") or "").strip())
    if pref in ("gmail_oauth", "gmail_bridge", "brevo", "resend", "smtp"):
        return pref
    if has_oauth:
        return "gmail_oauth"
    if has_bridge:
        return "gmail_bridge"
    if has_brevo:
        return "brevo"
    if has_resend:
        return "resend"
    if has_smtp:
        return "smtp"
    return "smtp"


def has_email_delivery_configured(profile: UserProfile, secrets_dict: dict) -> bool:
    if has_gmail_oauth_credentials(secrets_dict):
        return True
    if (secrets_dict.get("gmail_bridge_url") or "").strip():
        return True
    sender = (profile.smtp_user or profile.contact_email or "").strip()
    if not sender:
        return False
    return bool(
        (secrets_dict.get("brevo_api_key") or "").strip()
        or (secrets_dict.get("resend_api_key") or "").strip()
        or (secrets_dict.get("smtp_password") or "").strip()
    )


def _https_email_request(url: str, headers: dict, payload: dict | None = None, method: str = "POST") -> dict:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=body,
        method=method,
        headers={
            "User-Agent": "PingHR/2.0",
            "Accept": "application/json",
            **({"Content-Type": "application/json"} if payload is not None else {}),
            **headers,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            raw = r.read().decode("utf-8", "replace")
            if not raw.strip():
                return {}
            try:
                return json.loads(raw)
            except json.JSONDecodeError as je:
                snippet = raw.lstrip()[:120].lower()
                if "script.google.com" in url and (snippet.startswith("<") or "accounts.google.com" in snippet):
                    raise RuntimeError(
                        "Google Apps Script returned an HTML login/error page instead of JSON. "
                        "Redeploy the Web App with 'Execute as: Me' and 'Who has access: Anyone'."
                    ) from je
                raise RuntimeError(f"Email API returned invalid JSON: {raw[:180]}") from je
    except urllib.error.HTTPError as he:
        err_txt = he.read().decode("utf-8", "replace")
        raise RuntimeError(f"Email API HTTP {he.code}: {err_txt[:240]}") from he


def test_user_smtp(profile: UserProfile, secrets_dict: dict, db: Session | None = None, user_id: int | None = None) -> dict:
    transport = _resolve_email_transport(profile, secrets_dict)
    sender = (profile.smtp_user or profile.contact_email or "").strip()
    if transport == "gmail_oauth":
        prof_res = _gmail_api_request(db, user_id, secrets_dict, "profile", method="GET")
        return {
            "provider": "gmail_oauth",
            "user": prof_res.get("emailAddress") or sender or "Connected Gmail",
            "host": "Gmail OAuth HTTPS API (Free)",
        }
    if transport == "gmail_bridge":
        bridge_url = (secrets_dict.get("gmail_bridge_url") or "").strip()
        if not bridge_url.startswith("https://"):
            raise RuntimeError("Enter a valid Google Apps Script Web App URL (https://script.google.com/...) in Settings & Keys.")
        res = _https_email_request(bridge_url, {}, payload={"action": "ping"})
        if not res.get("ok"):
            raise RuntimeError(f"Gmail Apps Script returned error: {res}")
        return {"provider": "gmail_bridge", "user": res.get("email") or sender or "Gmail Apps Script", "host": "Google Apps Script HTTPS (Free)"}
    if transport == "brevo":
        key = (secrets_dict.get("brevo_api_key") or "").strip()
        if not (sender and key):
            raise RuntimeError("Enter your Sender Email and Brevo API Key in Settings & Keys first.")
        acct = _https_email_request("https://api.brevo.com/v3/account", {"api-key": key}, method="GET")
        return {"provider": "brevo", "user": sender, "host": f"Brevo HTTPS API ({acct.get('email') or 'verified'})"}
    if transport == "resend":
        key = (secrets_dict.get("resend_api_key") or "").strip()
        if not (sender and key):
            raise RuntimeError("Enter your Sender Email and Resend API Key in Settings & Keys first.")
        _https_email_request("https://api.resend.com/domains", {"Authorization": f"Bearer {key}"}, method="GET")
        return {"provider": "resend", "user": sender, "host": "Resend HTTPS API"}
    s, user = _smtp_connect_and_login(profile, secrets_dict)
    try:
        s.noop()
    finally:
        try:
            s.quit()
        except Exception:
            pass
    return {"provider": "smtp", "user": user, "host": profile.smtp_host or "smtp.gmail.com"}


def _record_sent_hash(
    db: Session,
    user_id: int,
    subject: str,
    body: str,
    seen_hashes: set[str] | None = None,
    commit: bool = True,
):
    norm_body = re.sub(r"\s+", " ", (body or "").strip().lower())
    for hv in (
        hashlib.sha256(norm_body.encode("utf-8")).hexdigest()[:20],
        hashlib.sha256((subject or "").strip().lower().encode("utf-8")).hexdigest()[:16],
    ):
        if seen_hashes is not None:
            if hv in seen_hashes:
                continue
            seen_hashes.add(hv)
            db.add(SentHash(user_id=user_id, hash_val=hv))
        elif not db.query(SentHash).filter(SentHash.user_id == user_id, SentHash.hash_val == hv).first():
            db.add(SentHash(user_id=user_id, hash_val=hv))
    if commit:
        safe_commit(db)


def applied_today_count(db: Session, user_id: int) -> int:
    today_start = datetime.combine(date.today(), datetime.min.time())
    return (
        db.query(UserJob)
        .filter(
            UserJob.user_id == user_id,
            UserJob.status.in_(["applied", "interview", "offer", "rejected"]),
            UserJob.applied_at >= today_start,
        )
        .count()
    )


def follow_ups_today_count(db: Session, user_id: int) -> int:
    today_start = datetime.combine(date.today(), datetime.min.time())
    return (
        db.query(UserJob)
        .filter(
            UserJob.user_id == user_id,
            UserJob.follow_up_at >= today_start,
        )
        .count()
    )


def _get_resume_attachment(profile: UserProfile) -> tuple[bytes, str, str]:
    """Return (bytes, filename, ext) from disk or DB resume_blob fallback."""
    filename = (profile.resume_filename or "").strip()
    rpath = Path(profile.resume_path) if profile.resume_path else None
    if rpath and rpath.exists():
        raw = rpath.read_bytes()
        name = filename or rpath.name
        return raw, name, Path(name).suffix.lstrip(".").lower()
    blob = getattr(profile, "resume_blob", None)
    if blob:
        raw = unpack_resume_blob(blob)
        if raw:
            name = filename or "resume.pdf"
            return raw, name, Path(name).suffix.lstrip(".").lower()
    if (profile.resume_text or "").strip():
        name = filename or "resume.txt"
        return profile.resume_text.encode("utf-8"), name, "txt"
    raise RuntimeError("No resume file uploaded. Upload your resume in Profile & Resume first.")


def _mime_for_ext(ext: str) -> str:
    return {
        "pdf": "application/pdf",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "tex": "application/x-tex",
        "txt": "text/plain",
        "md": "text/markdown",
    }.get((ext or "").lower().lstrip("."), "application/octet-stream")


def resolve_job_resume_attachment(
    profile: UserProfile,
    uj: UserJob | None = None,
    listing: JobListing | None = None,
) -> tuple[bytes, str, str, str]:
    """Return `(bytes, filename, ext, tailor_note)` — dynamically tailored PDF if enabled & ATS-valid, else original file."""
    if getattr(profile, "tailor_resume_per_job", True) and uj is not None and listing is not None:
        try:
            from backend.services.resume_builder import build_tailored_resume_for_job
            matched = json.loads(uj.matched_skills_json or "[]")
            t_res = build_tailored_resume_for_job(
                profile,
                job_title=listing.title,
                company=listing.company,
                job_description=listing.description,
                matched_skills=matched,
                require_ats_gate=True,
            )
            if t_res.get("used_tailored") and t_res.get("pdf_bytes"):
                return t_res["pdf_bytes"], t_res["filename"], "pdf", t_res.get("note", "")
        except Exception:
            pass
    raw, name, ext = _get_resume_attachment(profile)
    return raw, name, ext, ""


def _build_email_message(
    sender_name: str,
    sender_email: str,
    recipient: str,
    final_subj: str,
    outgoing_body: str,
    attachments: list[tuple[bytes, str, str]],
    clean_ref: str = "",
    in_reply_to: str = "",
) -> tuple[EmailMessage, str]:
    msg = EmailMessage()
    msg_id = make_msgid()
    msg["Message-ID"] = msg_id
    msg["From"] = f"{sender_name or 'Applicant'} <{sender_email}>" if sender_email else (sender_name or "Applicant")
    msg["To"] = recipient.strip()
    msg["Subject"] = final_subj
    if clean_ref:
        msg["X-PingHR-Job"] = clean_ref
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(outgoing_body)
    for raw, fn, fext in attachments:
        maintype, subtype = _mime_for_ext(fext).split("/", 1)
        msg.add_attachment(raw, maintype=maintype, subtype=subtype, filename=fn)
    return msg, msg_id


def send_user_email(
    db: Session,
    user_id: int,
    profile: UserProfile,
    secrets_dict: dict,
    recipient: str,
    job_title: str,
    letter: str,
    subject: str | None = None,
    smtp_conn: tuple | None = None,
    in_reply_to: str = "",
    attach_resume: bool = True,
    extra_attachments: list[tuple[bytes, str, str]] | None = None,
    resume_override: tuple[bytes, str, str] | None = None,
    job_ref: str = "",
) -> str:
    resume_bytes, attach_name, ext = (
        resume_override
        if (attach_resume and resume_override and resume_override[0])
        else (_get_resume_attachment(profile) if attach_resume else (b"", "", ""))
    )
    attachments: list[tuple[bytes, str, str]] = []
    if attach_resume and resume_bytes and attach_name:
        attachments.append((resume_bytes, attach_name, ext))
    for item in (extra_attachments or []):
        if item and item[0] and item[1]:
            attachments.append(item)

    final_subj = (subject or f"Application for {job_title} — {profile.full_name}").strip()
    clean_ref = (job_ref or "").strip()
    outgoing_body = letter or ""
    if clean_ref and f"Ref: {clean_ref}" not in outgoing_body and f"Ref: #{clean_ref}" not in outgoing_body:
        outgoing_body = outgoing_body.rstrip() + f"\n\nRef: #{clean_ref}"
    sender_email = (profile.smtp_user or profile.contact_email or "").strip()
    sender_name = (profile.full_name or "Applicant").strip()
    transport = _resolve_email_transport(profile, secrets_dict)

    if transport == "gmail_oauth":
        _, tok = _ensure_gmail_oauth_access_token(db, user_id, secrets_dict)
        from_email = (tok.get("email") or sender_email).strip()
        msg, msg_id = _build_email_message(
            sender_name, from_email, recipient, final_subj, outgoing_body, attachments,
            clean_ref=clean_ref, in_reply_to=in_reply_to,
        )
        raw_b64 = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
        _gmail_api_request(db, user_id, secrets_dict, "messages/send", payload={"raw": raw_b64}, method="POST")
        _record_sent_hash(db, user_id, final_subj, letter)
        return msg_id

    if transport == "gmail_bridge":
        bridge_url = (secrets_dict.get("gmail_bridge_url") or "").strip()
        if not bridge_url.startswith("https://"):
            raise RuntimeError("Gmail Apps Script URL missing or invalid. Save it in Settings & Keys first.")
        payload_data = {
            "action": "send",
            "to": recipient.strip(),
            "subject": final_subj,
            "body": outgoing_body,
            "sender_name": sender_name,
        }
        if attachments:
            first_bytes, first_name, first_ext = attachments[0]
            payload_data.update({
                "attachment_name": first_name,
                "attachment_mime": _mime_for_ext(first_ext),
                "attachment_b64": base64.b64encode(first_bytes).decode("ascii"),
                "attachments": [
                    {
                        "name": fn,
                        "mime": _mime_for_ext(fext),
                        "content_b64": base64.b64encode(raw).decode("ascii"),
                    }
                    for raw, fn, fext in attachments
                ],
            })
        res = _https_email_request(bridge_url, {}, payload=payload_data)
        if not res.get("ok"):
            raise RuntimeError(f"Gmail Apps Script error: {res}")
        _record_sent_hash(db, user_id, final_subj, letter)
        return make_msgid()

    if transport == "brevo":
        key = (secrets_dict.get("brevo_api_key") or "").strip()
        if not (sender_email and key):
            raise RuntimeError("Brevo not configured: save your Sender Email & Brevo API Key in Settings & Keys.")
        b_payload = {
            "sender": {"name": sender_name, "email": sender_email},
            "to": [{"email": recipient.strip()}],
            "replyTo": {"email": sender_email, "name": sender_name},
            "subject": final_subj,
            "textContent": outgoing_body,
        }
        if attachments:
            b_payload["attachment"] = [
                {"name": fn, "content": base64.b64encode(raw).decode("ascii")}
                for raw, fn, _ in attachments
            ]
        res = _https_email_request("https://api.brevo.com/v3/smtp/email", {"api-key": key}, payload=b_payload)
        _record_sent_hash(db, user_id, final_subj, letter)
        return str(res.get("messageId") or make_msgid())

    if transport == "resend":
        key = (secrets_dict.get("resend_api_key") or "").strip()
        if not (sender_email and key):
            raise RuntimeError("Resend not configured: save your Sender Email & Resend API Key in Settings & Keys.")
        r_payload = {
            "from": f"{sender_name} <{sender_email}>",
            "to": [recipient.strip()],
            "reply_to": sender_email,
            "subject": final_subj,
            "text": outgoing_body,
        }
        if attachments:
            r_payload["attachments"] = [
                {"filename": fn, "content": base64.b64encode(raw).decode("ascii")}
                for raw, fn, _ in attachments
            ]
        res = _https_email_request("https://api.resend.com/emails", {"Authorization": f"Bearer {key}"}, payload=r_payload)
        _record_sent_hash(db, user_id, final_subj, letter)
        return str(res.get("id") or make_msgid())

    own_conn = smtp_conn is None
    s, smtp_user = _smtp_connect_and_login(profile, secrets_dict) if own_conn else smtp_conn
    try:
        msg, msg_id = _build_email_message(
            profile.full_name or "Applicant",
            smtp_user,
            recipient,
            final_subj,
            outgoing_body,
            attachments,
            clean_ref=clean_ref,
            in_reply_to=in_reply_to,
        )
        s.send_message(msg)
        _record_sent_hash(db, user_id, final_subj, letter)
        return msg_id
    finally:
        if own_conn:
            try:
                s.quit()
            except Exception:
                pass


def apply_user_jobs_batch(
    db: Session,
    user_id: int,
    profile: UserProfile,
    secrets_dict: dict,
    user_job_ids: list[int],
    ignore_limit: bool = False,
    delay_range: tuple[int, int] | None = None,
    dedupe_domain: bool = True,
    verify_mx: bool = True,
    refresh_content: bool = True,
    max_per_day_override: int | None = None,
    allow_ai: bool = True,
) -> dict:
    excluded_domains = json.loads(profile.excluded_domains_json or "[]")
    gh = json.loads(profile.github_cache_json or "{}")
    sent_hashes = {r[0] for r in db.query(SentHash.hash_val).filter(SentHash.user_id == user_id).all()}

    # Pre-check email credentials (Gmail OAuth / Brevo / Resend HTTPS / Apps Script / SMTP) and resume existence before looping
    if not has_email_delivery_configured(profile, secrets_dict):
        raise RuntimeError("Email sending not configured: connect Gmail (1-click) or save a Brevo/Resend API Key or App Password in Settings & Keys.")
    _get_resume_attachment(profile)

    if dedupe_domain:
        maybe_sync_user_sent_mail(db, user_id, profile, secrets_dict, min_interval_sec=45)

    applied_records = _load_applied_records(db, user_id, days=15, sent_days=180, include_synced_user_jobs=True)

    max_per_day = max_per_day_override if max_per_day_override is not None else (profile.max_per_day or 25)
    sent, skipped, errors = [], [], []
    smtp_conn = None
    transport = _resolve_email_transport(profile, secrets_dict)
    try:
        for idx, ujid in enumerate(user_job_ids):
            row = (
                db.query(UserJob, JobListing)
                .join(JobListing, UserJob.job_id == JobListing.id)
                .filter(UserJob.id == ujid, UserJob.user_id == user_id)
                .first()
            )
            if not row:
                skipped.append({"id": ujid, "reason": "not found"})
                continue
            uj, listing = row
            if uj.status == "applied":
                skipped.append({"id": ujid, "reason": "already applied"})
                continue
            if uj.status == "bounced":
                skipped.append({"id": ujid, "reason": "quarantined bounce"})
                continue
            email_addr = (uj.email_override or listing.email or "").strip()
            if not email_addr:
                skipped.append({"id": ujid, "reason": "no HR email (apply via URL)"})
                continue
            dup_match = _match_applied_record(listing, uj.email_override or "", applied_records) if dedupe_domain else None
            if dup_match:
                uj.status = "skip"
                if dup_match["reason"] in ("exact_job_id", "exact_url"):
                    reason_txt = "already applied to this exact Job ID"
                elif dup_match["reason"] == "cross_source_repost":
                    reason_txt = "already applied to this role/company on another board within 15 days"
                else:
                    reason_txt = f"already applied to this role/company (prior opening) via {email_addr}"
                uj.notes = ((uj.notes or "") + f" [Auto-Skipped: {reason_txt}]").strip()
                compact_user_job_row(uj)
                safe_commit(db)
                skipped.append({"id": ujid, "reason": reason_txt})
                continue
            ok_mx, mx_reason = verify_email_deliverability(db, user_id, email_addr, excluded_domains=excluded_domains, check_mx=verify_mx)
            if not ok_mx:
                uj.status = "bounced"
                uj.notes = ((uj.notes or "") + f" [MX-Guard: {mx_reason}]").strip()
                compact_user_job_row(uj)
                safe_commit(db)
                skipped.append({"id": ujid, "reason": f"MX-Guard: {mx_reason}"})
                continue
            if not ignore_limit and applied_today_count(db, user_id) >= max_per_day:
                errors.append({"id": ujid, "error": f"Daily limit reached ({max_per_day}/day)."})
                break
            if transport == "smtp" and smtp_conn is None:
                try:
                    smtp_conn = _smtp_connect_and_login(profile, secrets_dict)
                except Exception as e:
                    errors.append({"id": ujid, "error": str(e)})
                    break

            matched = json.loads(uj.matched_skills_json or "[]")
            if refresh_content or not uj.cover_letter:
                letter, subj, fit_reason = generate_cover_letter(
                    profile, secrets_dict,
                    {"id": uj.id, "title": listing.title, "company": listing.company, "location": listing.location, "description": listing.description, "exp_label": uj.exp_label},
                    matched, gh, sent_hashes=sent_hashes, fresh=True, use_ai=allow_ai,
                )
                uj.cover_letter = letter
                uj.email_subject = uj.email_subject or subj
                uj.fit_reason = fit_reason or uj.fit_reason
            else:
                letter = uj.cover_letter

            res_bytes, res_name, res_ext, tailor_note = resolve_job_resume_attachment(profile, uj, listing)
            resume_ov = (res_bytes, res_name, res_ext)

            extra_atts: list[tuple[bytes, str, str]] = []
            if getattr(profile, "attach_cover_letter_pdf", True) and (letter or "").strip():
                try:
                    from backend.services.resume_builder import cover_letter_to_pdf_bytes
                    cl_pdf = cover_letter_to_pdf_bytes(profile, listing.title, listing.company, letter)
                    comp_slug = re.sub(r"[^A-Za-z0-9]+", "_", listing.company or "Company").strip("_")[:32] or "Company"
                    extra_atts.append((cl_pdf, f"Cover_Letter_{comp_slug}.pdf", "pdf"))
                except Exception:
                    extra_atts = []

            job_ref = make_job_key(listing.source, listing.ext_id)
            try:
                if transport == "smtp":
                    if smtp_conn is None:
                        smtp_conn = _smtp_connect_and_login(profile, secrets_dict)
                    try:
                        msg_id = send_user_email(db, user_id, profile, secrets_dict, email_addr, listing.title, letter, subject=uj.email_subject, smtp_conn=smtp_conn, extra_attachments=extra_atts, resume_override=resume_ov, job_ref=job_ref)
                    except smtplib.SMTPServerDisconnected:
                        smtp_conn = _smtp_connect_and_login(profile, secrets_dict)
                        msg_id = send_user_email(db, user_id, profile, secrets_dict, email_addr, listing.title, letter, subject=uj.email_subject, smtp_conn=smtp_conn, extra_attachments=extra_atts, resume_override=resume_ov, job_ref=job_ref)
                else:
                    msg_id = send_user_email(db, user_id, profile, secrets_dict, email_addr, listing.title, letter, subject=uj.email_subject, extra_attachments=extra_atts, resume_override=resume_ov, job_ref=job_ref)
                uj.status = "applied"
                uj.applied_at = utcnow()
                uj.message_id = msg_id
                if tailor_note and f"[{tailor_note}]" not in (uj.notes or ""):
                    uj.notes = ((uj.notes or "") + f" [{tailor_note}]").strip()
                record_sent_recipient(
                    db,
                    user_id,
                    email_addr=email_addr,
                    company=listing.company,
                    title=listing.title,
                    source_tag="direct_send",
                    sent_at=uj.applied_at,
                    job_key=job_ref,
                )
                safe_commit(db)
                applied_records.append({
                    "source": (listing.source or "").strip().lower(),
                    "ext_id": (listing.ext_id or "").strip(),
                    "job_key": job_ref,
                    "urls": {u for u in ((getattr(listing, "apply_url", "") or "").strip(), (listing.url or "").strip()) if u},
                    "email": email_addr.lower(),
                    "company_key": normalize_company_key(listing.company),
                    "role_key": normalize_role_key(listing.title),
                    "sent_at": uj.applied_at,
                    "source_tag": "direct_send",
                    "within_15d": True,
                })
                sent.append({"id": ujid, "title": listing.title, "company": listing.company, "email": email_addr})
                if idx < len(user_job_ids) - 1:
                    if delay_range and delay_range[1] > 0:
                        time.sleep(random.uniform(delay_range[0], delay_range[1]))
                    else:
                        time.sleep(0.4)
            except smtplib.SMTPRecipientsRefused as e:
                quarantine_email(db, user_id, email_addr, reason=str(e))
                uj.status = "bounced"
                uj.notes = f"SMTP rejected: {e}"
                compact_user_job_row(uj)
                safe_commit(db)
                errors.append({"id": ujid, "error": f"Rejected & quarantined {email_addr}: {e}"})
            except Exception as e:
                errors.append({"id": ujid, "error": str(e)})
                break
    finally:
        if smtp_conn is not None:
            try:
                smtp_conn[0].quit()
            except Exception:
                pass
    return {"sent": sent, "skipped": skipped, "errors": errors}


def audit_user_mx_queue(db: Session, user_id: int, profile: UserProfile) -> dict:
    excluded = json.loads(profile.excluded_domains_json or "[]")
    rows = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == user_id, UserJob.status == "new")
        .all()
    )
    checked, valid, quarantined = 0, 0, []
    for uj, listing in rows:
        email_addr = (uj.email_override or listing.email or "").strip()
        if not email_addr:
            continue
        checked += 1
        ok, reason = verify_email_deliverability(db, user_id, email_addr, excluded_domains=excluded, check_mx=True)
        if ok:
            valid += 1
        else:
            uj.status = "bounced"
            uj.notes = f"MX-Guard: {reason}"
            quarantined.append({"id": uj.id, "company": listing.company, "email": email_addr, "reason": reason})
    safe_commit(db)
    return {"checked": checked, "valid": valid, "quarantined": len(quarantined), "items": quarantined}


def _decode_mime(val: str) -> str:
    if not val:
        return ""
    parts = []
    for chunk, enc in decode_header(val):
        if isinstance(chunk, bytes):
            try:
                parts.append(chunk.decode(enc or "utf-8", "replace"))
            except (LookupError, Exception):
                parts.append(chunk.decode("utf-8", "replace"))
        else:
            parts.append(chunk)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


_NEXT_ACTION_TAG_RE = re.compile(r"\s*\[Next Action:[^\]]*\]", re.I)
_TRAINING_PITCH_RE = re.compile(
    r"\b(making\s+it\s+experts|training\s+(?:institute|program|academy|course)|"
    r"internship\s+program\s+fee|course\s+details|workshop|certification\s+course)\b",
    re.I,
)
_SCREENING_QUESTION_RE = re.compile(
    r"(answer\s+a\s+few\s+questions|before\s+we\s+(?:set\s+up|schedule)|"
    r"let\s+us\s+know\s+your|share\s+your\s+(?:expected|current|notice|availability|cv|portfolio)|"
    r"could\s+you\s+(?:answer|confirm|share|tell)|what\s+is\s+your\s+(?:expected|current|notice|ctc))",
    re.I,
)
_WHATSAPP_CONTACT_RE = re.compile(r"(whatsapp|wa\.me|call\s+me|reach\s+(?:me|out)\s+on)\s*[:\-]?\s*([+\d][\d\s\-()]{6,18})?", re.I)
_SCHEDULING_URL_RE = re.compile(r"https?://[^\s)>'\"\\<]*(?:calendly\.com|cal\.com|meet\.google\.com|zoom\.us|teams\.microsoft\.com)[^\s)>'\"\\<]*", re.I)
_TICKET_ID_RE = re.compile(r"\b(HRC\d{5,}|INC\d{5,}|REQ\d{5,}|#[A-Z0-9-]{5,})\b")


def extract_next_action_from_notes(notes: str) -> str:
    m = re.search(r"\[Next Action:\s*([^\]]+)\]", notes or "", re.I)
    return m.group(1).strip() if m else ""


def upsert_next_action_note(notes: str, action_text: str) -> str:
    clean_action = re.sub(r"[\[\]\r\n]+", " ", (action_text or "")).strip()
    clean_action = re.sub(r"\s+", " ", clean_action)[:200]
    base = _NEXT_ACTION_TAG_RE.sub("", notes or "").strip()
    if not clean_action:
        return base
    tag = f"[Next Action: {clean_action}]"
    return f"{base} {tag}".strip() if base else tag


def analyze_reply_next_step(
    uj: UserJob,
    listing: JobListing,
    subject: str = "",
    body: str = "",
    sender_email: str = "",
) -> str:
    """Analyze a mail response and produce a crisp, actionable next step for the candidate."""
    subj = subject or uj.reply_subject or ""
    txt = body or uj.reply_snippet or ""
    snd = sender_email or uj.reply_from or ""
    combined = f"{subj}\n{txt}"
    rkind = getattr(uj, "reply_kind", "") or classify_reply_kind(subj, txt, snd, is_bounce=(uj.status == "bounced"))
    stage = classify_reply_stage(subj, txt)
    target_url = (getattr(listing, "apply_url", "") or listing.url or "").strip()

    if rkind == "bounce" or uj.status == "bounced":
        portal_u = _extract_apply_url_from_reply(combined) or target_url
        low = combined.lower()
        if "no longer with" in low or "no longer works" in low:
            return f"Contact left company ({snd or 'HR'}) — apply via {portal_u or 'company website'} in Manual Apply."
        if any(k in low for k in ("do not accept applications", "apply via", "apply through", "careers portal", "apply online")):
            return f"Company requires web portal — open {portal_u or 'career site'} in Manual Apply and submit."
        if portal_u:
            return f"Email bounced ({snd or 'undeliverable'}) — use Manual Apply link ({portal_u}) or add a verified email."
        return "Email bounced with no fallback link — search company Careers page or mark Skipped."

    if uj.status == "offer" or stage == "offer":
        return f"OFFER RECEIVED from {snd or listing.company} — review offer details and respond promptly!"

    sched_m = _SCHEDULING_URL_RE.search(combined)
    if uj.status == "interview" or stage == "interview":
        if sched_m:
            return f"INTERVIEW SCHEDULING: Book your slot using {sched_m.group(0)} ({snd or listing.company})."
        if re.search(r"\b(application\s+form|assessment|coding\s+(?:test|challenge)|questionnaire)\b", combined, re.I):
            portal_u = _extract_apply_url_from_reply(combined)
            extra = f" ({portal_u})" if portal_u else " from email"
            return f"INTERVIEW NEXT STEP: Complete the requested form/assessment{extra} sent by {snd or listing.company}."
        return f"INTERVIEW INVITE: Reply to {snd or listing.company} with your availability right away."

    if uj.status == "rejected" or stage == "rejected":
        return f"Closed / rejected by {listing.company} — no further action needed."

    if rkind == "auto_ack":
        ref_dt = uj.applied_at or uj.replied_at
        days_old = ((utcnow() - ref_dt).days) if ref_dt else 0
        if days_old >= 5 and not getattr(uj, "follow_up_at", None) and (uj.email_override or listing.email):
            return f"Auto-ack received {days_old}d ago — send 1 polite follow-up email or apply via portal link."
        return f"Auto-acknowledgement logged by {listing.company} — wait 5 business days before follow-up."

    if _TRAINING_PITCH_RE.search(combined):
        return f"Looks like a training/course promo reply from {snd or listing.company} — review carefully or skip."
    wa_m = _WHATSAPP_CONTACT_RE.search(combined)
    if wa_m:
        detail = (wa_m.group(2) or wa_m.group(1) or "").strip()
        return f"Recruiter requested contact via {wa_m.group(1)} ({detail}) — verify company legitimacy before messaging."
    if _SCREENING_QUESTION_RE.search(combined) or "?" in txt:
        return f"ACTION NEEDED: Reply to {snd or 'recruiter'} answering their screening questions to schedule an interview."
    tkt_m = _TICKET_ID_RE.search(combined)
    if tkt_m:
        return f"HR ticket logged ({tkt_m.group(1)}) — wait for recruiter review; follow up in 7 days if silent."
    return f"Recruiter replied ({snd or listing.company}) — read full inbox email and respond within 24h."


def compute_job_next_step_note(
    uj: UserJob,
    listing: JobListing,
    tz_info: dict | None = None,
    now_naive: datetime | None = None,
) -> str:
    """Determine the single clearest next step note for any job based on replies and pipeline state."""
    now_dt = now_naive or utcnow()
    if uj.replied_at or uj.status == "bounced" or getattr(uj, "reply_kind", "") == "bounce":
        return analyze_reply_next_step(uj, listing)

    tz = tz_info or {"autopilot_eligible": True, "label": "Target TZ", "badge": "Open"}
    bucket, blocker = classify_job_action(uj, listing, tz, now_naive=now_dt)
    em = (uj.email_override or listing.email or "").strip()
    target_u = (getattr(listing, "apply_url", "") or listing.url or "").strip()

    if uj.status == "applied":
        if getattr(uj, "follow_up_at", None):
            return "Follow-up sent — monitor inbox for recruiter reply (or try portal link if urgent)."
        if uj.applied_at and (now_dt - uj.applied_at).days >= 5 and em and not is_non_hr_email(em):
            return f"5+ days with no reply from {em} — send 1 polite follow-up email now."
        return "Application sent — Autopilot checks inbox automatically and follows up at 5 days."

    if uj.status == "interview":
        return f"Interview active with {listing.company} — prepare notes & reply promptly."
    if uj.status == "offer":
        return f"Offer stage with {listing.company} — review terms & respond."
    if uj.status == "rejected":
        return f"Closed / rejected by {listing.company} — no action needed."
    if uj.status == "skip":
        notes_low = (uj.notes or "").lower()
        if "outside target regions" in notes_low:
            return "Skipped automatically — outside India / UAE / Remote target regions."
        if "experience >" in notes_low:
            return "Skipped automatically — seniority above profile experience cap."
        if "closed posting" in notes_low:
            return "Skipped automatically — job posting says applications are closed."
        if "already applied" in notes_low:
            return "Skipped — already applied to this company/role within 15 days."
        if "unreachable" in notes_low or "dead aggregator" in notes_low:
            return "Archived — aggregator post had no HR email or external ATS link."
        return "Skipped / below match threshold — no action needed."

    if bucket == "email_ready":
        return f"Ready to auto-send email + resume to {em} on next Autopilot dispatch."
    if bucket == "waiting_hr_hours":
        return f"Email ready ({em}) — waiting for {tz.get('label', 'HR')} business hours ({tz.get('badge', '')})."
    if bucket == "needs_probe":
        return f"Queued for automatic HR email discovery on {listing.company} site."
    if bucket == "auto_fill_ready":
        if "[bounce-analyzed]" in (uj.notes or "").lower():
            return f"Previous email failed — open {target_u or 'job link'} in signed-in Chrome & apply manually."
        return f"Open {target_u or 'job link'} in signed-in Chrome, run PingHR auto-fill, then mark Applied."
    if bucket == "unreachable":
        return "No HR email or external form found — click Archive Dead or skip."
    return blocker or "Review job status in queue."


def refresh_job_next_step_notes(
    db: Session,
    user_id: int,
    weekend_policy: str = "smart",
    only_replied: bool = False,
) -> int:
    """Ensure jobs carry an up-to-date structured [Next Action: ...] note in UserJob.notes."""
    q = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == user_id)
    )
    if only_replied:
        q = q.filter(or_(UserJob.replied_at.isnot(None), UserJob.status.in_(["applied", "interview", "offer", "bounced"])))
    rows = q.all()
    now_naive = utcnow()
    tz_cache: dict = {}
    updated = 0
    for uj, listing in rows:
        ww = getattr(uj, "workweek_override", "auto") or "auto"
        ck = (listing.location or "", listing.source or "", listing.company or "", ww, weekend_policy)
        tz = tz_cache.get(ck)
        if tz is None:
            tz = get_region_schedule_info(
                listing.location or "",
                source=listing.source,
                company=listing.company,
                description="",
                workweek_override=ww,
                weekend_policy=weekend_policy,
                now_utc=datetime.now(timezone.utc),
            )
            tz_cache[ck] = tz
        action_txt = compute_job_next_step_note(uj, listing, tz_info=tz, now_naive=now_naive)
        new_notes = upsert_next_action_note(uj.notes or "", action_txt)
        if new_notes != (uj.notes or ""):
            uj.notes = new_notes
            updated += 1
    if updated:
        safe_commit(db)
    return updated


def _extract_email_body(msg) -> str:
    plain, html_parts = [], []
    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        if part.get_content_maintype() == "multipart":
            continue
        if part.get("Content-Disposition", "").lower().startswith("attachment"):
            continue
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        charset = (part.get_content_charset() or "utf-8").strip().lower()
        try:
            text = payload.decode(charset, "replace")
        except LookupError:
            text = payload.decode("utf-8", "replace")
        if part.get_content_type() == "text/plain":
            plain.append(text)
        elif part.get_content_type() == "text/html":
            html_parts.append(strip_html(text))
    return re.sub(r"\s+", " ", "\n".join(plain) if plain else "\n".join(html_parts)).strip()


_NOISE_REPLY_DOMAINS = {
    "linkedin.com", "indeed.com", "match.indeed.com", "glassdoor.com",
    "unstop.news", "redbus.in", "myfonts.com", "mail.myfonts.com",
    "email.openai.com", "openai.com", "google.com", "myclaw.ai",
    "naukri.com", "foundit.in", "internshala.com", "wellfound.com",
    "em1.cloudflare.com",
}

_INTERVIEW_REPLY_RE = re.compile(
    r"\b(interview|shortlist(?:ed)?|next\s+step|calendly\.com|meet\.google\.com|zoom\.us|"
    r"teams\.microsoft\.com|schedule\s+a\s+(?:call|chat|meeting|time)|your\s+availability|"
    r"time\s+slot|technical\s+(?:round|discussion|interview)|f2f|face\s+to\s+face|"
    r"machine\s+test|hr\s+(?:round|call|discussion)|intro\s+call|coding\s+(?:test|challenge|assessment)|"
    r"online\s+assessment|application\s+form|take\s+the\s+hiring\s+process\s+forward)\b",
    re.I,
)
_OFFER_REPLY_RE = re.compile(
    r"\b(offer\s+letter|pleased\s+to\s+offer|formal\s+offer|job\s+offer|extend\s+an\s+offer|"
    r"offer\s+of\s+employment|appointment\s+letter|joining\s+letter|compensation\s+package|"
    r"salary\s+breakup|ctc\s+offer|pleased\s+to\s+select|selected\s+for\s+(?:the\s+)?(?:role|position))\b",
    re.I,
)
_STRONG_REJECT_RE = re.compile(
    r"\b(regret\s+to\s+inform|not\s+(?:be\s+)?moving\s+forward|"
    r"decided\s+not\s+to\s+proceed|pursue\s+other\s+candidates|more\s+closely\s+align|"
    r"position\s+has\s+been\s+filled|role\s+has\s+been\s+(?:filled|closed)|"
    r"not\s+shortlisted|not\s+selected|application\s+was\s+not\s+successful)\b",
    re.I,
)
_REJECT_REPLY_RE = re.compile(
    r"\b(unfortunately|regret\s+to\s+inform|not\s+(?:be\s+)?moving\s+forward|"
    r"decided\s+not\s+to\s+proceed|pursue\s+other\s+candidates|more\s+closely\s+align|"
    r"position\s+has\s+been\s+filled|role\s+has\s+been\s+(?:filled|closed)|"
    r"not\s+shortlisted|not\s+selected|application\s+was\s+not\s+successful)\b",
    re.I,
)
_AUTO_ACK_RE = re.compile(
    r"\b(automated\s+acknowledg|automatic\s+reply|auto[- ]?reply|out\s+of\s+office|"
    r"this\s+is\s+an\s+auto|received\s+your\s+application|thank\s+you\s+for\s+applying|"
    r"case\s+(?:[a-z0-9-]+\s+)?(?:has\s+been\s+)?received|update\s+to\s+your\s+.+?\s+application)\b",
    re.I,
)


def classify_reply_stage(subject: str, body: str) -> str | None:
    """Classify an incoming HR/recruiter reply into 'offer', 'interview', 'rejected', or None (keep as applied)."""
    text = f"{subject or ''}\n{(body or '')[:1500]}"
    if _OFFER_REPLY_RE.search(text):
        return "offer"
    if _STRONG_REJECT_RE.search(text):
        return "rejected"
    if _REJECT_REPLY_RE.search(text):
        # Ignore soft auto-acks like "Thank you for applying. Unfortunately we cannot reply to everyone..."
        if not _AUTO_ACK_RE.search(text):
            return "rejected"
    if _INTERVIEW_REPLY_RE.search(text):
        if _AUTO_ACK_RE.search(text) and not re.search(r"\b(next\s+step|interview|application\s+form|calendly|assessment|schedule|f2f|machine\s+test)\b", text, re.I):
            return None
        return "interview"
    return None


def _classify_reply_stage_ai(profile: UserProfile | None, secrets_dict: dict | None, subject: str, body: str) -> str | None:
    """Optional AI fallback for ambiguous human HR replies when Gemini or Claude key is configured."""
    if not secrets_dict:
        return None
    gem_key = (secrets_dict.get("gemini_api_key") or "").strip()
    ant_key = (secrets_dict.get("anthropic_api_key") or "").strip()
    if not (gem_key or ant_key):
        return None
    prompt = (
        "Classify this job-application email reply into ONE exact label: "
        '"offer", "interview", "rejected", or "reply" (general human reply / screening question / acknowledgement).\n'
        'Return STRICT JSON: {"stage": "<offer|interview|rejected|reply>"}\n\n'
        f"Subject: {(subject or '')[:200]}\n"
        f"Body:\n{(body or '')[:1400]}"
    )
    pref = (getattr(profile, "ai_provider", "auto") or "auto").strip().lower() if profile else "auto"
    raw_txt = ""
    if (pref in ("auto", "gemini") and gem_key) or (not ant_key and gem_key):
        model = (getattr(profile, "gemini_model", "") or "gemini-flash-lite-latest") if profile else "gemini-flash-lite-latest"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(gem_key)}"
        payload = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 40, "temperature": 0.0},
        }).encode("utf-8")
        try:
            req = urllib.request.Request(url, data=payload, method="POST", headers={"content-type": "application/json"})
            with urllib.request.urlopen(req, timeout=6) as r:
                raw_txt = json.loads(r.read().decode("utf-8"))["candidates"][0]["content"]["parts"][0]["text"].strip()
        except Exception:
            raw_txt = ""
    if not raw_txt and ant_key:
        model = (getattr(profile, "claude_model", "") or "claude-sonnet-5-5") if profile else "claude-sonnet-5-5"
        payload = json.dumps({
            "model": model,
            "max_tokens": 40,
            "temperature": 0.0,
            "messages": [{"role": "user", "content": prompt}],
        }).encode("utf-8")
        try:
            req = urllib.request.Request(
                "https://api.anthropic.com/v1/messages",
                data=payload,
                method="POST",
                headers={"x-api-key": ant_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=6) as r:
                raw_txt = json.loads(r.read().decode("utf-8"))["content"][0]["text"].strip()
        except Exception:
            raw_txt = ""
    if not raw_txt:
        return None
    try:
        m = re.search(r"\{.*\}", raw_txt, re.S)
        stage = str(json.loads(m.group(0) if m else raw_txt).get("stage") or "").strip().lower()
        return stage if stage in ("offer", "interview", "rejected") else None
    except Exception:
        return None


_FAILURE_REPLY_RE = re.compile(
    r"\b(address not found|couldn['’]t be delivered|could not be delivered|delivery incomplete|"
    r"delivery status notification|mail delivery failed|undeliverable|recipient address rejected|"
    r"user unknown|no such user|mailbox unavailable|not set up to receive|"
    r"no longer with the business|no longer with (?:our |the )?company|no longer works (?:here|at|with)|"
    r"this (?:email|mailbox|inbox) is (?:not|un)monitored|unmonitored (?:email|mailbox|inbox)|"
    r"do not accept applications (?:via|by) email|not accept(?:ing)? applications (?:via|by) email|"
    r"(?:please )?apply (?:online )?(?:at|via|through) our (?:career|careers|job|jobs|recruitment)? ?(?:portal|website|site|page)|"
    r"use our careers portal|submit your application (?:at|via|through) our (?:portal|website))\b",
    re.I,
)


def classify_reply_kind(subject: str, body: str, sender_email: str = "", is_bounce: bool = False) -> str:
    """Distinguish 'bounce' (delivery failure / dead mailbox / portal redirect), 'auto_ack', and 'human'."""
    if is_bounce:
        return "bounce"
    stage = classify_reply_stage(subject, body)
    if stage in ("interview", "offer", "rejected"):
        return "human"
    text = f"{subject or ''}\n{(body or '')[:1400]}"
    if _FAILURE_REPLY_RE.search(text):
        return "bounce"
    if _AUTO_ACK_RE.search(text) or (sender_email and is_non_hr_email(sender_email)):
        return "auto_ack"
    return "human"


def build_follow_up_message(profile: UserProfile, listing: JobListing, uj: UserJob) -> tuple[str, str]:
    """Generate a concise, polite 5-day follow-up email referencing the prior application."""
    name = (profile.full_name or "Applicant").strip()
    co = (listing.company or "your team").strip()
    title = (listing.title or "the role").strip()
    base_subj = (uj.email_subject or f"Application for {title} — {name}").strip()
    subj = base_subj if base_subj.lower().startswith("re:") else f"Re: {base_subj}"
    avail = (profile.availability_note or "I am available immediately").strip().rstrip(".")
    body = (
        f"Hi {co} Hiring Team,\n\n"
        f"Following up briefly on my application for the {title} opening from a few days ago. "
        f"I'm still very interested in joining {co}, and {avail.lower() if avail.startswith('I ') else avail} "
        f"for a quick chat if the role is still open.\n\n"
        f"Best regards,\n{name}"
        + (f"\n{profile.phone}" if profile.phone else "")
        + (f"\n{profile.contact_email}" if profile.contact_email else "")
    )
    return subj, body


def get_due_followup_jobs(
    db: Session,
    user_id: int,
    min_days: int = 5,
    max_days: int = 21,
    profile: UserProfile | None = None,
) -> list[tuple[UserJob, JobListing]]:
    """Return applied direct-HR jobs older than min_days with no reply, excluding closed or clearly mismatched jobs."""
    from backend.services.matcher import extract_experience

    now = utcnow()
    older_than = now - timedelta(days=min_days)
    newer_than = now - timedelta(days=max_days)
    bounced_set = {
        b[0].strip().lower()
        for b in db.query(BouncedEmail.email).filter(BouncedEmail.user_id == user_id).all()
        if b[0]
    }
    exclude = json.loads(profile.search_exclude_json or "[]") if profile else []
    locations = json.loads(profile.search_locations_json or "[]") if profile else []
    max_exp = int(profile.max_experience_years if profile and profile.max_experience_years is not None else 3)
    wants_us = any(k in (l or "").lower() for l in locations for k in ("usa", "united states", "north america"))

    rows = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(
            UserJob.user_id == user_id,
            UserJob.status == "applied",
            UserJob.replied_at.is_(None),
            UserJob.follow_up_at.is_(None),
            UserJob.applied_at.isnot(None),
            UserJob.applied_at <= older_than,
            UserJob.applied_at >= newer_than,
        )
        .order_by(UserJob.score.desc(), UserJob.applied_at.asc())
        .all()
    )
    due = []
    for uj, listing in rows:
        em = (uj.email_override or listing.email or "").strip().lower()
        if not em or em in bounced_set or is_non_hr_email(em):
            continue
        t_low = (listing.title or "").lower()
        if is_closed_job_posting(listing.title or "", listing.description or ""):
            continue
        if exclude and any(x.lower() in t_low for x in exclude if x):
            continue
        if not wants_us and re.search(r"\b(?:us only|u\.s\. only|united states only|us work authorization)\b", f"{listing.title or ''} {(listing.location or '')}", re.I):
            continue
        if max_exp <= 3:
            exp_yrs, _ = extract_experience({"title": listing.title or "", "description": listing.description or ""})
            if exp_yrs > max_exp:
                continue
        due.append((uj, listing))
    return due


def classify_job_action(uj: UserJob, listing: JobListing, tz_info: dict, now_naive: datetime | None = None) -> tuple[str, str]:
    """Return (action_bucket, plain_english_blocker_reason) for clear UI status badges."""
    now_dt = now_naive or utcnow()
    em = (uj.email_override or listing.email or "").strip()
    notes_low = (uj.notes or "").lower()
    st = uj.status

    if st == "new":
        if em and not is_non_hr_email(em):
            if tz_info.get("autopilot_eligible"):
                return "email_ready", "Ready to send email + resume now"
            return "waiting_hr_hours", f"Email ready — waiting for {tz_info.get('label', 'HR')} hours ({tz_info.get('badge', '')})"
        target_low = (getattr(listing, "apply_url", "") or listing.url or "").strip().lower()
        is_manual_portal = listing.source in ("linkedin", "workday", "indeed", "naukri", "glassdoor", "wellfound") or any(
            h in target_low
            for h in ("linkedin.com", "myworkdayjobs.com", "indeed.com", "naukri.com", "glassdoor.com", "wellfound.com")
        )
        if is_manual_portal or any(k in notes_low for k in ("auto-fill ready:", "captcha", "login", "[web-apply-fallback:")):
            return "auto_fill_ready", "Manual browser apply ready — Open Link or use 1-Click Chrome Auto-Fill"
        if "aggregator listing did not expose" in notes_low or "[auto-archived:" in notes_low or (
            "[email-probe:" in notes_low and "[web-auto-apply:" in notes_low
        ):
            return "unreachable", "No HR email or open external ATS form found"
        if "[email-probe:" not in notes_low:
            return "needs_probe", "Queued for HR email & Apply link discovery"
        return "auto_fill_ready", "External career page — Open Link or use 1-Click Chrome Auto-Fill"

    if st == "applied":
        if uj.replied_at:
            rkind = getattr(uj, "reply_kind", "") or "human"
            if rkind == "auto_ack":
                return "auto_ack", "Automated acknowledgement received"
            return "replied", "Recruiter reply received"
        if (
            not getattr(uj, "follow_up_at", None)
            and uj.applied_at
            and (now_dt - uj.applied_at).days >= 5
            and em
            and not is_non_hr_email(em)
        ):
            return "followup_due", "5+ days with no reply — polite follow-up ready"
        if getattr(uj, "follow_up_at", None):
            return "followed_up", "Follow-up sent — awaiting reply"
        return "applied", "Application sent — awaiting response"

    if st == "bounced":
        return "bounced", "Email bounced — click Recover Bounced or use Web URL"
    if st == "interview":
        return "interview", "Interview stage"
    if st == "offer":
        return "offer", "Offer stage"
    if st == "rejected":
        return "rejected", "Closed / Rejected"
    if st == "skip":
        if "outside target regions" in notes_low:
            return "skip", "Skipped: outside selected target regions"
        if "dead aggregator" in notes_low or "unreachable" in notes_low:
            return "skip", "Archived: no HR email or external ATS form"
        if "already applied" in notes_low:
            return "skip", "Skipped: already applied within 15 days"
        return "skip", "Skipped / filtered out"
    return st, ""


def send_follow_ups_batch(
    db: Session,
    user_id: int,
    profile: UserProfile,
    secrets_dict: dict,
    limit: int = 2,
    max_per_day_override: int | None = None,
) -> dict:
    """Send up to `limit` polite 5-day follow-up emails within remaining daily total & follow-up caps."""
    if not has_email_delivery_configured(profile, secrets_dict):
        return {"sent": [], "errors": []}
    max_day = max_per_day_override if max_per_day_override is not None else int(profile.max_per_day or 25)
    rem_total = max(0, max_day - applied_today_count(db, user_id) - follow_ups_today_count(db, user_id))
    rem_followup_daily = max(0, min(max_day, 15) - follow_ups_today_count(db, user_id))
    cap = min(max(0, int(limit)), rem_total, rem_followup_daily)
    if cap <= 0:
        return {"sent": [], "errors": []}

    due = get_due_followup_jobs(db, user_id, profile=profile)[:cap]
    sent, errors = [], []
    smtp_conn = None
    transport = _resolve_email_transport(profile, secrets_dict)
    try:
        for uj, listing in due:
            em = (uj.email_override or listing.email or "").strip()
            subj, body = build_follow_up_message(profile, listing, uj)
            try:
                if transport == "smtp":
                    if smtp_conn is None:
                        smtp_conn = _smtp_connect_and_login(profile, secrets_dict)
                    send_user_email(
                        db, user_id, profile, secrets_dict, em, listing.title, body,
                        subject=subj, smtp_conn=smtp_conn, in_reply_to=uj.message_id or "", attach_resume=False,
                    )
                else:
                    send_user_email(
                        db, user_id, profile, secrets_dict, em, listing.title, body,
                        subject=subj, in_reply_to=uj.message_id or "", attach_resume=False,
                    )
                uj.follow_up_at = utcnow()
                uj.notes = ((uj.notes or "") + f" [Follow-Up Sent: {date.today().isoformat()}]").strip()
                safe_commit(db)
                sent.append({"id": uj.id, "company": listing.company, "email": em, "title": listing.title})
            except Exception as e:
                errors.append({"id": uj.id, "error": str(e)})
                break
    finally:
        if smtp_conn is not None:
            try:
                smtp_conn[0].quit()
            except Exception:
                pass
    return {"sent": sent, "errors": errors}


def _header_might_match_tracked(
    sender_low: str,
    sender_dom: str,
    reply_low: str,
    reply_dom: str,
    subj_low: str,
    from_low: str,
    refs: str,
    is_bounce: bool,
    tracked_mids: set[str],
    tracked_emails: set[str],
    tracked_domains: set[str],
    tracked_companies: set[str],
) -> bool:
    """Fast header check so personal/unrelated inbox messages never trigger full body downloads."""
    if is_bounce:
        return True
    if refs and any(mid in refs for mid in tracked_mids):
        return True
    if sender_low in tracked_emails or reply_low in tracked_emails:
        return True
    if sender_dom in tracked_domains or reply_dom in tracked_domains:
        return True
    hay = f"{subj_low}\n{from_low}"
    return any(comp in hay for comp in tracked_companies)


def _gmail_headers_map(payload: dict | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for h in (payload or {}).get("headers") or []:
        name = str(h.get("name") or "").strip().lower()
        if name and name not in out:
            out[name] = str(h.get("value") or "")
    return out


def _decode_b64url_str(data: str) -> str:
    raw = (data or "").strip()
    if not raw:
        return ""
    pad = "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode(raw + pad).decode("utf-8", errors="replace")


def _extract_gmail_api_body(payload: dict | None) -> str:
    plain_parts: list[str] = []
    html_parts: list[str] = []

    def _walk(node: dict | None) -> None:
        if not isinstance(node, dict):
            return
        mime = (node.get("mimeType") or "").lower()
        body_data = (node.get("body") or {}).get("data") or ""
        if body_data:
            decoded = _decode_b64url_str(body_data)
            if mime == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)
        for child in node.get("parts") or []:
            _walk(child)

    _walk(payload)
    if plain_parts:
        return "\n".join(p for p in plain_parts if p).strip()[:8000]
    if html_parts:
        return strip_html("\n".join(html_parts)).strip()[:8000]
    return ""


def _parse_reply_header_flags(sender_email: str, reply_to_email: str, from_display: str, subject: str, refs: str) -> dict:
    sender_low = (sender_email or "").lower()
    reply_low = (reply_to_email or "").lower()
    sender_dom = sender_low.split("@")[-1] if "@" in sender_low else ""
    reply_dom = reply_low.split("@")[-1] if "@" in reply_low else ""
    subj_low = (subject or "").lower()
    from_low = (from_display or "").lower()
    refs_low = (refs or "").lower()
    is_bounce = (
        any(k in sender_low for k in ("mailer-daemon", "postmaster"))
        or any(k in subj_low for k in ("delivery status notification", "undeliverable", "failure notice", "mail delivery"))
    )
    is_noise = False
    if not is_bounce:
        if sender_dom in _NOISE_REPLY_DOMAINS or any(sender_dom.endswith("." + d) for d in _NOISE_REPLY_DOMAINS):
            is_noise = True
        elif any(k in sender_low for k in ("newsletter", "jobalerts", "accommodat", "accessib", "recruiting-support")):
            is_noise = True
    return {
        "sender_low": sender_low,
        "reply_low": reply_low,
        "sender_dom": sender_dom,
        "reply_dom": reply_dom,
        "subj_low": subj_low,
        "from_low": from_low,
        "refs_low": refs_low,
        "is_bounce": is_bounce,
        "is_noise": is_noise,
    }


def _match_and_record_reply(
    db: Session,
    user_id: int,
    profile: UserProfile,
    secrets_dict: dict,
    tracked: list,
    flags: dict,
    sender_email: str,
    from_display: str,
    subject: str,
    date_hdr: str,
    body: str,
) -> tuple[dict | None, bool, bool]:
    sender_low = flags["sender_low"]
    reply_low = flags["reply_low"]
    sender_dom = flags["sender_dom"]
    reply_dom = flags["reply_dom"]
    subj_low = flags["subj_low"]
    refs = flags["refs_low"]
    is_bounce = flags["is_bounce"]

    try:
        dt_iso = parsedate_to_datetime(date_hdr).isoformat(timespec="seconds") if date_hdr else ""
    except Exception:
        dt_iso = date_hdr

    body_low = (body or "").lower()
    if not is_bounce and "donotreply" in sender_low and not _FAILURE_REPLY_RE.search(f"{subject}\n{body[:1200]}"):
        return None, False, False

    best, best_score = None, 0
    for uj, listing in tracked:
        sc = 0
        j_email = (uj.email_override or listing.email or "").strip().lower()
        j_dom = j_email.split("@")[-1] if "@" in j_email else ""
        j_mid = (uj.message_id or "").strip().lower()
        j_title = (listing.title or "").strip().lower()
        j_comp = (listing.company or "").strip().lower()
        if j_mid and j_mid in refs:
            sc += 100
        if j_email and (sender_low == j_email or reply_low == j_email):
            sc += 65
        elif j_dom and j_dom not in _FREEMAIL_DOMAINS and j_dom in (sender_dom, reply_dom):
            sc += 45
            if j_title and len(j_title) >= 6 and (j_title in subj_low or j_title in body_low[:800]):
                sc += 20
        elif is_bounce and j_email and j_email in body_low:
            sc += 55
        elif j_comp and len(j_comp) >= 4:
            clean_comp = re.sub(r"\b(pvt|private|ltd|limited|llp|inc|llc|corp)\b\.?", "", j_comp).strip()
            if clean_comp and len(clean_comp) >= 4 and clean_comp in subj_low:
                has_title = bool(j_title and len(j_title) >= 6 and j_title in subj_low)
                has_app_ctx = any(k in subj_low for k in ("application", "interview", "resume", "candidate", "shortlist", "vacancy", "opening"))
                if has_title or has_app_ctx:
                    sc += 45
        if sc >= 40 and sc > best_score:
            best_score = sc
            best = (uj, listing)

    if not best:
        return None, False, False

    uj, listing = best
    subj_saved = f"[Delivery Notice] {subject}" if is_bounce and not subject.startswith("[Delivery") else subject
    snippet = (body or "")[:220]
    was_empty = uj.replied_at is None
    rkind = classify_reply_kind(subj_saved, body, sender_email=sender_email, is_bounce=is_bounce)
    is_failure = (rkind == "bounce")
    inc_reply = False
    inc_bounce = False

    if is_failure:
        found_portal = _extract_apply_url_from_reply(body)
        if found_portal and not getattr(listing, "apply_url", ""):
            listing.apply_url = found_portal
        if is_bounce or any(k in body_low for k in ("address not found", "no such user", "user unknown", "no longer with")):
            quarantine_email(db, user_id, uj.email_override or listing.email, reason=subject or "delivery/inbox failure")
        uj.reply_kind = "bounce"
        if uj.status != "bounced":
            uj.status = "bounced"
            inc_bounce = True
    else:
        uj.reply_kind = rkind
        next_stage = classify_reply_stage(subj_saved, body)
        if next_stage is None and rkind == "human":
            next_stage = _classify_reply_stage_ai(profile, secrets_dict, subj_saved, body)
        if next_stage == "offer":
            uj.status = "offer"
        elif next_stage == "interview" and uj.status in ("applied", "new"):
            uj.status = "interview"
        elif next_stage == "rejected" and uj.status in ("applied", "new", "interview"):
            uj.status = "rejected"

    if (from_display or sender_email or subj_saved or snippet) and (uj.reply_date != dt_iso or uj.reply_subject != subj_saved):
        uj.reply_from = (from_display or sender_email)[:160]
        uj.reply_subject = subj_saved[:180]
        uj.reply_date = dt_iso
        uj.reply_snippet = snippet
        uj.replied_at = utcnow()
        if was_empty and not is_failure and getattr(uj, "reply_kind", "human") == "human":
            inc_reply = True

    next_step = analyze_reply_next_step(uj, listing, subject=subj_saved, body=body, sender_email=from_display or sender_email)
    uj.notes = upsert_next_action_note(uj.notes or "", next_step)
    compact_user_job_row(uj)
    return (
        {
            "job_id": uj.id,
            "title": listing.title,
            "company": listing.company,
            "from": uj.reply_from,
            "subject": subj_saved,
            "date": dt_iso,
            "is_bounce": is_failure,
            "next_action": next_step,
            "snippet": snippet[:180],
        },
        inc_reply,
        inc_bounce,
    )


def _check_replies_via_gmail_oauth(
    db: Session,
    user_id: int,
    profile: UserProfile,
    secrets_dict: dict,
    ap_st: UserAutopilotState,
    tracked: list,
    tracked_mids: set[str],
    tracked_emails: set[str],
    tracked_domains: set[str],
    tracked_companies: set[str],
    since_date: date,
    incremental: bool,
    refresh_only_replied: bool,
) -> dict:
    access_token, tok = _ensure_gmail_oauth_access_token(db, user_id, secrets_dict)
    user_em = (tok.get("email") or profile.smtp_user or profile.contact_email or "").strip().lower()

    after_dt = datetime.combine(since_date, datetime.min.time(), tzinfo=timezone.utc)
    use_delta = False
    if incremental and (getattr(ap_st, "last_reply_checked_at", "") or "").strip():
        try:
            prev_dt = datetime.fromisoformat(ap_st.last_reply_checked_at.strip()).replace(tzinfo=timezone.utc) - timedelta(minutes=15)
            if prev_dt > after_dt:
                after_dt = prev_dt
                use_delta = True
        except Exception:
            pass
    after_ts = max(0, int(after_dt.timestamp()))
    query = f"in:inbox after:{after_ts}"

    try:
        listed = _gmail_api_http(
            access_token,
            f"messages?q={urllib.parse.quote(query)}&maxResults=120",
            method="GET",
        )
    except RuntimeError as exc:
        if "HTTP 401" in str(exc):
            access_token, tok = _ensure_gmail_oauth_access_token(db, user_id, secrets_dict, force_refresh=True)
            listed = _gmail_api_http(
                access_token,
                f"messages?q={urllib.parse.quote(query)}&maxResults=120",
                method="GET",
            )
        else:
            raise

    msg_ids = [m["id"] for m in (listed.get("messages") or []) if m.get("id")][:120]
    matches, new_replies, bounces, checked = [], 0, 0, 0
    if not msg_ids:
        ap_st.last_reply_checked_at = utcnow().isoformat(timespec="seconds")
        safe_commit(db)
        return {"checked": 0, "matched": 0, "new_replies": 0, "bounces": 0, "analyzed": 0, "incremental": use_delta, "matches": []}

    hdr_qs = "&".join(f"metadataHeaders={h}" for h in ("From", "Reply-To", "Subject", "Date", "In-Reply-To", "References"))

    def _fetch_meta(mid: str) -> dict | None:
        try:
            return _gmail_api_http(access_token, f"messages/{urllib.parse.quote(mid)}?format=metadata&{hdr_qs}", method="GET")
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=min(6, len(msg_ids))) as pool:
        meta_msgs = list(pool.map(_fetch_meta, msg_ids))

    candidate_meta: list[tuple[str, dict, dict, str, str, str, str]] = []
    for meta_msg in meta_msgs:
        if not meta_msg or not meta_msg.get("id"):
            continue
        checked += 1
        hmap = _gmail_headers_map(meta_msg.get("payload"))
        from_hdr = hmap.get("from", "")
        _, sender_email = parseaddr(from_hdr)
        if user_em and sender_email.lower() == user_em:
            continue
        _, reply_to_email = parseaddr(hmap.get("reply-to", ""))
        subject = hmap.get("subject", "")
        date_hdr = hmap.get("date", "")
        refs = f"{hmap.get('in-reply-to', '')} {hmap.get('references', '')}"
        flags = _parse_reply_header_flags(sender_email, reply_to_email, from_hdr, subject, refs)
        if flags["is_noise"]:
            continue
        if not _header_might_match_tracked(
            flags["sender_low"], flags["sender_dom"], flags["reply_low"], flags["reply_dom"],
            flags["subj_low"], flags["from_low"], flags["refs_low"], flags["is_bounce"],
            tracked_mids, tracked_emails, tracked_domains, tracked_companies,
        ):
            continue
        candidate_meta.append((meta_msg["id"], meta_msg, flags, sender_email, from_hdr, subject, date_hdr))

    def _fetch_full(mid: str) -> dict | None:
        try:
            return _gmail_api_http(access_token, f"messages/{urllib.parse.quote(mid)}?format=full", method="GET")
        except Exception:
            return None

    full_by_id: dict[str, dict] = {}
    if candidate_meta:
        with ThreadPoolExecutor(max_workers=min(4, len(candidate_meta))) as pool:
            full_list = list(pool.map(_fetch_full, [c[0] for c in candidate_meta]))
        for full_msg in full_list:
            if full_msg and full_msg.get("id"):
                full_by_id[full_msg["id"]] = full_msg

    for mid, meta_msg, flags, sender_email, from_hdr, subject, date_hdr in candidate_meta:
        full_msg = full_by_id.get(mid)
        body = _extract_gmail_api_body((full_msg or {}).get("payload")) or str(meta_msg.get("snippet") or "")
        match_item, inc_r, inc_b = _match_and_record_reply(
            db, user_id, profile, secrets_dict, tracked, flags, sender_email, from_hdr, subject, date_hdr, body
        )
        if inc_r:
            new_replies += 1
        if inc_b:
            bounces += 1
        if match_item:
            matches.append(match_item)

    ap_st.last_reply_checked_at = utcnow().isoformat(timespec="seconds")
    safe_commit(db)
    recovered = analyze_and_recover_bounced_jobs(db, user_id, profile, limit=25, force=False) if bounces > 0 else {"checked": 0, "converted_web_apply": 0, "found_alt_email": 0, "fixed_typo": 0}
    analyzed = refresh_job_next_step_notes(db, user_id, weekend_policy="smart", only_replied=refresh_only_replied)
    return {
        "checked": checked,
        "matched": len(matches),
        "new_replies": new_replies,
        "bounces": bounces,
        "analyzed": analyzed,
        "recovered": recovered,
        "incremental": use_delta,
        "matches": matches,
    }


def check_user_replies(
    db: Session,
    user_id: int,
    profile: UserProfile,
    secrets_dict: dict,
    days: int = 30,
    incremental: bool = False,
    refresh_only_replied: bool = False,
) -> dict:
    """Sync inbox replies (Gmail REST API over HTTPS or IMAP) matching tracked jobs and analyze next actions."""
    user = (profile.smtp_user or profile.contact_email or "").strip()
    pwd = (secrets_dict.get("smtp_password") or "").replace(" ", "").strip()
    pref = (getattr(profile, "email_provider", "auto") or "auto").strip().lower()
    use_gmail_oauth = has_gmail_oauth_credentials(secrets_dict) and (pref in ("auto", "gmail_oauth") or not (user and pwd))
    if not use_gmail_oauth and not (user and pwd):
        raise RuntimeError("Inbox monitoring not configured: connect Gmail (1-click) or set your Email & App Password in Settings & Keys.")

    tracked = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(
            UserJob.user_id == user_id,
            or_(
                UserJob.status.in_(["applied", "interview", "rejected", "offer", "bounced"]),
                UserJob.message_id != "",
            ),
        )
        .all()
    )
    if not tracked:
        return {"checked": 0, "matched": 0, "new_replies": 0, "bounces": 0, "analyzed": 0, "incremental": bool(incremental), "matches": []}

    ap_st = db.query(UserAutopilotState).filter(UserAutopilotState.user_id == user_id).first()
    if not ap_st:
        ap_st = UserAutopilotState(user_id=user_id)
        db.add(ap_st)
        safe_commit(db)

    tracked_mids: set[str] = set()
    tracked_emails: set[str] = set()
    tracked_domains: set[str] = set()
    tracked_companies: set[str] = set()
    for uj, listing in tracked:
        mid = (uj.message_id or "").strip().lower()
        if mid:
            tracked_mids.add(mid)
        em = (uj.email_override or listing.email or "").strip().lower()
        if em:
            tracked_emails.add(em)
            if "@" in em:
                dom = em.split("@")[-1]
                if dom and dom not in _FREEMAIL_DOMAINS:
                    tracked_domains.add(dom)
        comp = re.sub(r"\b(pvt|private|ltd|limited|llp|inc|llc|corp)\b\.?", "", (listing.company or "").strip().lower()).strip()
        if len(comp) >= 4:
            tracked_companies.add(comp)

    dates = [uj.applied_at.date() for uj, _ in tracked if uj.applied_at]
    since_date = (min(dates) - timedelta(days=1)) if dates else (date.today() - timedelta(days=days))

    if use_gmail_oauth:
        return _check_replies_via_gmail_oauth(
            db, user_id, profile, secrets_dict, ap_st, tracked,
            tracked_mids, tracked_emails, tracked_domains, tracked_companies,
            since_date, incremental, refresh_only_replied,
        )

    smtp_host = profile.smtp_host or "smtp.gmail.com"
    imap_host = profile.imap_host or ("imap.gmail.com" if "gmail" in smtp_host else smtp_host.replace("smtp.", "imap.", 1))
    imap_port = int(profile.imap_port or 993)
    since_str = since_date.strftime("%d-%b-%Y")

    matches, new_replies, bounces, checked = [], 0, 0, 0
    stored_uidv = (getattr(ap_st, "imap_uid_validity", "") or "").strip()
    last_uid = int(getattr(ap_st, "last_reply_uid", 0) or 0)
    use_uid_delta = False

    with imaplib.IMAP4_SSL(imap_host, imap_port, timeout=15) as mail:
        mail.login(user, pwd)
        mail.select("INBOX", readonly=True)

        uidv = ""
        try:
            _, uv_list = mail.response("UIDVALIDITY")
            if uv_list and uv_list[0]:
                uidv = uv_list[0].decode("ascii", errors="ignore").strip()
        except Exception:
            uidv = ""

        use_uid_delta = bool(incremental and last_uid > 0 and (not uidv or not stored_uidv or uidv == stored_uidv))
        if use_uid_delta:
            status, data = mail.uid("search", None, f"UID {last_uid + 1}:*")
        else:
            status, data = mail.uid("search", None, f'(SINCE "{since_str}")')

        if status != "OK" or not data or not data[0]:
            ap_st.last_reply_checked_at = utcnow().isoformat(timespec="seconds")
            if uidv:
                ap_st.imap_uid_validity = uidv[:32]
            safe_commit(db)
            return {"checked": 0, "matched": 0, "new_replies": 0, "bounces": 0, "analyzed": 0, "incremental": use_uid_delta, "matches": []}

        raw_uids = [u for u in data[0].split() if u.isdigit()]
        if use_uid_delta:
            uids = [u for u in raw_uids if int(u) > last_uid][-200:]
        else:
            uids = raw_uids[-300:]

        if not uids:
            ap_st.last_reply_checked_at = utcnow().isoformat(timespec="seconds")
            if uidv:
                ap_st.imap_uid_validity = uidv[:32]
            safe_commit(db)
            return {"checked": 0, "matched": 0, "new_replies": 0, "bounces": 0, "analyzed": 0, "incremental": use_uid_delta, "matches": []}

        max_seen_uid = last_uid
        for uid_b in uids:
            uid_int = int(uid_b)
            if uid_int > max_seen_uid:
                max_seen_uid = uid_int
            checked += 1
            st_h, hdr_data = mail.uid("fetch", uid_b, "(BODY.PEEK[HEADER.FIELDS (FROM REPLY-TO SUBJECT DATE IN-REPLY-TO REFERENCES)])")
            if st_h != "OK" or not hdr_data or not isinstance(hdr_data[0], tuple):
                continue
            hdr_msg = email_pkg.message_from_bytes(hdr_data[0][1])
            _, sender_email = parseaddr(hdr_msg.get("From", ""))
            if sender_email.lower() == user.lower():
                continue
            _, reply_to_email = parseaddr(hdr_msg.get("Reply-To", ""))
            subject = _decode_mime(hdr_msg.get("Subject", ""))
            from_display = _decode_mime(hdr_msg.get("From", ""))
            date_hdr = hdr_msg.get("Date", "")
            refs = f"{hdr_msg.get('In-Reply-To', '')} {hdr_msg.get('References', '')}"
            flags = _parse_reply_header_flags(sender_email, reply_to_email, from_display, subject, refs)
            if flags["is_noise"]:
                continue
            if not _header_might_match_tracked(
                flags["sender_low"], flags["sender_dom"], flags["reply_low"], flags["reply_dom"],
                flags["subj_low"], flags["from_low"], flags["refs_low"], flags["is_bounce"],
                tracked_mids, tracked_emails, tracked_domains, tracked_companies,
            ):
                continue

            st, msg_data = mail.uid("fetch", uid_b, "(BODY.PEEK[])")
            if st != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                continue
            msg = email_pkg.message_from_bytes(msg_data[0][1])
            body = _extract_email_body(msg)
            match_item, inc_r, inc_b = _match_and_record_reply(
                db, user_id, profile, secrets_dict, tracked, flags, sender_email, from_display, subject, date_hdr, body
            )
            if inc_r:
                new_replies += 1
            if inc_b:
                bounces += 1
            if match_item:
                matches.append(match_item)

    if max_seen_uid > last_uid:
        ap_st.last_reply_uid = max_seen_uid
    if uidv:
        ap_st.imap_uid_validity = uidv[:32]
    ap_st.last_reply_checked_at = utcnow().isoformat(timespec="seconds")
    safe_commit(db)
    recovered = analyze_and_recover_bounced_jobs(db, user_id, profile, limit=25, force=False) if bounces > 0 else {"checked": 0, "converted_web_apply": 0, "found_alt_email": 0, "fixed_typo": 0}
    analyzed = refresh_job_next_step_notes(db, user_id, weekend_policy="smart", only_replied=refresh_only_replied)
    return {
        "checked": checked,
        "matched": len(matches),
        "new_replies": new_replies,
        "bounces": bounces,
        "analyzed": analyzed,
        "recovered": recovered,
        "incremental": use_uid_delta,
        "matches": matches,
    }


_AGGREGATOR_ONLY_SOURCES = {
    "remotive", "remoteok", "arbeitnow", "jobicy",
    "weworkremotely", "himalayas", "workingnomads", "hn_hiring",
}
_EMAIL_PARK_SOURCES = {"infopark", "technopark", "cyberpark"}
_AGGREGATOR_OR_PARK_DOMAINS = (
    "remotive.com", "remoteok.com", "arbeitnow.", "jobicy.com",
    "weworkremotely.com", "himalayas.app", "workingnomads.com",
    "ycombinator.com", "news.ycombinator.com",
    "infopark.in", "technopark.in", "ulcyberpark.com", "cyberparkkerala.org",
)
_MANUAL_PORTAL_ONLY_SOURCES = ("linkedin", "workday", "indeed", "naukri", "glassdoor", "wellfound")
_SKIP_NOISE_TAG_RE = re.compile(
    r"\s*\[(?:Auto-Skipped|Auto-Archived|MX-Guard):[^\]]*\]",
    re.I,
)


def _is_real_external_form_url(source: str, url: str, apply_url: str, notes: str = "") -> bool:
    nl = (notes or "").lower()
    if "aggregator listing did not expose" in nl or "[auto-archived:" in nl:
        return False
    aurl = (apply_url or "").strip()
    if aurl:
        return not any(d in aurl.lower() for d in _AGGREGATOR_OR_PARK_DOMAINS)
    u = (url or "").strip()
    if not u:
        return False
    src_low = (source or "").strip().lower()
    if src_low in _AGGREGATOR_ONLY_SOURCES or src_low in _EMAIL_PARK_SOURCES:
        return not any(d in u.lower() for d in _AGGREGATOR_OR_PARK_DOMAINS)
    if "[web-auto-apply:" in nl and "could not verify" in nl and src_low not in (
        "linkedin", "workday", "greenhouse", "lever", "ashby", "smartrecruiters",
    ):
        return False
    return True


def compute_profile_match_sig(profile: UserProfile | None, regions: list[str] | None = None) -> str:
    """Stable hash of profile/region filters so dismissed jobs only re-enter if matching rules change."""
    from backend.services.matcher import get_profile_skills

    if not profile:
        return ""
    payload = {
        "skills": sorted(get_profile_skills(profile)),
        "titles": sorted(str(x).lower() for x in json.loads(profile.search_titles_json or "[]")),
        "exclude": sorted(str(x).lower() for x in json.loads(profile.search_exclude_json or "[]")),
        "locations": sorted(str(x).lower() for x in json.loads(profile.search_locations_json or "[]")),
        "regions": sorted(str(x).lower() for x in (regions or [])),
        "min_score": int(profile.min_score if profile.min_score is not None else 40),
        "max_exp": int(profile.max_experience_years if profile.max_experience_years is not None else 3),
    }
    raw = json.dumps(payload, sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _build_eval_ctx(db: Session, user_id: int, profile: UserProfile | None, regions: list[str] | None = None) -> dict:
    from backend.services.matcher import get_profile_skills

    use_dedupe = bool(profile and profile.dedupe_domain)
    applied_records = (
        _load_applied_records(db, user_id, days=15, sent_days=180, include_synced_user_jobs=True)
        if use_dedupe
        else []
    )
    bounced_set = {
        b[0].strip().lower()
        for b in db.query(BouncedEmail.email).filter(BouncedEmail.user_id == user_id).all()
        if b[0]
    }
    return {
        "skills": get_profile_skills(profile) if profile else [],
        "titles": json.loads(profile.search_titles_json or "[]") if profile else [],
        "exclude": json.loads(profile.search_exclude_json or "[]") if profile else [],
        "locations": json.loads(profile.search_locations_json or "[]") if profile else [],
        "max_exp": int(profile.max_experience_years if profile and profile.max_experience_years is not None else 3),
        "base_min": float(profile.min_score if profile and profile.min_score is not None else 40),
        "excluded_domains": json.loads(profile.excluded_domains_json or "[]") if profile else [],
        "verify_mx": bool(profile.verify_mx) if profile else True,
        "regions": list(regions or []),
        "use_dedupe": use_dedupe,
        "applied_records": applied_records,
        "bounced_set": bounced_set,
    }


def evaluate_job_applyability(
    db: Session,
    user_id: int,
    profile: UserProfile | None,
    listing: JobListing,
    uj: UserJob | None = None,
    regions: list[str] | None = None,
    check_mx: bool | None = None,
    ctx: dict | None = None,
) -> dict:
    """Shared check deciding whether a skipped, failed, or re-scanned job is genuinely apply-able now."""
    from backend.services.matcher import extract_experience, matches_target_regions, score_job

    c = ctx if ctx is not None else _build_eval_ctx(db, user_id, profile, regions=regions)
    eff_regions = c["regions"] if ctx is not None else list(regions or c["regions"])
    use_mx = c["verify_mx"] if check_mx is None else bool(check_mx)

    if is_closed_job_posting(listing.title or "", listing.description or ""):
        return {"applyable": False, "channel": "", "reason": "closed_posting", "score": 0.0, "matched": [], "exp_label": ""}

    if eff_regions and not matches_target_regions(
        listing.location or "",
        description=listing.description or "",
        title=listing.title or "",
        regions=eff_regions,
        source=listing.source or "",
    ):
        return {"applyable": False, "channel": "", "reason": "outside_regions", "score": 0.0, "matched": [], "exp_label": ""}

    j_dict = {
        "source": listing.source or "",
        "title": listing.title or "",
        "company": listing.company or "",
        "location": listing.location or "",
        "description": listing.description or "",
        "email": (uj.email_override if uj else "") or listing.email or "",
    }
    sc, matched, exp_label = score_job(
        j_dict,
        c["skills"],
        c["titles"] or ["software engineer", "software developer", "developer"],
        c["exclude"],
        [] if eff_regions else c["locations"],
        max_exp=c["max_exp"],
    )
    if sc is None or float(sc) <= 0:
        return {"applyable": False, "channel": "", "reason": "excluded_or_non_matching", "score": 0.0, "matched": [], "exp_label": ""}

    sc_val = float(sc)
    exp_yrs, parsed_exp_lbl = extract_experience(j_dict)
    exp_lbl = exp_label or parsed_exp_lbl
    if c["max_exp"] <= 3 and exp_yrs > c["max_exp"]:
        return {"applyable": False, "channel": "", "reason": "experience_too_high", "score": sc_val, "matched": matched, "exp_label": exp_lbl}

    if c.get("use_dedupe") and _match_applied_record(listing, uj.email_override if uj else "", c.get("applied_records") or []):
        return {"applyable": False, "channel": "", "reason": "duplicate_cooldown", "score": sc_val, "matched": matched, "exp_label": exp_lbl}

    em = ((uj.email_override if uj else "") or listing.email or "").strip()
    em_low = em.lower()
    src_low = (listing.source or "").strip().lower()
    notes_str = (uj.notes if uj else "") or ""

    eff_email_min = max(15.0, min(float(c["base_min"]), 35.0) - (5.0 if src_low in _EMAIL_PARK_SOURCES else 0.0))
    has_valid_email = False
    if em_low and em_low not in c["bounced_set"]:
        ok_em, mx_reason = verify_email_deliverability(
            db, user_id, em, excluded_domains=c["excluded_domains"], check_mx=use_mx, allow_freemail=True
        )
        if ok_em and sc_val >= eff_email_min:
            has_valid_email = True
            return {
                "applyable": True,
                "channel": "email",
                "reason": "valid_hr_email",
                "score": sc_val,
                "matched": matched,
                "exp_label": exp_lbl,
                "email": em,
            }
        if not ok_em:
            if uj and uj.email_override and uj.email_override.strip().lower() == em_low:
                uj.email_override = ""
    elif not em_low and sc_val < c["base_min"]:
        return {"applyable": False, "channel": "", "reason": "low_score", "score": sc_val, "matched": matched, "exp_label": exp_lbl}

    if _is_real_external_form_url(src_low, listing.url or "", getattr(listing, "apply_url", "") or "", notes_str):
        notes_low = notes_str.lower()
        # Do not resurrect web-only links (or broken-MX skips) that the user explicitly skipped unless recovered from bounce/fallback
        manual_web_skip = (
            uj is not None
            and uj.status == "skip"
            and not has_valid_email
            and not any(
                tag in notes_low
                for tag in ("[auto-skipped:", "[auto-archived:", "[web-apply-fallback:", "[bounce-analyzed]")
            )
        )
        if manual_web_skip:
            return {"applyable": False, "channel": "", "reason": "manual_skip", "score": sc_val, "matched": matched, "exp_label": exp_lbl}
        if sc_val >= c["base_min"]:
            return {
                "applyable": True,
                "channel": "web",
                "reason": "external_portal",
                "score": sc_val,
                "matched": matched,
                "exp_label": exp_lbl,
                "email": "",
            }
        return {"applyable": False, "channel": "", "reason": "low_score", "score": sc_val, "matched": matched, "exp_label": exp_lbl}

    if sc_val < c["base_min"]:
        return {"applyable": False, "channel": "", "reason": "low_score", "score": sc_val, "matched": matched, "exp_label": exp_lbl}

    reason_key = "bounced_unrecoverable" if (uj and uj.status == "bounced") or em_low in c["bounced_set"] else "no_email_or_portal"
    return {"applyable": False, "channel": "", "reason": reason_key, "score": sc_val, "matched": matched, "exp_label": exp_lbl}


def record_dismissed_job(
    db: Session,
    user_id: int,
    listing: JobListing,
    reason: str,
    profile_sig: str,
) -> UserDismissedJob:
    existing = (
        db.query(UserDismissedJob)
        .filter(UserDismissedJob.user_id == user_id, UserDismissedJob.job_id == listing.id)
        .first()
    )
    em_snap = (listing.email or "").strip()[:255]
    aurl_snap = (getattr(listing, "apply_url", "") or "").strip()
    if existing:
        existing.reason = (reason or "")[:200]
        existing.email_snap = em_snap
        existing.apply_url_snap = aurl_snap
        existing.profile_sig = profile_sig[:64]
        existing.dismissed_at = utcnow()
        return existing
    row = UserDismissedJob(
        user_id=user_id,
        job_id=listing.id,
        reason=(reason or "")[:200],
        email_snap=em_snap,
        apply_url_snap=aurl_snap,
        profile_sig=profile_sig[:64],
    )
    db.add(row)
    return row


def recheck_skipped_and_failed_jobs(
    db: Session,
    user_id: int,
    profile: UserProfile | None,
    secrets_dict: dict | None = None,
    regions: list[str] | None = None,
    role: str = "",
    force: bool = False,
    allow_probe: bool = True,
    check_mx: bool | None = None,
) -> dict:
    """Within 24h, recheck skipped and failed jobs: promote apply-able ones back to 'new' and purge dead/unapply-able ones."""
    from collections import Counter

    ap_st = db.query(UserAutopilotState).filter(UserAutopilotState.user_id == user_id).first()
    if not ap_st:
        ap_st = UserAutopilotState(user_id=user_id)
        db.add(ap_st)
        safe_commit(db)

    now_dt = utcnow()
    if not force and (ap_st.last_recheck_at or "").strip():
        try:
            last_dt = datetime.fromisoformat(ap_st.last_recheck_at.strip())
            if (now_dt - last_dt).total_seconds() < 86400:
                return {
                    "due": False,
                    "checked": 0,
                    "recovered": 0,
                    "discarded": 0,
                    "recovered_ids": [],
                    "discard_reasons": {},
                    "last_recheck_at": ap_st.last_recheck_at,
                }
        except ValueError:
            pass

    eff_regions = list(regions) if regions is not None else json.loads(ap_st.regions_json or "[]")
    use_mx = (bool(profile.verify_mx) if profile else True) if check_mx is None else bool(check_mx)

    pre_bounced_ids = [
        r[0] for r in db.query(UserJob.id).filter(UserJob.user_id == user_id, UserJob.status == "bounced").all()
    ]
    # Run bounce recovery on bounced jobs first if probing allowed; include their IDs below so region/score filters still run
    if allow_probe and pre_bounced_ids:
        try:
            analyze_and_recover_bounced_jobs(db, user_id, profile, limit=40, force=True)
        except Exception:
            pass

    q_filter = UserJob.status.in_(("skip", "bounced"))
    if pre_bounced_ids:
        q_filter = or_(UserJob.status.in_(("skip", "bounced")), UserJob.id.in_(pre_bounced_ids))

    rows = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == user_id, q_filter)
        .order_by(UserJob.score.desc())
        .all()
    )
    ctx = _build_eval_ctx(db, user_id, profile, regions=eff_regions)
    prof_sig = compute_profile_match_sig(profile, eff_regions)

    checked = 0
    recovered_ids: list[int] = []
    discarded = 0
    bounced_kept = 0
    discard_reasons: Counter = Counter()
    probe_used = 0
    _MAX_PROBES = 15

    for uj, listing in rows:
        checked += 1
        ev = evaluate_job_applyability(
            db, user_id, profile, listing, uj=uj, regions=eff_regions, check_mx=use_mx, ctx=ctx
        )

        # Optionally try a fast HR email probe on qualifying URLs not probed yet
        if (
            not ev["applyable"]
            and allow_probe
            and probe_used < _MAX_PROBES
            and ev["reason"] in ("no_email_or_portal", "bounced_unrecoverable")
            and "[email-probe:" not in (uj.notes or "").lower()
            and (listing.source or "").lower() not in _MANUAL_PORTAL_ONLY_SOURCES
            and (getattr(listing, "apply_url", "") or listing.url or "").strip()
        ):
            probe_used += 1
            try:
                pdata = probe_hr_email_data(
                    getattr(listing, "apply_url", "") or listing.url or "",
                    listing.url or "",
                    listing.description or "",
                    listing.company or "",
                    False,
                )
                found_em = apply_probe_result_to_job(
                    db,
                    user_id,
                    uj,
                    listing,
                    pdata,
                    excluded_domains=ctx["excluded_domains"],
                    check_mx=use_mx,
                    mark_attempted=True,
                )
                if found_em:
                    ev = evaluate_job_applyability(
                        db, user_id, profile, listing, uj=uj, regions=eff_regions, check_mx=use_mx, ctx=ctx
                    )
            except Exception:
                pass

        if ev["applyable"]:
            if ev["channel"] == "web":
                # Clear bounced/stale email so classify_job_action routes to Manual Apply instead of Email Queue
                if uj.email_override and uj.email_override.strip().lower() in ctx["bounced_set"]:
                    uj.email_override = ""
                if listing.email and listing.email.strip().lower() in ctx["bounced_set"]:
                    listing.email = ""
            uj.status = "new"
            uj.score = ev["score"]
            uj.matched_skills_json = json.dumps(ev["matched"])
            if ev["exp_label"]:
                uj.exp_label = ev["exp_label"]
            uj.notes = _SKIP_NOISE_TAG_RE.sub("", uj.notes or "").strip()
            db.query(UserDismissedJob).filter(
                UserDismissedJob.user_id == user_id,
                UserDismissedJob.job_id == listing.id,
            ).delete(synchronize_session=False)
            recovered_ids.append(uj.id)
        else:
            if uj.status == "bounced":
                # Keep bounced record permanently per user in minimal compacted space & quarantine the bad email
                em_b = (uj.email_override or listing.email or "").strip().lower()
                if em_b:
                    quarantine_email(db, user_id, em_b, reason=uj.reply_subject or "bounced email")
                uj.notes = _SKIP_NOISE_TAG_RE.sub("", uj.notes or "").strip()
                compact_user_job_row(uj)
                bounced_kept += 1
            else:
                # Transition unapply-able skipped jobs through dismissal snapshot and remove bloated user_job
                uj.status = "skip"
                record_dismissed_job(db, user_id, listing, ev["reason"], prof_sig)
                discard_reasons[ev["reason"]] += 1
                discarded += 1
                db.delete(uj)

    ap_st.last_recheck_at = now_dt.isoformat(timespec="seconds")
    safe_commit(db)
    try:
        prune_compact_storage(db, user_id=user_id, force=False)
    except Exception:
        pass

    if recovered_ids:
        refresh_job_next_step_notes(db, user_id, only_replied=False)

    return {
        "due": True,
        "checked": checked,
        "recovered": len(recovered_ids),
        "discarded": discarded,
        "bounced_kept": bounced_kept,
        "recovered_ids": recovered_ids,
        "discard_reasons": dict(discard_reasons),
        "last_recheck_at": ap_st.last_recheck_at,
    }


_SYNCED_APPLIED_RE = re.compile(r"\s*\[Synced:\s*already applied[^\]]*\]", re.I)
_AUTO_DUP_SKIP_RE = re.compile(r"\s*\[Auto-Skipped:\s*(?:already applied|already contacted)[^\]]*\]", re.I)


def reconcile_queue_with_sent_history(db: Session, user_id: int) -> dict:
    """Cross-check queue against Sent Mail, synced DB history, and bounced emails using Job ID + posting date vs sent date."""
    records = _load_applied_records(db, user_id, days=15, sent_days=180, include_synced_user_jobs=False)
    bounced_set = {
        b[0].strip().lower()
        for b in db.query(BouncedEmail.email).filter(BouncedEmail.user_id == user_id).all()
        if b[0]
    }

    rows = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == user_id, UserJob.status.in_(["new", "applied", "skip"]))
        .all()
    )
    marked_applied = 0
    marked_bounced = 0
    restored_to_queue = 0
    checked = 0
    for uj, listing in rows:
        em = (uj.email_override or listing.email or "").strip().lower()
        notes_str = uj.notes or ""
        notes_low = notes_str.lower()

        if uj.status == "new":
            checked += 1
            dup = _match_applied_record(
                listing,
                uj.email_override or "",
                records,
                allow_cross_source_repost_block=True,
                respect_15d_for_inapp=False,
            )
            if dup:
                uj.status = "applied"
                if not uj.applied_at:
                    uj.applied_at = dup.get("sent_at") or utcnow()
                if "[Synced: already applied" not in notes_str:
                    uj.notes = (notes_str + " [Synced: already applied via mail/local history]").strip()
                marked_applied += 1
                continue

            if em and em in bounced_set:
                uj.status = "bounced"
                if "[MX-Guard" not in notes_str and "[Bounce" not in notes_str:
                    uj.notes = (notes_str + f" [Bounce-Blocked: {em} quarantined]").strip()
                compact_user_job_row(uj)
                marked_bounced += 1
            continue

        # Recover jobs previously misclassified by legacy email-only / blind role+company matching
        is_legacy_synced = uj.status == "applied" and "[synced: already applied" in notes_low and not (uj.message_id or "").strip()
        is_legacy_dup_skip = uj.status == "skip" and bool(_AUTO_DUP_SKIP_RE.search(notes_str))
        if is_legacy_synced or is_legacy_dup_skip:
            dup = _match_applied_record(
                listing,
                uj.email_override or "",
                records,
                allow_cross_source_repost_block=True,
                respect_15d_for_inapp=False if is_legacy_synced else True,
            )
            if not dup:
                uj.status = "new"
                if is_legacy_synced:
                    uj.applied_at = None
                    uj.notes = _SYNCED_APPLIED_RE.sub("", notes_str).strip()
                else:
                    uj.notes = _AUTO_DUP_SKIP_RE.sub("", notes_str).strip()
                restored_to_queue += 1

    # Un-dismiss any new Job ID previously purged under legacy duplicate_cooldown
    dismissed_dups = (
        db.query(UserDismissedJob, JobListing)
        .join(JobListing, UserDismissedJob.job_id == JobListing.id)
        .filter(UserDismissedJob.user_id == user_id, UserDismissedJob.reason == "duplicate_cooldown")
        .all()
    )
    cleared_dismissed = 0
    for d_row, d_listing in dismissed_dups:
        if not _match_applied_record(d_listing, "", records, allow_cross_source_repost_block=True, respect_15d_for_inapp=True):
            db.delete(d_row)
            cleared_dismissed += 1

    if marked_applied or marked_bounced or restored_to_queue or cleared_dismissed:
        safe_commit(db)
    return {
        "marked_applied": marked_applied,
        "marked_bounced": marked_bounced,
        "restored_to_queue": restored_to_queue,
        "cleared_dismissed": cleared_dismissed,
        "checked": checked,
    }


_APP_SUBJECT_HINT_RE = re.compile(
    r"(?:application|applying|resume|cv|candidate|developer|engineer|programmer|intern|analyst|opening|position|job|role)",
    re.I,
)


def _clean_parsed_role(raw_role: str) -> str:
    r = (raw_role or "").strip()
    r = re.sub(r"^(?:the|an?|application\s+for)\s+", "", r, flags=re.I).strip()
    r = re.sub(r"\s+(?:role|position|opening|vacancy|job)\s*$", "", r, flags=re.I).strip()
    return r[:200]


def _parse_sent_subject_hint(subject: str) -> tuple[str, str]:
    """Extract optional (company_hint, role_hint) from all PingHR and manual outreach subject formats."""
    s = (subject or "").strip()
    if not s:
        return "", ""
    s_clean = re.sub(r"^(?:re|fwd?)\s*:\s*", "", s, flags=re.I).strip()
    comp = ""
    role = ""

    # Strip leading "<Name> | " (Pattern 1: "Applicant | Python Developer at Acme Corp")
    m_pipe = re.match(r"^[^|\n]{2,45}\|\s*(.+)$", s_clean)
    body_subj = m_pipe.group(1).strip() if m_pipe else s_clean

    m_at = re.search(r"^(?:application\s+(?:for|to)\s+)?(.+?)\s+(?:at|@)\s+([^—|\-\n(]+)", body_subj, re.I)
    if m_at:
        role = m_at.group(1).strip()
        comp = m_at.group(2).strip()
    else:
        # Pattern 0: "Application for Python Dev — Applicant Name (Python & React)"
        m_for = re.search(r"^application(?:\s+for)?\s*[:\-]?\s*([^—|\n]+)", s_clean, re.I)
        # Pattern 2: "Python & FastAPI Candidate for Python Developer — Applicant Name"
        m_cand = re.search(r"^.+?\bcandidate\s+for\s+([^—|\n]+)", s_clean, re.I)
        # Pattern 4: "Python Developer Applicant (Python, React) — Applicant Name"
        m_app = re.search(r"^(.+?)\s+applicant(?:\s*\([^)]*\))?(?:\s*[—|\-].*)?$", s_clean, re.I)
        # Pattern 5: "Applicant Name — Python Developer (proj)"
        m_dash = re.search(r"^[^—\n]{2,40}\s+—\s+([^(—\n]+)", s_clean)
        if m_for:
            role = m_for.group(1).strip()
        elif m_cand:
            role = m_cand.group(1).strip()
        elif m_app:
            role = m_app.group(1).strip()
        elif m_dash:
            cand_r = m_dash.group(1).strip()
            if _APP_SUBJECT_HINT_RE.search(cand_r):
                role = cand_r
    return comp[:160], _clean_parsed_role(role)


def _parse_sent_email_hints(subject: str, body: str = "", header_ref: str = "") -> tuple[str, str, str]:
    """Extract (company_hint, role_hint, job_ref) from Sent Mail subject, body snippet, and headers."""
    comp, role = _parse_sent_subject_hint(subject)
    job_ref = _extract_job_ref_from_email(subject, body, header_ref)
    b = (body or "").strip()
    if b:
        if not role:
            for rx in (
                r"\babout\s+the\s+(.{2,90}?)\s+(?:role|opening|position)\s+at\b",
                r"\binterested\s+in\s+(?:the\s+)?(.{2,90}?)\s+at\b",
                r"\bapplying\s+for\s+(?:the\s+)?(.{2,90}?)\s+at\b",
                r"\bhiring\s+for\s+(.{2,90}?)\s*[—\-–]",
                r"\bapplication\s+for\s+(?:the\s+)?(.{2,90}?)\s+(?:opening|role|position)\b",
            ):
                m_r = re.search(rx, b, re.I)
                if m_r:
                    role = _clean_parsed_role(m_r.group(1))
                    if role:
                        break
        if not comp:
            for rx in (
                r"\b(?:hi|hello|dear)\s+([A-Za-z0-9][A-Za-z0-9 &.,'-]{1,70}?)\s+(?:hiring|recruitment|talent)\s+team\b",
                r"\b(?:role|opening|position)\s+at\s+([A-Za-z0-9][A-Za-z0-9 &.,'-]{1,70}?)(?:\.|,|\n|\s+—)",
                r"\bjoining\s+([A-Za-z0-9][A-Za-z0-9 &.,'-]{1,70}?)(?:\.|,|\n|$)",
                r"\bsaw\s+([A-Za-z0-9][A-Za-z0-9 &.,'-]{1,70}?)\s+is\s+hiring\b",
            ):
                m_c = re.search(rx, b, re.I)
                if m_c:
                    c_cand = m_c.group(1).strip().rstrip(".,;:-")
                    if c_cand.lower() not in ("your", "the", "a", "this", "our", "your team"):
                        comp = c_cand[:160]
                        break
    return comp[:160], _clean_parsed_role(role), job_ref[:255]


def _unquote_imap_mailbox(name: str) -> str:
    s = (name or "").strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1].replace("\\\\", "\\").replace('\\"', '"')
    return s


def _quote_imap_mailbox(name: str) -> str:
    """Wrap mailbox names in RFC 3501 quotes because imaplib sends raw unquoted strings to EXAMINE/SELECT."""
    inner = _unquote_imap_mailbox(name)
    if not inner:
        return ""
    escaped = inner.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _find_sent_mailbox(mail) -> str:
    """Locate the user's Sent mailbox cleanly across Gmail, Outlook, Yahoo, and generic IMAP servers."""
    candidates: list[str] = []
    try:
        st, boxes = mail.list()
        if st == "OK" and boxes:
            for b in boxes:
                raw_name = ""
                if isinstance(b, tuple) and len(b) >= 2:
                    flags_part = b[0].decode("utf-8", errors="ignore") if isinstance(b[0], bytes) else str(b[0])
                    if re.search(r"\\Sent\b", flags_part, re.I):
                        raw_name = b[1].decode("utf-8", errors="ignore") if isinstance(b[1], bytes) else str(b[1])
                else:
                    line = b.decode("utf-8", errors="ignore") if isinstance(b, bytes) else str(b)
                    if re.search(r"\\Sent\b", line, re.I):
                        m = (
                            re.search(r'\)\s+(?:"[^"]*"|NIL|\S+)\s+(.+?)\s*$', line)
                            or re.search(r'"([^"]+)"\s*$', line)
                            or re.search(r"(\S+)\s*$", line)
                        )
                        if m:
                            raw_name = m.group(1)
                clean = _unquote_imap_mailbox(raw_name)
                if clean and clean not in candidates:
                    candidates.append(clean)
    except Exception:
        pass
    for fallback in ("[Gmail]/Sent Mail", "[Google Mail]/Sent Mail", "Sent", "Sent Items", "Sent Messages", "INBOX.Sent"):
        if fallback not in candidates:
            candidates.append(fallback)
    for candidate in candidates:
        try:
            st, _ = mail.select(_quote_imap_mailbox(candidate), readonly=True)
            if st == "OK":
                return candidate
        except Exception:
            continue
    return ""


def _parse_sent_dt(raw_dt: str) -> datetime:
    if not raw_dt:
        return utcnow()
    try:
        dt = parsedate_to_datetime(raw_dt)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(str(raw_dt).strip().replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    except Exception:
        return utcnow()


def _decode_imap_body_snippet(raw_part: bytes) -> str:
    if not raw_part:
        return ""
    sample = raw_part[:3200]
    # Decode quoted-printable artifacts (=20, =\r\n) without fetching full PDF attachments
    if b"=20" in sample or b"=\r\n" in sample or b"=\n" in sample:
        try:
            sample = quopri.decodestring(sample)
        except Exception:
            pass
    txt = sample.decode("utf-8", "replace")
    if "<html" in txt.lower() or "<div" in txt.lower() or "<p>" in txt.lower():
        txt = strip_html(txt)
    # Strip any MIME boundary noise and collapse whitespace
    txt = re.sub(r"--[A-Za-z0-9_=.-]{8,}", " ", txt)
    txt = re.sub(r"Content-(?:Type|Transfer-Encoding|Disposition):[^\r\n]+", " ", txt, flags=re.I)
    return re.sub(r"\s+", " ", txt).strip()[:2200]


def _imap_batch_fetch(mail, uid_list: list[bytes], fetch_spec: str, chunk_size: int = 80) -> dict[int, bytes]:
    """Fetch an IMAP spec across many UIDs in batches; falls back cleanly for single-UID mocks."""
    out: dict[int, bytes] = {}
    if not uid_list:
        return out
    for i in range(0, len(uid_list), chunk_size):
        chunk = uid_list[i : i + chunk_size]
        uid_arg = chunk[0] if len(chunk) == 1 else b",".join(chunk)
        st, resp = mail.uid("fetch", uid_arg, fetch_spec)
        if st != "OK" or not resp:
            continue
        parsed_any = False
        for idx, item in enumerate(resp):
            if not (isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes)):
                continue
            meta = item[0] if isinstance(item[0], bytes) else b""
            m_uid = re.search(rb"\bUID\s+(\d+)\b", meta, re.I)
            if not m_uid and idx + 1 < len(resp) and isinstance(resp[idx + 1], bytes):
                m_uid = re.search(rb"\bUID\s+(\d+)\b", resp[idx + 1], re.I)
            if m_uid:
                out[int(m_uid.group(1))] = item[1]
                parsed_any = True
            elif len(chunk) == 1:
                out[int(chunk[0])] = item[1]
                parsed_any = True
        if not parsed_any and len(chunk) > 1:
            for single_uid in chunk:
                st_s, resp_s = mail.uid("fetch", single_uid, fetch_spec)
                if st_s == "OK" and resp_s and isinstance(resp_s[0], tuple) and isinstance(resp_s[0][1], bytes):
                    out[int(single_uid)] = resp_s[0][1]
    return out


def _ingest_sent_message_record(
    db: Session,
    user_id: int,
    user_email_low: str,
    recips: list[str],
    subject: str,
    body_txt: str,
    header_ref: str,
    sent_dt: datetime,
    queued_emails: set[str],
    existing_keys: set[str],
    seen_hashes: set[str] | None = None,
) -> int:
    comp_hint, role_hint, job_ref = _parse_sent_email_hints(subject, body_txt, header_ref)
    looks_like_job = bool(_APP_SUBJECT_HINT_RE.search(f"{subject}\n{body_txt[:400]}") or job_ref)
    added = 0
    for rec_em in recips:
        if not rec_em or rec_em == user_email_low or "@" not in rec_em:
            continue
        dom = rec_em.split("@")[-1]
        if dom in _FREEMAIL_DOMAINS and not (looks_like_job or rec_em in queued_emails):
            continue
        if record_sent_recipient(
            db,
            user_id,
            email_addr=rec_em,
            company=comp_hint,
            title=role_hint,
            source_tag="sent_mail",
            sent_at=sent_dt,
            job_key=job_ref,
            seen_keys=existing_keys,
        ):
            added += 1
        _record_sent_hash(db, user_id, subject, body_txt[:600], seen_hashes=seen_hashes, commit=False)
    return added


def _finalize_sent_sync_result(
    db: Session,
    user_id: int,
    mailbox: str,
    scanned: int,
    added: int,
    incremental: bool = False,
) -> dict:
    ap_st = db.query(UserAutopilotState).filter(UserAutopilotState.user_id == user_id).first()
    if ap_st:
        ap_st.last_sent_synced_at = utcnow().isoformat(timespec="seconds")
    safe_commit(db)
    rec = reconcile_queue_with_sent_history(db, user_id)
    return {
        "mailbox": mailbox,
        "scanned_sent": scanned,
        "new_sent_recipients": added,
        "queue_marked_applied": rec["marked_applied"],
        "queue_marked_bounced": rec["marked_bounced"],
        "queue_restored": rec["restored_to_queue"],
        "incremental": incremental,
    }


def _sync_sent_via_gmail_oauth(
    db: Session,
    user_id: int,
    profile: UserProfile,
    secrets_dict: dict,
    days: int,
    queued_emails: set[str],
    existing_keys: set[str],
    seen_hashes: set[str] | None = None,
    max_uids: int = 250,
    time_budget_sec: float = 15.0,
) -> dict:
    t_start = time.monotonic()
    access_token, tok = _ensure_gmail_oauth_access_token(db, user_id, secrets_dict)
    user_em = (tok.get("email") or profile.smtp_user or profile.contact_email or "").strip().lower()
    after_ts = max(0, int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp()))
    query = f"in:sent after:{after_ts}"
    limit_msgs = max(20, min(250, int(max_uids or 200)))

    try:
        listed = _gmail_api_http(access_token, f"messages?q={urllib.parse.quote(query)}&maxResults={limit_msgs}", method="GET")
    except RuntimeError as exc:
        if "HTTP 401" in str(exc):
            access_token, tok = _ensure_gmail_oauth_access_token(db, user_id, secrets_dict, force_refresh=True)
            listed = _gmail_api_http(access_token, f"messages?q={urllib.parse.quote(query)}&maxResults={limit_msgs}", method="GET")
        else:
            raise

    msg_ids = [m["id"] for m in (listed.get("messages") or []) if m.get("id")][:limit_msgs]
    scanned = 0
    added = 0
    hdr_qs = "&".join(f"metadataHeaders={h}" for h in ("To", "Cc", "Subject", "Date", "Message-Id"))

    def _fetch_sent_meta(mid: str) -> dict | None:
        if (time.monotonic() - t_start) > time_budget_sec:
            return None
        try:
            return _gmail_api_http(access_token, f"messages/{urllib.parse.quote(mid)}?format=metadata&{hdr_qs}", method="GET")
        except Exception:
            return None

    if msg_ids:
        with ThreadPoolExecutor(max_workers=min(6, len(msg_ids))) as pool:
            meta_msgs = list(pool.map(_fetch_sent_meta, msg_ids))
        for item in meta_msgs:
            if not item or not isinstance(item, dict):
                continue
            scanned += 1
            hmap = _gmail_headers_map(item.get("payload"))
            to_raw = f"{hmap.get('to', '')}, {hmap.get('cc', '')}"
            recips = [addr.strip().lower() for _, addr in email_pkg.utils.getaddresses([to_raw]) if addr and "@" in addr]
            if not recips:
                continue
            subj = str(hmap.get("subject") or "")
            snippet = str(item.get("snippet") or "")
            mid_hdr = str(hmap.get("message-id") or "")
            sent_dt = _parse_sent_dt(str(hmap.get("date") or ""))
            added += _ingest_sent_message_record(
                db, user_id, user_em, recips, subj, snippet, mid_hdr, sent_dt, queued_emails, existing_keys, seen_hashes=seen_hashes
            )

    return _finalize_sent_sync_result(db, user_id, "Gmail OAuth (Sent)", scanned, added, incremental=False)


def _sync_sent_via_gmail_bridge(
    db: Session,
    user_id: int,
    profile: UserProfile,
    bridge_url: str,
    days: int,
    queued_emails: set[str],
    existing_keys: set[str],
    seen_hashes: set[str] | None = None,
) -> dict:
    res = _https_email_request(bridge_url, {}, payload={"action": "list_sent", "days": days})
    if not res.get("ok") or not isinstance(res.get("messages"), list):
        raise RuntimeError(
            res.get("error")
            or "Gmail Apps Script bridge does not support 'list_sent' yet — update the script or connect Gmail with OAuth in Settings."
        )
    user_em = (res.get("email") or profile.smtp_user or profile.contact_email or "").strip().lower()
    scanned = 0
    added = 0
    for item in res["messages"]:
        if not isinstance(item, dict):
            continue
        scanned += 1
        to_raw = f"{item.get('to', '')}, {item.get('cc', '')}"
        recips = [addr.strip().lower() for _, addr in email_pkg.utils.getaddresses([to_raw]) if addr and "@" in addr]
        if not recips:
            continue
        subj = str(item.get("subject") or "")
        body = str(item.get("body") or item.get("body_snippet") or "")
        sent_dt = _parse_sent_dt(str(item.get("date") or ""))
        added += _ingest_sent_message_record(
            db, user_id, user_em, recips, subj, body, "", sent_dt, queued_emails, existing_keys, seen_hashes=seen_hashes
        )
    return _finalize_sent_sync_result(db, user_id, "Gmail Apps Script (Sent)", scanned, added, incremental=False)


def sync_user_sent_mail(
    db: Session,
    user_id: int,
    profile: UserProfile,
    secrets_dict: dict,
    days: int = 180,
    incremental: bool = False,
    max_uids: int = 450,
    time_budget_sec: float = 15.0,
) -> dict:
    """Scan Sent Mail via Gmail OAuth REST API, fast batched IMAP, or Gmail Apps Script fallback."""
    t_start = time.monotonic()
    user = (profile.smtp_user or profile.contact_email or "").strip()
    pwd = (secrets_dict.get("smtp_password") or "").replace(" ", "").strip()
    bridge_url = (secrets_dict.get("gmail_bridge_url") or "").strip()
    pref = (getattr(profile, "email_provider", "auto") or "auto").strip().lower()
    use_gmail_oauth = has_gmail_oauth_credentials(secrets_dict) and (pref in ("auto", "gmail_oauth") or not (user and pwd))

    existing_keys = {
        r[0] for r in db.query(SentRecipient.dedupe_key).filter(SentRecipient.user_id == user_id).all()
    }
    seen_hashes = {
        r[0] for r in db.query(SentHash.hash_val).filter(SentHash.user_id == user_id).all()
    }
    queued_emails = {
        (uj.email_override or l.email or "").strip().lower()
        for uj, l in db.query(UserJob, JobListing).join(JobListing, UserJob.job_id == JobListing.id).filter(UserJob.user_id == user_id).all()
        if (uj.email_override or l.email or "").strip()
    }

    if use_gmail_oauth:
        return _sync_sent_via_gmail_oauth(
            db, user_id, profile, secrets_dict, days, queued_emails, existing_keys,
            seen_hashes=seen_hashes, max_uids=max_uids, time_budget_sec=time_budget_sec,
        )

    if not (user and pwd):
        if bridge_url.startswith("https://"):
            return _sync_sent_via_gmail_bridge(db, user_id, profile, bridge_url, days, queued_emails, existing_keys, seen_hashes=seen_hashes)
        raise RuntimeError("Sent mail sync not configured: connect Gmail (1-click) or save your Email & App Password in Settings & Keys.")

    smtp_host = profile.smtp_host or "smtp.gmail.com"
    imap_host = profile.imap_host or ("imap.gmail.com" if "gmail" in smtp_host else smtp_host.replace("smtp.", "imap.", 1))
    imap_port = int(profile.imap_port or 993)

    ap_st = db.query(UserAutopilotState).filter(UserAutopilotState.user_id == user_id).first()
    if not ap_st:
        ap_st = UserAutopilotState(user_id=user_id)
        db.add(ap_st)
        safe_commit(db)

    stored_uidv = (getattr(ap_st, "sent_uid_validity", "") or "").strip()
    last_sent_uid = int(getattr(ap_st, "last_sent_uid", 0) or 0)
    since_str = (date.today() - timedelta(days=days)).strftime("%d-%b-%Y")

    scanned = 0
    added_recipients = 0
    mailbox_used = ""
    use_uid_delta = False

    with imaplib.IMAP4_SSL(imap_host, imap_port, timeout=12) as mail:
        mail.login(user, pwd)
        mailbox_used = _find_sent_mailbox(mail)
        if not mailbox_used:
            raise RuntimeError("Could not locate Sent folder on IMAP server.")
        st_sel, _ = mail.select(_quote_imap_mailbox(mailbox_used), readonly=True)
        if st_sel != "OK":
            raise RuntimeError(f"Could not open Sent folder {mailbox_used}.")

        uidv = ""
        try:
            _, uv_list = mail.response("UIDVALIDITY")
            if uv_list and uv_list[0]:
                uidv = uv_list[0].decode("ascii", errors="ignore").strip()
        except Exception:
            uidv = ""

        use_uid_delta = bool(incremental and last_sent_uid > 0 and (not uidv or not stored_uidv or uidv == stored_uidv))
        if use_uid_delta:
            status, data = mail.uid("search", None, f"UID {last_sent_uid + 1}:*")
        else:
            status, data = mail.uid("search", None, f'(SINCE "{since_str}")')

        raw_uids = [u for u in (data[0].split() if status == "OK" and data and data[0] else []) if u.isdigit()]
        cap = max(10, int(max_uids or 450))
        if use_uid_delta:
            uids = [u for u in raw_uids if int(u) > last_sent_uid][-cap:]
        else:
            uids = raw_uids[-cap:]

        max_seen_uid = last_sent_uid
        if uids:
            hdr_map = _imap_batch_fetch(
                mail,
                uids,
                "(UID BODY.PEEK[HEADER.FIELDS (TO CC SUBJECT DATE MESSAGE-ID X-PINGHR-JOB)])",
                chunk_size=80,
            )
            parsed_entries: list[tuple[bytes, int, str, datetime, str, list[str], bool]] = []
            body_fetch_uids: list[bytes] = []
            for uid_b in uids:
                uid_int = int(uid_b)
                if uid_int > max_seen_uid:
                    max_seen_uid = uid_int
                raw_hdr = hdr_map.get(uid_int)
                if not raw_hdr:
                    continue
                scanned += 1
                hdr_msg = email_pkg.message_from_bytes(raw_hdr)
                subject = _decode_mime(hdr_msg.get("Subject", ""))
                sent_dt = _parse_sent_dt(hdr_msg.get("Date", ""))
                header_ref = (hdr_msg.get("X-PingHR-Job", "") or "").strip()

                to_raw = f"{hdr_msg.get('To', '')}, {hdr_msg.get('Cc', '')}"
                recips = [addr.strip().lower() for _, addr in email_pkg.utils.getaddresses([to_raw]) if addr and "@" in addr]
                recips = [r for r in recips if r != user.lower()]
                if not recips:
                    continue

                subj_job_hint = bool(_APP_SUBJECT_HINT_RE.search(subject) or header_ref)
                any_queued = any(r in queued_emails for r in recips)
                any_non_free = any((r.split("@")[-1] not in _FREEMAIL_DOMAINS) for r in recips)
                if not (subj_job_hint or any_queued or any_non_free):
                    continue
                parsed_entries.append((uid_b, uid_int, subject, sent_dt, header_ref, recips, True))
                body_fetch_uids.append(uid_b)

            body_map: dict[int, bytes] = {}
            if body_fetch_uids and (time.monotonic() - t_start) < max(2.0, time_budget_sec - 2.0):
                # Fetch first text part / snippet only (never download attachments via BODY.PEEK[])
                body_map = _imap_batch_fetch(mail, body_fetch_uids, "(UID BODY.PEEK[TEXT]<0.2500>)", chunk_size=35)

            for _, uid_int, subject, sent_dt, header_ref, recips, _ in parsed_entries:
                body_txt = _decode_imap_body_snippet(body_map.get(uid_int, b""))
                added_recipients += _ingest_sent_message_record(
                    db,
                    user_id,
                    user.lower(),
                    recips,
                    subject,
                    body_txt,
                    header_ref,
                    sent_dt,
                    queued_emails,
                    existing_keys,
                    seen_hashes=seen_hashes,
                )

    if max_seen_uid > last_sent_uid:
        ap_st.last_sent_uid = max_seen_uid
    if uidv:
        ap_st.sent_uid_validity = uidv[:32]
    ap_st.last_sent_synced_at = utcnow().isoformat(timespec="seconds")
    safe_commit(db)
    rec = reconcile_queue_with_sent_history(db, user_id)
    return {
        "mailbox": mailbox_used,
        "scanned_sent": scanned,
        "new_sent_recipients": added_recipients,
        "queue_marked_applied": rec["marked_applied"],
        "queue_marked_bounced": rec["marked_bounced"],
        "queue_restored": rec["restored_to_queue"],
        "incremental": use_uid_delta,
    }


def maybe_sync_user_sent_mail(
    db: Session,
    user_id: int,
    profile: UserProfile | None,
    secrets_dict: dict | None,
    min_interval_sec: int = 60,
    days: int = 90,
    max_uids: int = 120,
    time_budget_sec: float = 6.0,
) -> dict | None:
    """Best-effort throttled incremental Gmail Sent Mail sync for Fetch, Autopilot, and Send-Now."""
    if not profile or not secrets_dict:
        return None
    has_imap = bool((profile.smtp_user or profile.contact_email or "").strip() and (secrets_dict.get("smtp_password") or "").strip())
    has_oauth = has_gmail_oauth_credentials(secrets_dict)
    has_bridge = bool((secrets_dict.get("gmail_bridge_url") or "").strip().startswith("https://"))
    if not (has_oauth or has_imap or has_bridge):
        return None
    ap_st = db.query(UserAutopilotState).filter(UserAutopilotState.user_id == user_id).first()
    if ap_st and (getattr(ap_st, "last_sent_synced_at", "") or "").strip():
        try:
            last_dt = datetime.fromisoformat(ap_st.last_sent_synced_at.strip())
            if (utcnow() - last_dt).total_seconds() < min_interval_sec:
                return None
        except Exception:
            pass
    try:
        return sync_user_sent_mail(
            db,
            user_id,
            profile,
            secrets_dict,
            days=days,
            incremental=True,
            max_uids=max_uids,
            time_budget_sec=time_budget_sec,
        )
    except Exception:
        return None
