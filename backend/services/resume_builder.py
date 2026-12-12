import io
import json
import re
import urllib.parse
import urllib.request
from typing import Any

from backend.models import UserProfile
from backend.services.ats_checker import analyze_resume_ats
from backend.services.matcher import find_skills, get_profile_skills

VALID_TEMPLATES = ("modern", "classic", "minimal")
DEFAULT_ACCENT = "#1e3a8a"

_SECTION_HEADERS = {
    "summary": re.compile(
        r"^(?:professional\s+summary|executive\s+summary|summary|profile|about\s+me|objective|career\s+objective)$",
        re.I,
    ),
    "skills": re.compile(
        r"^(?:technical\s+skills|core\s+skills|skills|technologies|tech\s+stack|skills\s*&\s*tools|competencies|key\s+skills)$",
        re.I,
    ),
    "experience": re.compile(
        r"^(?:work\s+experience|professional\s+experience|experience|employment\s+history|employment|internships?|career\s+history)$",
        re.I,
    ),
    "projects": re.compile(
        r"^(?:projects?|key\s+projects?|personal\s+projects?|selected\s+projects?|academic\s+projects?|notable\s+projects?)$",
        re.I,
    ),
    "education": re.compile(
        r"^(?:education|academic\s+background|academics|qualifications?|education\s*&\s*training)$",
        re.I,
    ),
    "certifications": re.compile(
        r"^(?:certifications?|licenses?\s*&\s*certifications?|awards?\s*&\s*certifications?|achievements?|honors?|courses?)$",
        re.I,
    ),
}

_DATE_RANGE_RE = re.compile(
    r"((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{4}|\d{1,2}/\d{4}|\b(?:19|20)\d{2})\s*(?:[-–—to]+)\s*((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{4}|\d{1,2}/\d{4}|\b(?:19|20)\d{2}|Present|Current|Now)",
    re.I,
)

_BULLET_PREFIX_RE = re.compile(r"^[•\-*–—◦▪►●]+\s+")

_PASSIVE_REWRITES = [
    (re.compile(r"^(?:i\s+)?was\s+responsible\s+for\s+", re.I), "Led "),
    (re.compile(r"^(?:i\s+)?responsible\s+for\s+", re.I), "Owned "),
    (re.compile(r"^(?:i\s+)?worked\s+on\s+", re.I), "Built "),
    (re.compile(r"^(?:i\s+)?helped\s+(?:to\s+|with\s+)?", re.I), "Collaborated to deliver "),
    (re.compile(r"^(?:i\s+)?assisted\s+(?:in|with)\s+", re.I), "Supported "),
    (re.compile(r"^(?:i\s+)?participated\s+in\s+", re.I), "Contributed to "),
    (re.compile(r"^(?:i\s+)?handled\s+", re.I), "Managed "),
    (re.compile(r"^(?:i\s+)?made\s+", re.I), "Engineered "),
    (re.compile(r"^(?:i\s+)?used\s+", re.I), "Leveraged "),
    (re.compile(r"^i\s+", re.I), ""),
]


def _clean_str(val: Any, max_len: int = 2000) -> str:
    if val is None:
        return ""
    return str(val).strip()[:max_len]


def _clean_hex_color(color: Any) -> str:
    s = _clean_str(color, 16)
    if re.fullmatch(r"#[0-9a-fA-F]{6}", s):
        return s.lower()
    return DEFAULT_ACCENT


def normalize_draft(raw: dict | None) -> dict:
    data = raw if isinstance(raw, dict) else {}
    template = _clean_str(data.get("template"), 20).lower()
    if template not in VALID_TEMPLATES:
        template = "modern"

    personal_in = data.get("personal") if isinstance(data.get("personal"), dict) else {}
    raw_links = personal_in.get("links")
    if isinstance(raw_links, str):
        links = [x.strip() for x in re.split(r"[\n,|]+", raw_links) if x.strip()]
    elif isinstance(raw_links, list):
        links = [_clean_str(x, 300) for x in raw_links if _clean_str(x, 300)]
    else:
        links = []

    personal = {
        "full_name": _clean_str(personal_in.get("full_name"), 150),
        "headline": _clean_str(personal_in.get("headline"), 200),
        "email": _clean_str(personal_in.get("email"), 200),
        "phone": _clean_str(personal_in.get("phone"), 60),
        "location": _clean_str(personal_in.get("location"), 150),
        "links": links[:8],
    }

    skills_out = []
    for grp in (data.get("skills") or []):
        if isinstance(grp, str):
            items = [x.strip() for x in grp.split(",") if x.strip()]
            if items:
                skills_out.append({"category": "Technical Skills", "items": items})
        elif isinstance(grp, dict):
            cat = _clean_str(grp.get("category"), 100) or "Technical Skills"
            raw_items = grp.get("items")
            if isinstance(raw_items, str):
                items = [x.strip() for x in re.split(r"[,;\n]+", raw_items) if x.strip()]
            elif isinstance(raw_items, list):
                items = [_clean_str(x, 80) for x in raw_items if _clean_str(x, 80)]
            else:
                items = []
            # Keep group even if items empty when user is actively editing, unless both empty
            if cat or items:
                skills_out.append({"category": cat, "items": list(dict.fromkeys(items))[:40]})

    experience_out = []
    for item in (data.get("experience") or []):
        if not isinstance(item, dict):
            continue
        raw_bullets = item.get("bullets") or []
        if isinstance(raw_bullets, str):
            bullets = [_BULLET_PREFIX_RE.sub("", b.strip()) for b in raw_bullets.splitlines() if b.strip()]
        else:
            bullets = [_BULLET_PREFIX_RE.sub("", _clean_str(b, 600)) for b in raw_bullets if _clean_str(b, 600)]
        experience_out.append({
            "role": _clean_str(item.get("role"), 160),
            "company": _clean_str(item.get("company"), 160),
            "location": _clean_str(item.get("location"), 120),
            "start": _clean_str(item.get("start"), 50),
            "end": _clean_str(item.get("end"), 50),
            "bullets": bullets[:15],
        })

    projects_out = []
    for item in (data.get("projects") or []):
        if not isinstance(item, dict):
            continue
        raw_bullets = item.get("bullets") or []
        if isinstance(raw_bullets, str):
            bullets = [_BULLET_PREFIX_RE.sub("", b.strip()) for b in raw_bullets.splitlines() if b.strip()]
        else:
            bullets = [_BULLET_PREFIX_RE.sub("", _clean_str(b, 600)) for b in raw_bullets if _clean_str(b, 600)]
        projects_out.append({
            "name": _clean_str(item.get("name"), 160),
            "tech": _clean_str(item.get("tech"), 220),
            "link": _clean_str(item.get("link"), 300),
            "bullets": bullets[:12],
        })

    education_out = []
    for item in (data.get("education") or []):
        if not isinstance(item, dict):
            continue
        education_out.append({
            "degree": _clean_str(item.get("degree"), 200),
            "school": _clean_str(item.get("school"), 200),
            "location": _clean_str(item.get("location"), 120),
            "dates": _clean_str(item.get("dates"), 60),
            "details": _clean_str(item.get("details"), 400),
        })

    certs_out = []
    for item in (data.get("certifications") or []):
        if isinstance(item, str) and item.strip():
            certs_out.append({"name": item.strip()[:200], "issuer": "", "date": ""})
        elif isinstance(item, dict):
            certs_out.append({
                "name": _clean_str(item.get("name"), 200),
                "issuer": _clean_str(item.get("issuer"), 160),
                "date": _clean_str(item.get("date"), 50),
            })

    return {
        "template": template,
        "accent_color": _clean_hex_color(data.get("accent_color")),
        "personal": personal,
        "summary": _clean_str(data.get("summary"), 2500),
        "skills": skills_out[:12],
        "experience": experience_out[:15],
        "projects": projects_out[:15],
        "education": education_out[:8],
        "certifications": certs_out[:15],
    }


def _match_section_heading(line: str) -> str | None:
    cleaned = re.sub(r"[:\-–—|_•*#]+$", "", line.strip()).strip()
    cleaned = re.sub(r"^#+\s*", "", cleaned).strip()
    if not cleaned or len(cleaned) > 48:
        return None
    for sec, pat in _SECTION_HEADERS.items():
        if pat.fullmatch(cleaned):
            return sec
    return None


def _split_role_company(line: str) -> tuple[str, str, str, str]:
    start, end = "", ""
    m = _DATE_RANGE_RE.search(line)
    rest = line
    if m:
        start, end = m.group(1).strip(), m.group(2).strip()
        rest = (line[:m.start()] + " " + line[m.end():]).strip(" |,-–—")
    parts = [p.strip() for p in re.split(r"\s+[|@–—]\s+|\s+at\s+", rest, maxsplit=1) if p.strip()]
    if len(parts) == 2:
        return parts[0], parts[1], start, end
    if "," in rest and len(rest.split(",")) == 2:
        a, b = [x.strip() for x in rest.split(",", 1)]
        return a, b, start, end
    return rest.strip(), "", start, end


def parse_resume_to_draft(profile: UserProfile) -> dict:
    """Auto-import a structured ResumeDraft from UserProfile + extracted resume_text + GitHub."""
    txt = (profile.resume_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]

    # Contact info from profile, with regex fallback from resume text
    email = (profile.contact_email or "").strip()
    if not email and txt:
        em = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", txt)
        if em:
            email = em.group(0)

    phone = (profile.phone or "").strip()
    if not phone and txt:
        ph = re.search(r"(?:\+?\d[\d\s\-().]{7,}\d)", txt)
        if ph:
            phone = ph.group(0).strip()

    links = json.loads(profile.links_json or "[]") if profile.links_json else []
    if txt:
        for url in re.findall(r"(?:https?://[^\s,;|)]+|(?:github\.com|linkedin\.com/in)/[^\s,;|)]+)", txt, re.I):
            norm = url if url.lower().startswith("http") else f"https://{url}"
            norm = norm.rstrip(".,;)")
            if norm not in links:
                links.append(norm)
    if profile.github_user and not any("github.com" in lk.lower() for lk in links):
        links.append(f"https://github.com/{profile.github_user.strip().lstrip('@')}")

    # Partition resume lines into sections
    sections: dict[str, list[str]] = {
        "header": [],
        "summary": [],
        "skills": [],
        "experience": [],
        "projects": [],
        "education": [],
        "certifications": [],
    }
    current = "header"
    for ln in lines:
        sec = _match_section_heading(ln)
        if sec:
            current = sec
            continue
        sections[current].append(ln)

    full_name = (profile.full_name or "").strip()
    if not full_name and sections["header"]:
        first = sections["header"][0]
        if "@" not in first and len(first.split()) <= 5:
            full_name = first

    headline = (profile.headline or "").strip()
    if not headline and len(sections["header"]) >= 2:
        cand = sections["header"][1]
        if "@" not in cand and not re.search(r"\d{5,}", cand) and len(cand) <= 100:
            headline = cand

    # Summary
    summary = " ".join(sections["summary"]).strip()
    if not summary:
        summary = (profile.summary or "").strip()

    # Skills
    skills_groups: list[dict] = []
    if sections["skills"]:
        loose_items: list[str] = []
        for ln in sections["skills"]:
            clean_ln = _BULLET_PREFIX_RE.sub("", ln).strip()
            if ":" in clean_ln and len(clean_ln.split(":", 1)[0]) <= 36:
                cat, rest = clean_ln.split(":", 1)
                items = [x.strip() for x in re.split(r"[,;|•]+", rest) if x.strip()]
                if items:
                    skills_groups.append({"category": cat.strip(), "items": items})
            else:
                loose_items.extend([x.strip() for x in re.split(r"[,;|•]+", clean_ln) if x.strip()])
        if loose_items:
            skills_groups.append({"category": "Technical Skills", "items": list(dict.fromkeys(loose_items))})

    detected = get_profile_skills(profile)
    if not skills_groups and detected:
        skills_groups.append({"category": "Technical Skills", "items": [s.title() if len(s) > 3 and s.islower() else s for s in detected[:24]]})

    # Experience
    experience: list[dict] = []
    cur_exp: dict | None = None
    for ln in sections["experience"]:
        is_bullet = bool(_BULLET_PREFIX_RE.match(ln))
        has_date = bool(_DATE_RANGE_RE.search(ln))
        if is_bullet:
            btxt = _BULLET_PREFIX_RE.sub("", ln).strip()
            if cur_exp is None:
                cur_exp = {"role": "Software Engineer", "company": "", "location": "", "start": "", "end": "", "bullets": []}
                experience.append(cur_exp)
            if btxt:
                cur_exp["bullets"].append(btxt)
        elif has_date or cur_exp is None or (len(cur_exp["bullets"]) > 0 and len(ln) < 110):
            role, comp, st, en = _split_role_company(ln)
            cur_exp = {"role": role, "company": comp, "location": "", "start": st, "end": en, "bullets": []}
            experience.append(cur_exp)
        else:
            if not cur_exp["company"] and len(ln) < 90:
                _, _, st, en = _split_role_company(ln)
                if st or en:
                    cur_exp["start"], cur_exp["end"] = st, en
                cur_exp["company"] = _DATE_RANGE_RE.sub("", ln).strip(" |,-–—")
            else:
                cur_exp["bullets"].append(ln)

    # Projects
    projects: list[dict] = []
    cur_proj: dict | None = None
    for ln in sections["projects"]:
        is_bullet = bool(_BULLET_PREFIX_RE.match(ln))
        if is_bullet:
            btxt = _BULLET_PREFIX_RE.sub("", ln).strip()
            if cur_proj is None:
                cur_proj = {"name": "Project", "tech": "", "link": "", "bullets": []}
                projects.append(cur_proj)
            if btxt:
                cur_proj["bullets"].append(btxt)
        elif cur_proj is None or (len(cur_proj["bullets"]) > 0 and len(ln) < 110):
            url_m = re.search(r"https?://\S+", ln)
            link = url_m.group(0).rstrip(".,;)") if url_m else ""
            clean_ln = ln.replace(link, "").strip(" |,-–—") if link else ln
            parts = [p.strip() for p in re.split(r"\s+[|–—]\s+", clean_ln, maxsplit=1) if p.strip()]
            name = parts[0] if parts else clean_ln
            tech = parts[1] if len(parts) > 1 else ""
            cur_proj = {"name": name, "tech": tech, "link": link, "bullets": []}
            projects.append(cur_proj)
        else:
            cur_proj["bullets"].append(ln)

    # Fallback: pull top GitHub repos if no projects parsed
    if not projects:
        try:
            gh = json.loads(profile.github_cache_json or "{}")
            for repo in (gh.get("projects") or [])[:3]:
                if repo.get("name"):
                    projects.append({
                        "name": repo.get("name", ""),
                        "tech": ", ".join((repo.get("skills") or [])[:5]),
                        "link": repo.get("url", ""),
                        "bullets": [repo.get("description")] if repo.get("description") else [],
                    })
        except Exception:
            pass

    # Education
    education: list[dict] = []
    cur_edu: dict | None = None
    for ln in sections["education"]:
        clean_ln = _BULLET_PREFIX_RE.sub("", ln).strip()
        m_date = _DATE_RANGE_RE.search(clean_ln) or re.search(r"\b(?:19|20)\d{2}\b", clean_ln)
        if cur_edu is None or (m_date and cur_edu.get("school")):
            dates = m_date.group(0) if m_date else ""
            rest = clean_ln.replace(dates, "").strip(" |,-–—") if dates else clean_ln
            parts = [p.strip() for p in re.split(r"\s+[|–—]\s+", rest, maxsplit=1) if p.strip()]
            cur_edu = {
                "degree": parts[0] if parts else rest,
                "school": parts[1] if len(parts) > 1 else "",
                "location": "",
                "dates": dates,
                "details": "",
            }
            education.append(cur_edu)
        elif not cur_edu["school"]:
            cur_edu["school"] = clean_ln
        else:
            cur_edu["details"] = (cur_edu["details"] + " • " + clean_ln).strip(" •")

    # Certifications
    certifications: list[dict] = []
    for ln in sections["certifications"]:
        clean_ln = _BULLET_PREFIX_RE.sub("", ln).strip()
        if not clean_ln:
            continue
        parts = [p.strip() for p in re.split(r"\s+[|–—-]\s+", clean_ln) if p.strip()]
        certifications.append({
            "name": parts[0] if parts else clean_ln,
            "issuer": parts[1] if len(parts) > 1 else "",
            "date": parts[2] if len(parts) > 2 else "",
        })

    # If the resume had text but almost no recognized headings, keep the raw body inside summary/experience so nothing is lost
    if txt and not summary and not experience and not projects:
        body_lines = [ln for ln in sections["header"][2:] if ln]
        bullets = [_BULLET_PREFIX_RE.sub("", ln) for ln in body_lines if _BULLET_PREFIX_RE.match(ln)]
        non_bullets = [ln for ln in body_lines if not _BULLET_PREFIX_RE.match(ln)]
        if non_bullets:
            summary = " ".join(non_bullets[:4])
        if bullets:
            experience.append({
                "role": headline or "Experience",
                "company": "",
                "location": profile.location or "",
                "start": "",
                "end": "",
                "bullets": bullets[:10],
            })

    return normalize_draft({
        "template": "modern",
        "accent_color": DEFAULT_ACCENT,
        "personal": {
            "full_name": full_name,
            "headline": headline,
            "email": email,
            "phone": phone,
            "location": (profile.location or "").strip(),
            "links": links,
        },
        "summary": summary,
        "skills": skills_groups,
        "experience": experience,
        "projects": projects,
        "education": education,
        "certifications": certifications,
    })


def draft_to_plain_text(draft: dict) -> str:
    """Render clean, standard single-column ATS plain text from a structured ResumeDraft."""
    d = normalize_draft(draft)
    p = d["personal"]
    out: list[str] = []

    if p["full_name"]:
        out.append(p["full_name"])
    if p["headline"]:
        out.append(p["headline"])
    contact_bits = [x for x in (p["email"], p["phone"], p["location"]) if x] + p["links"]
    if contact_bits:
        out.append(" | ".join(contact_bits))

    if d["summary"]:
        out.extend(["", "SUMMARY", d["summary"]])

    skill_lines = [
        f"{g['category']}: {', '.join(g['items'])}"
        for g in d["skills"]
        if g.get("items")
    ]
    if skill_lines:
        out.extend(["", "TECHNICAL SKILLS", *skill_lines])

    exp_blocks = [e for e in d["experience"] if e["role"] or e["company"] or e["bullets"]]
    if exp_blocks:
        out.extend(["", "EXPERIENCE"])
        for e in exp_blocks:
            title_parts = [x for x in (e["role"], e["company"]) if x]
            meta_parts = [x for x in (e["location"], " - ".join([x for x in (e["start"], e["end"]) if x])) if x]
            header = " | ".join(title_parts)
            if meta_parts:
                header = f"{header} ({' | '.join(meta_parts)})" if header else " | ".join(meta_parts)
            if header:
                out.append(header)
            for b in e["bullets"]:
                if b.strip():
                    out.append(f"- {b.strip()}")

    proj_blocks = [pr for pr in d["projects"] if pr["name"] or pr["bullets"]]
    if proj_blocks:
        out.extend(["", "PROJECTS"])
        for pr in proj_blocks:
            head = " | ".join([x for x in (pr["name"], pr["tech"], pr["link"]) if x])
            if head:
                out.append(head)
            for b in pr["bullets"]:
                if b.strip():
                    out.append(f"- {b.strip()}")

    edu_blocks = [ed for ed in d["education"] if ed["degree"] or ed["school"]]
    if edu_blocks:
        out.extend(["", "EDUCATION"])
        for ed in edu_blocks:
            line = " | ".join([x for x in (ed["degree"], ed["school"], ed["location"], ed["dates"]) if x])
            if line:
                out.append(line)
            if ed["details"]:
                out.append(f"- {ed['details']}")

    cert_blocks = [c for c in d["certifications"] if c["name"]]
    if cert_blocks:
        out.extend(["", "CERTIFICATIONS"])
        for c in cert_blocks:
            line = " | ".join([x for x in (c["name"], c["issuer"], c["date"]) if x])
            out.append(f"- {line}")

    return "\n".join(out).strip() + "\n"


# ---------------------------------------------------------------------------
# Pure-Python ATS-Friendly PDF 1.4 Writer (zero C/native dependencies)
# ---------------------------------------------------------------------------

_UNICODE_TO_WINANSI = {
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2013": "-",
    "\u2014": "--",
    "\u2022": "\x95",
    "\u2026": "...",
    "\u00a0": " ",
    "\u2192": "->",
    "\u2190": "<-",
    "\u20b9": "INR ",
    "\u20ac": "\x80",
    "\u00b7": "|",
    "\u25aa": "\x95",
    "\u25e6": "\x95",
}


def _to_winansi_bytes(text: str) -> bytes:
    cleaned = "".join(_UNICODE_TO_WINANSI.get(ch, ch) for ch in (text or ""))
    # Strip control characters except tab/space
    cleaned = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", cleaned)
    return cleaned.encode("cp1252", errors="replace")


def _pdf_escape(raw: bytes) -> bytes:
    out = bytearray()
    for b in raw:
        if b in (40, 41, 92):  # ( ) \
            out.append(92)
            out.append(b)
        elif b < 32 or b >= 127:
            out.extend(f"\\{b:03o}".encode("ascii"))
        else:
            out.append(b)
    return bytes(out)


def _char_width_ratio(ch: str, bold: bool = False) -> float:
    if ch in "ilIjtf.,;:'!|":
        w = 0.28
    elif ch in "r()-/[]{}":
        w = 0.35
    elif ch in "mwMW@%":
        w = 0.84
    elif ch.isupper():
        w = 0.67
    elif ch == " ":
        w = 0.28
    elif ch.isdigit():
        w = 0.56
    else:
        w = 0.54
    return w * (1.06 if bold else 1.0)


def _measure_text(text: str, font_size: float, bold: bool = False) -> float:
    return sum(_char_width_ratio(ch, bold=bold) for ch in (text or "")) * font_size


def _wrap_text(text: str, max_width: float, font_size: float, bold: bool = False) -> list[str]:
    words = (text or "").split()
    if not words:
        return []
    lines: list[str] = []
    cur = words[0]
    for w in words[1:]:
        cand = f"{cur} {w}"
        if _measure_text(cand, font_size, bold=bold) <= max_width:
            cur = cand
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _hex_to_rgb01(hex_color: str) -> tuple[float, float, float]:
    h = _clean_hex_color(hex_color).lstrip("#")
    return int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0


class _SimplePdfBuilder:
    PAGE_W = 612.0  # US Letter width in pt
    PAGE_H = 792.0  # US Letter height in pt

    def __init__(self, serif: bool = False, margin_x: float = 44.0, margin_y: float = 42.0):
        self.serif = serif
        self.margin_x = margin_x
        self.margin_y = margin_y
        self.content_w = self.PAGE_W - 2 * margin_x
        self.pages: list[list[bytes]] = [[]]
        self.y = self.PAGE_H - margin_y

    def _cmd(self, s: bytes):
        self.pages[-1].append(s)

    def _new_page(self):
        self.pages.append([])
        self.y = self.PAGE_H - self.margin_y

    def ensure_space(self, height: float):
        if self.y - height < self.margin_y:
            self._new_page()

    def space(self, pts: float):
        self.y -= pts

    def draw_text(
        self,
        text: str,
        x: float,
        y: float,
        size: float = 10.0,
        font: str = "F1",
        rgb: tuple[float, float, float] = (0.09, 0.11, 0.16),
    ):
        raw = _pdf_escape(_to_winansi_bytes(text))
        cmd = (
            f"BT /{font} {size:.2f} Tf {rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} rg "
            f"1 0 0 1 {x:.2f} {y:.2f} Tm ("
        ).encode("ascii") + raw + b") Tj ET"
        self._cmd(cmd)

    def draw_line(self, x1: float, y1: float, x2: float, y2: float, width: float = 0.7, rgb: tuple[float, float, float] = (0.78, 0.82, 0.88)):
        self._cmd(
            f"{rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} RG {width:.2f} w {x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S".encode("ascii")
        )

    def draw_wrapped(
        self,
        text: str,
        x: float | None = None,
        max_w: float | None = None,
        size: float = 9.7,
        leading: float = 13.4,
        font: str = "F1",
        bold: bool = False,
        rgb: tuple[float, float, float] = (0.12, 0.15, 0.2),
        center: bool = False,
    ):
        x0 = self.margin_x if x is None else x
        mw = self.content_w if max_w is None else max_w
        for ln in _wrap_text(text, mw, size, bold=bold):
            self.ensure_space(leading)
            self.y -= leading * 0.78
            dx = x0
            if center:
                tw = _measure_text(ln, size, bold=bold)
                dx = max(self.margin_x, (self.PAGE_W - tw) / 2.0)
            self.draw_text(ln, dx, self.y, size=size, font=font, rgb=rgb)
            self.y -= leading * 0.22

    def draw_bullet(
        self,
        text: str,
        size: float = 9.6,
        leading: float = 13.2,
        rgb: tuple[float, float, float] = (0.12, 0.15, 0.2),
    ):
        indent = 12.0
        lines = _wrap_text(text, self.content_w - indent, size, bold=False)
        for idx, ln in enumerate(lines):
            self.ensure_space(leading)
            self.y -= leading * 0.78
            if idx == 0:
                self.draw_text("\u2022", self.margin_x + 2.0, self.y, size=size, font="F1", rgb=rgb)
            self.draw_text(ln, self.margin_x + indent, self.y, size=size, font="F1", rgb=rgb)
            self.y -= leading * 0.22

    def draw_left_right(
        self,
        left: str,
        right: str = "",
        size: float = 10.2,
        leading: float = 14.0,
        left_font: str = "F2",
        right_font: str = "F3",
        left_rgb: tuple[float, float, float] = (0.07, 0.09, 0.14),
        right_rgb: tuple[float, float, float] = (0.35, 0.4, 0.48),
    ):
        right_w = _measure_text(right, size - 0.5, bold=False) + (14.0 if right else 0.0)
        left_lines = _wrap_text(left, max(120.0, self.content_w - right_w), size, bold=(left_font == "F2"))
        if not left_lines and right:
            left_lines = [""]
        for idx, ln in enumerate(left_lines):
            self.ensure_space(leading)
            self.y -= leading * 0.78
            if ln:
                self.draw_text(ln, self.margin_x, self.y, size=size, font=left_font, rgb=left_rgb)
            if idx == 0 and right:
                rw = _measure_text(right, size - 0.5, bold=False)
                rx = max(self.margin_x + 120.0, self.PAGE_W - self.margin_x - rw)
                self.draw_text(right, rx, self.y, size=size - 0.5, font=right_font, rgb=right_rgb)
            self.y -= leading * 0.22

    def build_bytes(self) -> bytes:
        font_names = (
            ("Times-Roman", "Times-Bold", "Times-Italic")
            if self.serif
            else ("Helvetica", "Helvetica-Bold", "Helvetica-Oblique")
        )
        objs: list[bytes] = []

        def add_obj(body: bytes) -> int:
            objs.append(body)
            return len(objs)

        # Reserve catalog (1) and pages (2)
        add_obj(b"")
        add_obj(b"")

        # Fonts (3, 4, 5)
        f1_id = add_obj(f"<< /Type /Font /Subtype /Type1 /BaseFont /{font_names[0]} /Encoding /WinAnsiEncoding >>".encode("ascii"))
        f2_id = add_obj(f"<< /Type /Font /Subtype /Type1 /BaseFont /{font_names[1]} /Encoding /WinAnsiEncoding >>".encode("ascii"))
        f3_id = add_obj(f"<< /Type /Font /Subtype /Type1 /BaseFont /{font_names[2]} /Encoding /WinAnsiEncoding >>".encode("ascii"))

        page_ids: list[int] = []
        for cmds in self.pages:
            stream = b"\n".join(cmds)
            c_id = add_obj(
                f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream"
            )
            p_id = add_obj(
                (
                    f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {self.PAGE_W:.0f} {self.PAGE_H:.0f}] "
                    f"/Resources << /Font << /F1 {f1_id} 0 R /F2 {f2_id} 0 R /F3 {f3_id} 0 R >> >> "
                    f"/Contents {c_id} 0 R >>"
                ).encode("ascii")
            )
            page_ids.append(p_id)

        kids = " ".join(f"{pid} 0 R" for pid in page_ids)
        objs[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
        objs[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")

        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets: list[int] = [0]
        for idx, body in enumerate(objs, start=1):
            offsets.append(len(out))
            out.extend(f"{idx} 0 obj\n".encode("ascii"))
            out.extend(body)
            out.extend(b"\nendobj\n")

        xref_pos = len(out)
        out.extend(f"xref\n0 {len(objs) + 1}\n".encode("ascii"))
        out.extend(b"0000000000 65535 f \n")
        for off in offsets[1:]:
            out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
        out.extend(
            (
                f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\n"
                f"startxref\n{xref_pos}\n%%EOF\n"
            ).encode("ascii")
        )
        return bytes(out)


def draft_to_pdf_bytes(draft: dict) -> bytes:
    """Render a crisp, single-column, multi-page ATS-friendly PDF."""
    d = normalize_draft(draft)
    tpl = d["template"]
    accent = _hex_to_rgb01(d["accent_color"])
    dark = (0.08, 0.10, 0.15)
    muted = (0.34, 0.39, 0.47)
    rule_rgb = accent if tpl == "modern" else (0.75, 0.78, 0.84)

    pdf = _SimplePdfBuilder(serif=(tpl == "classic"), margin_x=44.0, margin_y=40.0)
    p = d["personal"]
    center_hdr = tpl == "classic"

    # Header
    if p["full_name"]:
        pdf.draw_wrapped(
            p["full_name"],
            size=20.0 if tpl != "minimal" else 18.0,
            leading=24.0,
            font="F2",
            bold=True,
            rgb=accent if tpl == "modern" else dark,
            center=center_hdr,
        )
    if p["headline"]:
        pdf.draw_wrapped(
            p["headline"],
            size=10.8,
            leading=14.5,
            font="F3" if tpl == "classic" else "F2",
            bold=(tpl != "classic"),
            rgb=muted,
            center=center_hdr,
        )
    contact_bits = [x for x in (p["email"], p["phone"], p["location"]) if x] + p["links"]
    if contact_bits:
        pdf.draw_wrapped(
            "  |  ".join(contact_bits),
            size=8.9,
            leading=12.6,
            font="F1",
            rgb=muted,
            center=center_hdr,
        )
    pdf.space(4)
    pdf.draw_line(pdf.margin_x, pdf.y, pdf.PAGE_W - pdf.margin_x, pdf.y, width=1.1 if tpl == "modern" else 0.7, rgb=rule_rgb)
    pdf.space(6)

    def section_heading(title: str):
        pdf.ensure_space(36.0)
        pdf.space(5)
        label = title.upper()
        pdf.draw_wrapped(
            label,
            size=10.2 if tpl != "minimal" else 9.6,
            leading=13.5,
            font="F2",
            bold=True,
            rgb=accent if tpl != "minimal" else dark,
        )
        if tpl != "minimal":
            pdf.draw_line(pdf.margin_x, pdf.y + 1.5, pdf.PAGE_W - pdf.margin_x, pdf.y + 1.5, width=0.6, rgb=(0.82, 0.85, 0.90))
            pdf.space(3.5)
        else:
            pdf.space(2.0)

    if d["summary"]:
        section_heading("Summary")
        pdf.draw_wrapped(d["summary"], size=9.6, leading=13.5, rgb=dark)

    skill_groups = [g for g in d["skills"] if g.get("items")]
    if skill_groups:
        section_heading("Technical Skills")
        for g in skill_groups:
            line = f"{g['category']}: {', '.join(g['items'])}"
            pdf.draw_wrapped(line, size=9.5, leading=13.2, rgb=dark)

    exp_blocks = [e for e in d["experience"] if e["role"] or e["company"] or e["bullets"]]
    if exp_blocks:
        section_heading("Experience")
        for idx, e in enumerate(exp_blocks):
            if idx > 0:
                pdf.space(4)
            left = " - ".join([x for x in (e["role"], e["company"]) if x])
            dates = " - ".join([x for x in (e["start"], e["end"]) if x])
            right = " | ".join([x for x in (e["location"], dates) if x])
            if left or right:
                pdf.draw_left_right(left, right, size=10.2, leading=14.0, left_font="F2", right_font="F3", left_rgb=dark, right_rgb=muted)
            for b in e["bullets"]:
                if b.strip():
                    pdf.draw_bullet(b.strip(), size=9.5, leading=13.1, rgb=dark)

    proj_blocks = [pr for pr in d["projects"] if pr["name"] or pr["bullets"]]
    if proj_blocks:
        section_heading("Projects")
        for idx, pr in enumerate(proj_blocks):
            if idx > 0:
                pdf.space(4)
            left = pr["name"] + (f" ({pr['tech']})" if pr["tech"] else "")
            pdf.draw_left_right(left, pr["link"], size=10.0, leading=13.8, left_font="F2", right_font="F3", left_rgb=dark, right_rgb=muted)
            for b in pr["bullets"]:
                if b.strip():
                    pdf.draw_bullet(b.strip(), size=9.5, leading=13.1, rgb=dark)

    edu_blocks = [ed for ed in d["education"] if ed["degree"] or ed["school"]]
    if edu_blocks:
        section_heading("Education")
        for idx, ed in enumerate(edu_blocks):
            if idx > 0:
                pdf.space(3)
            left = " - ".join([x for x in (ed["degree"], ed["school"]) if x])
            right = " | ".join([x for x in (ed["location"], ed["dates"]) if x])
            pdf.draw_left_right(left, right, size=9.9, leading=13.6, left_font="F2", right_font="F3", left_rgb=dark, right_rgb=muted)
            if ed["details"]:
                pdf.draw_wrapped(ed["details"], size=9.3, leading=12.8, rgb=muted)

    cert_blocks = [c for c in d["certifications"] if c["name"]]
    if cert_blocks:
        section_heading("Certifications")
        for c in cert_blocks:
            line = " | ".join([x for x in (c["name"], c["issuer"], c["date"]) if x])
            pdf.draw_bullet(line, size=9.4, leading=12.8, rgb=dark)

    return pdf.build_bytes()


def draft_to_docx_bytes(draft: dict) -> bytes:
    """Render a clean, single-column ATS-friendly DOCX (zero tables or textboxes)."""
    import docx
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor

    d = normalize_draft(draft)
    tpl = d["template"]
    r_col, g_col, b_col = (int(d["accent_color"][1:3], 16), int(d["accent_color"][3:5], 16), int(d["accent_color"][5:7], 16))
    accent_rgb = RGBColor(r_col, g_col, b_col)
    dark_rgb = RGBColor(20, 26, 38)
    muted_rgb = RGBColor(90, 102, 122)

    doc = docx.Document()
    for sec in doc.sections:
        sec.top_margin = Inches(0.55)
        sec.bottom_margin = Inches(0.55)
        sec.left_margin = Inches(0.6)
        sec.right_margin = Inches(0.6)

    font_name = "Georgia" if tpl == "classic" else "Calibri"
    normal = doc.styles["Normal"]
    normal.font.name = font_name
    normal.font.size = Pt(10)
    normal.font.color.rgb = dark_rgb

    def add_bottom_border(paragraph, color_hex: str = "cbd5e1"):
        pPr = paragraph._p.get_or_add_pPr()
        pBdr = OxmlElement("w:pBdr")
        bottom = OxmlElement("w:bottom")
        bottom.set(qn("w:val"), "single")
        bottom.set(qn("w:sz"), "6")
        bottom.set(qn("w:space"), "2")
        bottom.set(qn("w:color"), color_hex.lstrip("#"))
        pBdr.append(bottom)
        pPr.append(pBdr)

    p = d["personal"]
    if p["full_name"]:
        para = doc.add_paragraph()
        para.paragraph_format.space_before = Pt(0)
        para.paragraph_format.space_after = Pt(2)
        if tpl == "classic":
            para.alignment = 1
        run = para.add_run(p["full_name"])
        run.bold = True
        run.font.size = Pt(18)
        run.font.name = font_name
        run.font.color.rgb = accent_rgb if tpl == "modern" else dark_rgb

    if p["headline"]:
        para = doc.add_paragraph()
        para.paragraph_format.space_before = Pt(0)
        para.paragraph_format.space_after = Pt(2)
        if tpl == "classic":
            para.alignment = 1
        run = para.add_run(p["headline"])
        run.italic = tpl == "classic"
        run.bold = tpl != "classic"
        run.font.size = Pt(10.5)
        run.font.color.rgb = muted_rgb

    contact_bits = [x for x in (p["email"], p["phone"], p["location"]) if x] + p["links"]
    if contact_bits:
        para = doc.add_paragraph()
        para.paragraph_format.space_before = Pt(0)
        para.paragraph_format.space_after = Pt(6)
        if tpl == "classic":
            para.alignment = 1
        run = para.add_run(" | ".join(contact_bits))
        run.font.size = Pt(9)
        run.font.color.rgb = muted_rgb
        add_bottom_border(para, d["accent_color"] if tpl == "modern" else "94a3b8")

    def add_section(title: str):
        para = doc.add_paragraph()
        para.paragraph_format.space_before = Pt(8)
        para.paragraph_format.space_after = Pt(3)
        run = para.add_run(title.upper())
        run.bold = True
        run.font.size = Pt(10.5)
        run.font.color.rgb = accent_rgb if tpl != "minimal" else dark_rgb
        if tpl != "minimal":
            add_bottom_border(para, "cbd5e1")

    def add_bullet(text: str):
        para = doc.add_paragraph()
        para.paragraph_format.left_indent = Inches(0.22)
        para.paragraph_format.first_line_indent = Inches(-0.14)
        para.paragraph_format.space_before = Pt(0)
        para.paragraph_format.space_after = Pt(2)
        run = para.add_run(f"• {text}")
        run.font.size = Pt(9.7)

    if d["summary"]:
        add_section("Summary")
        para = doc.add_paragraph(d["summary"])
        para.paragraph_format.space_after = Pt(4)

    skill_groups = [g for g in d["skills"] if g.get("items")]
    if skill_groups:
        add_section("Technical Skills")
        for g in skill_groups:
            para = doc.add_paragraph()
            para.paragraph_format.space_before = Pt(0)
            para.paragraph_format.space_after = Pt(2)
            r1 = para.add_run(f"{g['category']}: ")
            r1.bold = True
            r1.font.size = Pt(9.7)
            r2 = para.add_run(", ".join(g["items"]))
            r2.font.size = Pt(9.7)

    exp_blocks = [e for e in d["experience"] if e["role"] or e["company"] or e["bullets"]]
    if exp_blocks:
        add_section("Experience")
        for e in exp_blocks:
            para = doc.add_paragraph()
            para.paragraph_format.space_before = Pt(3)
            para.paragraph_format.space_after = Pt(1.5)
            title = " — ".join([x for x in (e["role"], e["company"]) if x])
            r_title = para.add_run(title)
            r_title.bold = True
            r_title.font.size = Pt(10.2)
            meta = " | ".join([x for x in (e["location"], " - ".join([x for x in (e["start"], e["end"]) if x])) if x])
            if meta:
                r_meta = para.add_run(f"   ({meta})")
                r_meta.italic = True
                r_meta.font.size = Pt(9.2)
                r_meta.font.color.rgb = muted_rgb
            for b in e["bullets"]:
                if b.strip():
                    add_bullet(b.strip())

    proj_blocks = [pr for pr in d["projects"] if pr["name"] or pr["bullets"]]
    if proj_blocks:
        add_section("Projects")
        for pr in proj_blocks:
            para = doc.add_paragraph()
            para.paragraph_format.space_before = Pt(3)
            para.paragraph_format.space_after = Pt(1.5)
            r_name = para.add_run(pr["name"])
            r_name.bold = True
            r_name.font.size = Pt(10.2)
            if pr["tech"]:
                r_tech = para.add_run(f" | {pr['tech']}")
                r_tech.font.size = Pt(9.4)
                r_tech.font.color.rgb = muted_rgb
            if pr["link"]:
                r_lk = para.add_run(f"  —  {pr['link']}")
                r_lk.italic = True
                r_lk.font.size = Pt(9)
                r_lk.font.color.rgb = muted_rgb
            for b in pr["bullets"]:
                if b.strip():
                    add_bullet(b.strip())

    edu_blocks = [ed for ed in d["education"] if ed["degree"] or ed["school"]]
    if edu_blocks:
        add_section("Education")
        for ed in edu_blocks:
            para = doc.add_paragraph()
            para.paragraph_format.space_before = Pt(2)
            para.paragraph_format.space_after = Pt(1.5)
            r_deg = para.add_run(" — ".join([x for x in (ed["degree"], ed["school"]) if x]))
            r_deg.bold = True
            r_deg.font.size = Pt(10)
            meta = " | ".join([x for x in (ed["location"], ed["dates"]) if x])
            if meta:
                r_m = para.add_run(f"   ({meta})")
                r_m.italic = True
                r_m.font.size = Pt(9.2)
                r_m.font.color.rgb = muted_rgb
            if ed["details"]:
                p_det = doc.add_paragraph(ed["details"])
                p_det.paragraph_format.space_after = Pt(2)

    cert_blocks = [c for c in d["certifications"] if c["name"]]
    if cert_blocks:
        add_section("Certifications")
        for c in cert_blocks:
            line = " | ".join([x for x in (c["name"], c["issuer"], c["date"]) if x])
            add_bullet(line)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# AI & Smart Local Resume Tailoring / Polishing
# ---------------------------------------------------------------------------

def _smart_local_tailor(
    profile: UserProfile,
    draft: dict,
    ats_report: dict,
    job_description: str = "",
    job_title: str = "",
    company: str = "",
) -> dict:
    d = normalize_draft(draft)
    notes: list[str] = []
    bullet_updates: list[dict] = []

    # 1. Suggest rewriting passive / first-person bullets
    for sec_name in ("experience", "projects"):
        for idx, entry in enumerate(d[sec_name]):
            label = entry.get("role") or entry.get("name") or f"{sec_name.title()} #{idx + 1}"
            for b_idx, bullet in enumerate(entry.get("bullets") or []):
                improved = bullet.strip()
                for pat, repl in _PASSIVE_REWRITES:
                    if pat.search(improved):
                        improved = pat.sub(repl, improved, count=1)
                        break
                # Remove inline first-person pronouns where clean
                improved = re.sub(r"\bmy\s+team\b", "the team", improved, flags=re.I)
                if improved and improved[0].islower():
                    improved = improved[0].upper() + improved[1:]
                if improved != bullet.strip():
                    bullet_updates.append({
                        "section": sec_name,
                        "entry_index": idx,
                        "bullet_index": b_idx,
                        "entry_label": label,
                        "original": bullet,
                        "improved": improved,
                        "reason": "Starts with a stronger action verb and removes first-person phrasing.",
                    })

    # 2. Identify JD-matched skills already known from profile/GitHub but missing from draft
    existing_text = draft_to_plain_text(d).lower()
    profile_skills = get_profile_skills(profile)
    missing_jd = (ats_report.get("jd_match") or {}).get("missing_keywords") or []
    suggested_skills: list[str] = []
    for kw in missing_jd:
        if kw.lower() in [s.lower() for s in profile_skills] and kw.lower() not in existing_text:
            suggested_skills.append(kw)
    for sk in profile_skills:
        if sk.lower() not in existing_text and len(suggested_skills) < 8:
            suggested_skills.append(sk)
    suggested_skills = list(dict.fromkeys(suggested_skills))[:8]

    # 3. Tighten or draft summary
    suggested_summary = d["summary"]
    if not suggested_summary:
        role_lbl = job_title or d["personal"]["headline"] or "Software Engineer"
        top_sk = ", ".join(profile_skills[:6]) or "modern web and backend technologies"
        suggested_summary = (
            f"Results-driven {role_lbl} experienced in building scalable applications with {top_sk}. "
            "Focused on clean architecture, measurable performance improvements, and reliable delivery."
        )
        notes.append("Drafted a concise ATS-friendly summary tailored to your core stack.")
    elif job_title and job_title.lower() not in suggested_summary.lower():
        clean_sum = re.sub(r"\bI\s+am\s+a\b", "Experienced", suggested_summary, flags=re.I)
        if clean_sum != suggested_summary:
            suggested_summary = clean_sum
            notes.append("Removed first-person phrasing from your summary.")

    if missing_jd:
        notes.append(f"Target JD is looking for: {', '.join(missing_jd[:8])}. Add any you genuinely have experience with.")
    if ats_report["stats"]["metric_count"] < 4:
        notes.append("Add quantified results (%, latency, users, revenue, hours saved) to at least 4 bullet points.")
    if not notes:
        notes.append("Your resume structure looks strong! Add a Gemini or Claude key in Settings for deep AI bullet tailoring.")

    return {
        "engine": "smart_local",
        "suggested_summary": suggested_summary if suggested_summary != d["summary"] else "",
        "suggested_skills": suggested_skills,
        "bullet_updates": bullet_updates[:8],
        "notes": notes,
    }


def ai_tailor_resume(
    profile: UserProfile,
    secrets_dict: dict,
    draft: dict,
    job_description: str = "",
    job_title: str = "",
    company: str = "",
    mode: str = "tailor",
) -> dict:
    d = normalize_draft(draft)
    plain = draft_to_plain_text(d)
    custom_skills = json.loads(profile.custom_skills_json or "[]") if profile else []
    ats_report = analyze_resume_ats(
        resume_text=plain,
        filename="resume.pdf",
        job_description=job_description,
        custom_skills=custom_skills,
    )

    gemini_key = secrets_dict.get("gemini_api_key", "")
    claude_key = secrets_dict.get("anthropic_api_key", "")
    if not (gemini_key or claude_key):
        return _smart_local_tailor(profile, d, ats_report, job_description, job_title, company)

    # Compact indexed snapshot so AI returns exact indices we can apply with 1 click
    indexed_entries = {
        "summary": d["summary"],
        "skills": d["skills"],
        "experience": [
            {"entry_index": i, "role": e["role"], "company": e["company"], "bullets": [{"bullet_index": j, "text": b} for j, b in enumerate(e["bullets"])]}
            for i, e in enumerate(d["experience"])
        ],
        "projects": [
            {"entry_index": i, "name": pr["name"], "tech": pr["tech"], "bullets": [{"bullet_index": j, "text": b} for j, b in enumerate(pr["bullets"])]}
            for i, pr in enumerate(d["projects"])
        ],
    }

    missing_kws = ", ".join((ats_report.get("jd_match") or {}).get("missing_keywords", [])[:12]) or "none"
    goal = (
        f"Tailor this resume for the role '{job_title or 'target role'}' at '{company or 'target company'}' using honest, grounded improvements."
        if mode == "tailor" and job_description.strip()
        else "Polish this resume for maximum ATS score, crisp action verbs, and recruiter readability."
    )
    prompt = (
        "You are an expert technical resume editor and ATS specialist.\n"
        f"GOAL: {goal}\n"
        "STRICT RULES: Never fabricate employers, degrees, metrics, or skills the candidate doesn't have. "
        "Keep bullets concise (1-2 lines), start with strong past-tense action verbs, remove 'I/my/me'.\n"
        f"Current ATS Score: {ats_report['overall_score']}/100. Missing JD keywords: {missing_kws}.\n"
        "Return STRICT JSON with keys:\n"
        "- suggested_summary: improved 2-3 sentence summary (or empty string if already great)\n"
        "- suggested_skills: array of up to 8 relevant skill names to add (only if grounded in resume/projects or strongly implied)\n"
        "- bullet_updates: array of up to 6 objects {section: 'experience'|'projects', entry_index: int, bullet_index: int, entry_label: str, original: str, improved: str, reason: str}\n"
        "- notes: array of 2-4 concise coaching tips.\n\n"
        f"RESUME JSON:\n{json.dumps(indexed_entries)[:5500]}\n\n"
        + (f"TARGET JOB DESCRIPTION:\n{job_description[:2500]}" if job_description.strip() else "")
    )

    provider = (profile.ai_provider or "auto").lower()
    ai_out = None
    used_engine = ""

    if gemini_key and provider in ("auto", "gemini"):
        model = profile.gemini_model or "gemini-flash-lite-latest"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(gemini_key)}"
        body = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 1200, "temperature": 0.35},
        }).encode("utf-8")
        try:
            req = urllib.request.Request(url, data=body, method="POST", headers={"content-type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                raw_txt = json.loads(r.read().decode("utf-8"))["candidates"][0]["content"]["parts"][0]["text"].strip()
                m = re.search(r"\{.*\}", raw_txt, re.S)
                ai_out = json.loads(m.group(0) if m else raw_txt)
                used_engine = "gemini"
        except Exception:
            ai_out = None

    if ai_out is None and claude_key and provider in ("auto", "claude"):
        body = json.dumps({
            "model": profile.claude_model or "claude-sonnet-5-5",
            "max_tokens": 1200,
            "temperature": 0.35,
            "messages": [{"role": "user", "content": prompt}],
        }).encode("utf-8")
        try:
            req = urllib.request.Request(
                "https://api.anthropic.com/v1/messages",
                data=body,
                method="POST",
                headers={"x-api-key": claude_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=45) as r:
                raw_txt = json.loads(r.read().decode("utf-8"))["content"][0]["text"].strip()
                m = re.search(r"\{.*\}", raw_txt, re.S)
                if m:
                    ai_out = json.loads(m.group(0))
                    used_engine = "claude"
        except Exception:
            ai_out = None

    if not isinstance(ai_out, dict):
        return _smart_local_tailor(profile, d, ats_report, job_description, job_title, company)

    # Validate bullet update indices safely
    safe_updates = []
    for u in (ai_out.get("bullet_updates") or []):
        if not isinstance(u, dict):
            continue
        sec = u.get("section")
        if sec not in ("experience", "projects"):
            continue
        try:
            e_idx = int(u.get("entry_index", -1))
            b_idx = int(u.get("bullet_index", -1))
        except Exception:
            continue
        entries = d.get(sec) or []
        if 0 <= e_idx < len(entries) and 0 <= b_idx < len(entries[e_idx].get("bullets") or []):
            improved = _clean_str(u.get("improved"), 600)
            orig = entries[e_idx]["bullets"][b_idx]
            if improved and improved != orig:
                safe_updates.append({
                    "section": sec,
                    "entry_index": e_idx,
                    "bullet_index": b_idx,
                    "entry_label": _clean_str(u.get("entry_label"), 120) or (entries[e_idx].get("role") or entries[e_idx].get("name") or sec.title()),
                    "original": orig,
                    "improved": improved,
                    "reason": _clean_str(u.get("reason"), 240),
                })

    return {
        "engine": used_engine,
        "suggested_summary": _clean_str(ai_out.get("suggested_summary"), 2000),
        "suggested_skills": [_clean_str(x, 60) for x in (ai_out.get("suggested_skills") or []) if _clean_str(x, 60)][:8],
        "bullet_updates": safe_updates[:8],
        "notes": [_clean_str(x, 300) for x in (ai_out.get("notes") or []) if _clean_str(x, 300)][:5],
    }
