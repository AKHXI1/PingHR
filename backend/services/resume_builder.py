import io
import json
import re
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any

from backend.models import UserProfile
from backend.services.ats_checker import _extract_jd_keywords, analyze_resume_ats
from backend.services.matcher import find_skills, get_profile_skills, latex_to_plain_text, read_latex_args

VALID_TEMPLATES = ("modern", "classic", "minimal", "latex")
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
        r"^(?:technical\s+projects?|software\s+projects?|engineering\s+projects?|academic\s+projects?|major\s+projects?|mini\s+projects?|projects?|key\s+projects?|personal\s+projects?|selected\s+projects?|notable\s+projects?)$",
        re.I,
    ),
    "leadership": re.compile(
        r"^(?:leadership(?:\s*&\s*community(?:\s+involvement)?)?|community\s+involvement|extracurricular(?:\s+activities)?|volunteering(?:\s+experience)?|activities(?:\s*&\s*leadership)?)$",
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
    txt = (getattr(profile, "resume_text", "") or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]

    # Contact info from profile, with regex fallback from resume text
    email = (getattr(profile, "contact_email", "") or "").strip()
    if not email and txt:
        em = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", txt)
        if em:
            email = em.group(0)

    phone = (getattr(profile, "phone", "") or "").strip()
    if not phone and txt:
        ph = re.search(r"(?:\+?\d[\d\s\-().]{7,}\d)", txt)
        if ph:
            phone = ph.group(0).strip()

    raw_links = getattr(profile, "links_json", "[]")
    links = json.loads(raw_links or "[]") if raw_links else []
    if txt:
        for url in re.findall(r"(?:https?://[^\s,;|)]+|(?:github\.com|linkedin\.com/in)/[^\s,;|)]+)", txt, re.I):
            norm = url if url.lower().startswith("http") else f"https://{url}"
            norm = norm.rstrip(".,;)")
            if norm not in links:
                links.append(norm)
    gh_user = (getattr(profile, "github_user", "") or "").strip()
    if gh_user and not any("github.com" in lk.lower() for lk in links):
        links.append(f"https://github.com/{gh_user.lstrip('@')}")

    # Partition resume lines into sections
    sections: dict[str, list[str]] = {
        "header": [],
        "summary": [],
        "skills": [],
        "experience": [],
        "projects": [],
        "leadership": [],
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

    def _unwrap_bullet_lines(sec_lines: list[str]) -> list[str]:
        """Rejoin PDF hyphen splits and wrapped continuation lines back onto their preceding bullet."""
        out: list[str] = []
        in_bullet = False
        n = len(sec_lines)
        for i, raw in enumerate(sec_lines):
            ln = raw.strip()
            if not ln:
                continue
            if _BULLET_PREFIX_RE.match(ln):
                out.append(ln)
                in_bullet = True
                continue
            if _DATE_RANGE_RE.search(ln):
                out.append(ln)
                in_bullet = False
                continue
            if in_bullet and out:
                prev = out[-1]
                next_ln = sec_lines[i + 1].strip() if i + 1 < n else ""
                if re.search(r"[A-Za-z]-$", prev) and re.match(r"^[a-z]", ln):
                    out[-1] = prev[:-1] + ln
                    continue
                prev_ended_sentence = bool(re.search(r"[.!?][\"'\)]?$", prev))
                if not prev_ended_sentence:
                    out[-1] = f"{prev} {ln}"
                    continue
                looks_like_new_header = (
                    len(ln) <= 85
                    and not ln.endswith(".")
                    and (not next_ln or bool(_BULLET_PREFIX_RE.match(next_ln)) or len(next_ln) <= 85)
                )
                if not looks_like_new_header and ln[0].islower():
                    out[-1] = f"{prev} {ln}"
                    continue
            out.append(ln)
            in_bullet = False
        return out

    full_name = (getattr(profile, "full_name", "") or "").strip()
    if not full_name and sections["header"]:
        first = sections["header"][0]
        if "@" not in first and len(first.split()) <= 5:
            full_name = first

    headline = (getattr(profile, "headline", "") or "").strip()
    if not headline and len(sections["header"]) >= 2:
        cand = sections["header"][1]
        if "@" not in cand and not re.search(r"\d{5,}", cand) and len(cand) <= 100:
            headline = cand

    # Summary
    sum_lines = _unwrap_bullet_lines(sections["summary"])
    summary = " ".join(sum_lines).strip()
    if not summary:
        summary = (getattr(profile, "summary", "") or "").strip()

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

    # Experience (unwrapped cleanly; items lacking both company & dates move to projects)
    experience: list[dict] = []
    cur_exp: dict | None = None
    for ln in _unwrap_bullet_lines(sections["experience"]):
        is_bullet = bool(_BULLET_PREFIX_RE.match(ln))
        has_date = bool(_DATE_RANGE_RE.search(ln))
        if is_bullet:
            btxt = _BULLET_PREFIX_RE.sub("", ln).strip()
            if cur_exp is None:
                cur_exp = {"role": "Project", "company": "", "location": "", "start": "", "end": "", "bullets": []}
                experience.append(cur_exp)
            if btxt:
                cur_exp["bullets"].append(btxt)
        elif has_date or cur_exp is None or (len(cur_exp["bullets"]) > 0 and len(ln) < 95 and not ln.endswith(".")):
            role, comp, st, en = _split_role_company(ln)
            cur_exp = {"role": role, "company": comp, "location": "", "start": st, "end": en, "bullets": []}
            experience.append(cur_exp)
        else:
            if not cur_exp["company"] and len(ln) < 90 and not ln.endswith("."):
                _, _, st, en = _split_role_company(ln)
                if st or en:
                    cur_exp["start"], cur_exp["end"] = st, en
                cur_exp["company"] = _DATE_RANGE_RE.sub("", ln).strip(" |,-–—")
            else:
                cur_exp["bullets"].append(ln)

    # Projects
    projects: list[dict] = []
    cur_proj: dict | None = None
    for ln in _unwrap_bullet_lines(sections["projects"]):
        is_bullet = bool(_BULLET_PREFIX_RE.match(ln))
        if is_bullet:
            btxt = _BULLET_PREFIX_RE.sub("", ln).strip()
            if cur_proj is None:
                cur_proj = {"name": "Project", "tech": "", "link": "", "bullets": []}
                projects.append(cur_proj)
            if btxt:
                cur_proj["bullets"].append(btxt)
        elif cur_proj is None or (len(cur_proj["bullets"]) > 0 and len(ln) < 100 and not ln.endswith(".")):
            url_m = re.search(r"https?://\S+", ln)
            link = url_m.group(0).rstrip(".,;)") if url_m else ""
            clean_ln = ln.replace(link, "").strip(" |,-–—") if link else ln
            parts = [p.strip() for p in re.split(r"\s+[|–—]\s+", clean_ln, maxsplit=1) if p.strip()]
            name = parts[0] if parts else clean_ln
            tech = parts[1] if len(parts) > 1 else ""
            cur_proj = {"name": name, "tech": tech, "link": link, "bullets": []}
            projects.append(cur_proj)
        elif not cur_proj["tech"] and len(ln) < 100 and not ln.endswith("."):
            cur_proj["tech"] = ln
        else:
            cur_proj["bullets"].append(ln)

    # Demote un-dated, no-company Experience entries into Projects automatically
    real_experience: list[dict] = []
    for exp in experience:
        has_comp = bool((exp.get("company") or "").strip())
        has_dates = bool((exp.get("start") or "").strip() or (exp.get("end") or "").strip())
        if has_comp or has_dates:
            real_experience.append(exp)
        elif (exp.get("role") or "").strip() or exp.get("bullets"):
            projects.append({
                "name": exp.get("role") or "Project",
                "tech": "",
                "link": "",
                "bullets": list(exp.get("bullets") or []),
            })
    experience = real_experience

    # Keep Leadership / Community Involvement entries as projects/extracurriculars rather than leaking into Education
    if sections["leadership"]:
        cur_lead: dict | None = None
        for ln in _unwrap_bullet_lines(sections["leadership"]):
            is_bullet = bool(_BULLET_PREFIX_RE.match(ln))
            if is_bullet:
                btxt = _BULLET_PREFIX_RE.sub("", ln).strip()
                if cur_lead is None:
                    cur_lead = {"name": "Leadership Activity", "tech": "Leadership & Community", "link": "", "bullets": []}
                    projects.append(cur_lead)
                if btxt:
                    cur_lead["bullets"].append(btxt)
            elif cur_lead is None or (len(cur_lead["bullets"]) > 0 and len(ln) < 95 and not ln.endswith(".")):
                cur_lead = {"name": ln, "tech": "Leadership & Community", "link": "", "bullets": []}
                projects.append(cur_lead)
            elif cur_lead["tech"] == "Leadership & Community" and len(ln) < 90 and not ln.endswith("."):
                cur_lead["tech"] = f"{ln} · Leadership"
            else:
                cur_lead["bullets"].append(ln)

    # Fallback: pull top GitHub repos if no projects parsed
    if not projects:
        try:
            gh = json.loads(getattr(profile, "github_cache_json", "{}") or "{}")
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
                "location": getattr(profile, "location", "") or "",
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
            "location": (getattr(profile, "location", "") or "").strip(),
            "links": links,
        },
        "summary": summary,
        "skills": skills_groups,
        "experience": experience,
        "projects": projects,
        "education": education,
        "certifications": certifications,
    })


_LATEX_ESCAPES = [
    ("\\", r"\textbackslash{}"),
    ("&", r"\&"),
    ("%", r"\%"),
    ("$", r"\$"),
    ("#", r"\#"),
    ("_", r"\_"),
    ("{", r"\{"),
    ("}", r"\}"),
    ("~", r"\textasciitilde{}"),
    ("^", r"\textasciicircum{}"),
]


def _tex_escape(text: str) -> str:
    """Escape plain text for safe Overleaf / pdflatex compilation."""
    s = (text or "").replace("\r\n", " ").replace("\n", " ").strip()
    for ch, repl in _LATEX_ESCAPES:
        s = s.replace(ch, repl)
    return s


def _tex_url(url: str) -> str:
    s = (url or "").strip()
    if s and not re.match(r"^(?:https?://|mailto:)", s, re.I):
        s = f"https://{s}"
    return s.replace("%", r"\%").replace("#", r"\#").replace("&", r"\&")


def draft_to_latex(draft: dict) -> str:
    """Render a compilable single-page Overleaf LaTeX (`.tex`) resume compatible with Jake's Resume macros."""
    d = normalize_draft(draft)
    p = d["personal"]
    lines: list[str] = [
        "% Generated by PingHR Overleaf LaTeX Engine (Single-Page ATS Layout)",
        r"\documentclass[letterpaper,10.5pt]{article}",
        "",
        r"\usepackage{latexsym}",
        r"\usepackage[empty]{fullpage}",
        r"\usepackage{titlesec}",
        r"\usepackage{marvosym}",
        r"\usepackage[usenames,dvipsnames]{color}",
        r"\usepackage{verbatim}",
        r"\usepackage{enumitem}",
        r"\usepackage[hidelinks]{hyperref}",
        r"\usepackage{fancyhdr}",
        r"\usepackage[english]{babel}",
        r"\usepackage{tabularx}",
        r"\usepackage[none]{hyphenat}",
        r"\hyphenpenalty=10000",
        r"\exhyphenpenalty=10000",
        "",
        r"\pagestyle{fancy}",
        r"\fancyhf{}",
        r"\fancyfoot{}",
        r"\renewcommand{\headrulewidth}{0pt}",
        r"\renewcommand{\footrulewidth}{0pt}",
        r"\addtolength{\oddsidemargin}{-0.55in}",
        r"\addtolength{\evensidemargin}{-0.55in}",
        r"\addtolength{\textwidth}{1.1in}",
        r"\addtolength{\topmargin}{-0.6in}",
        r"\addtolength{\textheight}{1.2in}",
        r"\urlstyle{same}",
        r"\raggedbottom",
        r"\raggedright",
        r"\setlength{\tabcolsep}{0in}",
        "",
        r"\titleformat{\section}{\vspace{-5pt}\scshape\raggedright\large\bfseries}{}{0em}{}[\color{black}\titlerule \vspace{-5pt}]",
        r"\pdfgentounicode=1",
        "",
        r"\newcommand{\resumeItem}[1]{\item\small{{#1 \vspace{-2pt}}}}",
        r"\newcommand{\resumeSubheading}[4]{\vspace{-2pt}\item\begin{tabular*}{0.97\textwidth}[t]{l@{\extracolsep{\fill}}r}\textbf{#1} & #2 \\\textit{\small#3} & \textit{\small #4} \\\end{tabular*}\vspace{-7pt}}",
        r"\newcommand{\resumeProjectHeading}[2]{\item\begin{tabular*}{0.97\textwidth}{l@{\extracolsep{\fill}}r}\small#1 & #2 \\\end{tabular*}\vspace{-7pt}}",
        r"\newcommand{\resumeSubHeadingListStart}{\begin{itemize}[leftmargin=0.15in, label={}]}",
        r"\newcommand{\resumeSubHeadingListEnd}{\end{itemize}}",
        r"\newcommand{\resumeItemListStart}{\begin{itemize}}",
        r"\newcommand{\resumeItemListEnd}{\end{itemize}\vspace{-5pt}}",
        "",
        r"\begin{document}",
        "",
        r"\begin{center}",
    ]

    if p["full_name"]:
        lines.append(rf"  \textbf{{\Huge \scshape {_tex_escape(p['full_name'])}}} \\ \vspace{{2pt}}")
    if p["headline"]:
        lines.append(rf"  \small \textit{{{_tex_escape(p['headline'])}}} \\ \vspace{{2pt}}")

    contact_parts: list[str] = []
    if p["phone"]:
        contact_parts.append(_tex_escape(p["phone"]))
    if p["location"]:
        contact_parts.append(_tex_escape(p["location"]))
    if p["email"]:
        em = _tex_escape(p["email"])
        contact_parts.append(rf"\href{{mailto:{p['email'].strip()}}}{{\underline{{{em}}}}}")
    for lk in p["links"]:
        clean_lbl = re.sub(r"^https?://(?:www\.)?", "", lk.strip()).rstrip("/")
        contact_parts.append(rf"\href{{{_tex_url(lk)}}}{{\underline{{{_tex_escape(clean_lbl)}}}}}")
    if contact_parts:
        lines.append(r"  \small " + r" $|$ ".join(contact_parts))
    lines.extend([r"\end{center}", ""])

    if d["summary"]:
        lines.extend([
            r"\section{Summary}",
            rf"  \small{{{_tex_escape(d['summary'])}}}",
            "",
        ])

    skill_groups = [g for g in d["skills"] if g.get("items")]
    if skill_groups:
        lines.extend([r"\section{Technical Skills}", r"  \begin{itemize}[leftmargin=0.15in, label={}]", r"    \small{\item{"])
        for idx, g in enumerate(skill_groups):
            sep = r" \\" if idx < len(skill_groups) - 1 else ""
            lines.append(rf"      \textbf{{{_tex_escape(g['category'])}}}{{: {_tex_escape(', '.join(g['items']))}}}{sep}")
        lines.extend([r"    }}", r"  \end{itemize}", ""])

    exp_blocks = [e for e in d["experience"] if e["role"] or e["company"] or e["bullets"]]
    if exp_blocks:
        lines.extend([r"\section{Experience}", r"  \resumeSubHeadingListStart"])
        for e in exp_blocks:
            dates = " -- ".join([x for x in (e["start"], e["end"]) if x])
            lines.append(
                rf"    \resumeSubheading{{{_tex_escape(e['role'] or 'Role')}}}{{{_tex_escape(dates)}}}"
                rf"{{{_tex_escape(e['company'])}}}{{{_tex_escape(e['location'])}}}"
            )
            bullets = [b.strip() for b in e["bullets"] if b.strip()]
            if bullets:
                lines.append(r"      \resumeItemListStart")
                for b in bullets:
                    lines.append(rf"        \resumeItem{{{_tex_escape(b)}}}")
                lines.append(r"      \resumeItemListEnd")
        lines.extend([r"  \resumeSubHeadingListEnd", ""])

    proj_blocks = [pr for pr in d["projects"] if pr["name"] or pr["bullets"]]
    if proj_blocks:
        lines.extend([r"\section{Projects}", r"  \resumeSubHeadingListStart"])
        for pr in proj_blocks:
            title_tex = rf"\textbf{{{_tex_escape(pr['name'])}}}"
            if pr["tech"]:
                title_tex += rf" $|$ \emph{{{_tex_escape(pr['tech'])}}}"
            right_tex = ""
            if pr["link"]:
                short_lk = re.sub(r"^https?://(?:www\.)?", "", pr["link"].strip()).rstrip("/")
                right_tex = rf"\href{{{_tex_url(pr['link'])}}}{{\underline{{{_tex_escape(short_lk)}}}}}"
            lines.append(rf"    \resumeProjectHeading{{{title_tex}}}{{{right_tex}}}")
            bullets = [b.strip() for b in pr["bullets"] if b.strip()]
            if bullets:
                lines.append(r"      \resumeItemListStart")
                for b in bullets:
                    lines.append(rf"        \resumeItem{{{_tex_escape(b)}}}")
                lines.append(r"      \resumeItemListEnd")
        lines.extend([r"  \resumeSubHeadingListEnd", ""])

    edu_blocks = [ed for ed in d["education"] if ed["degree"] or ed["school"]]
    if edu_blocks:
        lines.extend([r"\section{Education}", r"  \resumeSubHeadingListStart"])
        for ed in edu_blocks:
            deg_str = ed["degree"] + (f" ({ed['details']})" if ed["details"] else "")
            lines.append(
                rf"    \resumeSubheading{{{_tex_escape(ed['school'] or ed['degree'])}}}{{{_tex_escape(ed['dates'])}}}"
                rf"{{{_tex_escape(deg_str if ed['school'] else ed['details'])}}}{{{_tex_escape(ed['location'])}}}"
            )
        lines.extend([r"  \resumeSubHeadingListEnd", ""])

    cert_blocks = [c for c in d["certifications"] if c["name"]]
    if cert_blocks:
        lines.extend([r"\section{Certifications}", r"  \resumeItemListStart"])
        for c in cert_blocks:
            tail = " — ".join([x for x in (c["issuer"], c["date"]) if x])
            body = rf"\textbf{{{_tex_escape(c['name'])}}}" + (f" ({_tex_escape(tail)})" if tail else "")
            lines.append(rf"    \resumeItem{{{body}}}")
        lines.extend([r"  \resumeItemListEnd", ""])

    lines.append(r"\end{document}")
    return "\n".join(lines).strip() + "\n"


def _extract_macro_calls(src: str, macro_name: str, argc: int) -> list[tuple[int, int, list[str]]]:
    """Find every `\\macro_name{arg1}...{argc}` occurrence returning `(start, end, raw_args)`."""
    hits: list[tuple[int, int, list[str]]] = []
    pat = re.compile(r"\\" + re.escape(macro_name) + r"\b")
    pos = 0
    while True:
        m = pat.search(src, pos)
        if not m:
            break
        parsed = read_latex_args(src, m.end(), argc)
        if parsed:
            args, next_idx = parsed
            hits.append((m.start(), next_idx, args))
            pos = next_idx
        else:
            pos = m.end()
    return hits


def _extract_bullets_between(chunk: str) -> list[str]:
    items = _extract_macro_calls(chunk, "resumeItem", 1) + _extract_macro_calls(chunk, "resumeSubItem", 1)
    if items:
        items.sort(key=lambda x: x[0])
        return [latex_to_plain_text(args[0]) for _, _, args in items if latex_to_plain_text(args[0])]
    bullets: list[str] = []
    for part in re.split(r"\\item\b", chunk)[1:]:
        cleaned = latex_to_plain_text(part.split("\\resumeItemListEnd", 1)[0].split("\\end{itemize}", 1)[0])
        if cleaned:
            bullets.append(cleaned)
    return bullets


def _split_latex_dates(s: str) -> tuple[str, str]:
    clean = latex_to_plain_text(s).replace("--", "–")
    parts = [p.strip() for p in re.split(r"\s*(?:–|—|-|to)\s*", clean, maxsplit=1) if p.strip()]
    if len(parts) == 2:
        return parts[0], parts[1]
    return clean, ""


def parse_latex_to_draft(tex_source: str, profile: UserProfile | None = None) -> dict:
    """Reverse-engineer Overleaf LaTeX `.tex` source into a structured `ResumeDraft` with `template='latex'`."""
    raw = (tex_source or "").replace("\r\n", "\n")
    no_comments = re.sub(r"(?<!\\)%[^\n]*", "", raw)
    m_doc = re.search(r"\\begin\{document\}(.*?)(?:\\end\{document\}|\Z)", no_comments, re.S)
    body = m_doc.group(1) if m_doc else no_comments

    sec_pat = re.compile(r"\\section\*?\s*")
    sec_markers: list[tuple[int, int, str]] = []
    pos = 0
    while True:
        m = sec_pat.search(body, pos)
        if not m:
            break
        args = read_latex_args(body, m.end(), 1)
        if args:
            title = latex_to_plain_text(args[0][0])
            sec_markers.append((m.start(), args[1], title))
            pos = args[1]
        else:
            pos = m.end()

    header_tex = body[: sec_markers[0][0]] if sec_markers else body
    raw_sections: dict[str, str] = {}
    for idx, (_, content_start, title) in enumerate(sec_markers):
        content_end = sec_markers[idx + 1][0] if idx + 1 < len(sec_markers) else len(body)
        canon = _match_section_heading(title) or title.lower().strip()
        raw_sections[canon] = body[content_start:content_end]

    header_plain = latex_to_plain_text(header_tex)
    header_lines = [ln.strip() for ln in header_plain.splitlines() if ln.strip()]

    links: list[str] = []
    email = ""
    for _, _, href_args in _extract_macro_calls(header_tex, "href", 2):
        url = href_args[0].strip()
        if url.lower().startswith("mailto:"):
            if not email:
                email = url[7:].strip()
        elif url.lower().startswith("http"):
            if url not in links:
                links.append(url.rstrip(".,;)"))

    if not email:
        em = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", header_plain)
        if em:
            email = em.group(0)
    for bare in re.findall(r"(?:https?://[^\s,;|)]+|(?:github\.com|linkedin\.com/in)/[^\s,;|)]+)", header_plain, re.I):
        norm = bare if bare.lower().startswith("http") else f"https://{bare}"
        norm = norm.rstrip(".,;)")
        if norm not in links:
            links.append(norm)

    phone_m = re.search(r"(?:\+\d{1,3}[\s.-]?)?(?:\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}|\d{5}[\s.-]?\d{5})", header_plain)
    phone = phone_m.group(0).strip() if phone_m else (profile.phone or "" if profile else "")
    full_name = ""
    if header_lines and "@" not in header_lines[0] and len(header_lines[0].split()) <= 5:
        full_name = header_lines[0]
    elif profile:
        full_name = (profile.full_name or "").strip()

    headline = ""
    if len(header_lines) >= 2:
        cand = header_lines[1]
        if "@" not in cand and "|" not in cand and not re.search(r"\d{5,}", cand) and len(cand) <= 100:
            headline = cand
    if not headline and profile:
        headline = (profile.headline or "").strip()

    plain_all = latex_to_plain_text(raw)
    base_profile = profile or UserProfile(user_id=0, full_name=full_name, contact_email=email, phone=phone, location="")
    temp_profile = UserProfile(
        user_id=getattr(base_profile, "user_id", 0),
        full_name=full_name or getattr(base_profile, "full_name", ""),
        headline=headline or getattr(base_profile, "headline", ""),
        contact_email=email or getattr(base_profile, "contact_email", ""),
        phone=phone or getattr(base_profile, "phone", ""),
        location=getattr(base_profile, "location", ""),
        links_json=json.dumps(links) if links else getattr(base_profile, "links_json", "[]"),
        github_user=getattr(base_profile, "github_user", ""),
        github_cache_json=getattr(base_profile, "github_cache_json", "{}"),
        custom_skills_json=getattr(base_profile, "custom_skills_json", "[]"),
        resume_skills_json=getattr(base_profile, "resume_skills_json", "[]"),
        resume_text=plain_all,
    )
    fallback_draft = parse_resume_to_draft(temp_profile)

    summary = latex_to_plain_text(raw_sections.get("summary", "")) or fallback_draft["summary"]

    skills_groups = fallback_draft["skills"]
    if "skills" in raw_sections:
        parsed_skills: list[dict] = []
        sk_plain = latex_to_plain_text(raw_sections["skills"])
        for ln in [re.sub(r"^[•\-*]\s*", "", x).strip() for x in sk_plain.splitlines() if x.strip()]:
            if ":" in ln:
                cat, items_str = ln.split(":", 1)
                items = [i.strip() for i in re.split(r"[,|]", items_str) if i.strip()]
                if items:
                    parsed_skills.append({"category": cat.strip()[:60], "items": items})
        if parsed_skills:
            skills_groups = parsed_skills

    experience = fallback_draft["experience"]
    if "experience" in raw_sections:
        exp_sec = raw_sections["experience"]
        sub_hits = _extract_macro_calls(exp_sec, "resumeSubheading", 4)
        if sub_hits:
            parsed_exp: list[dict] = []
            for idx, (_, hit_end, args) in enumerate(sub_hits):
                next_start = sub_hits[idx + 1][0] if idx + 1 < len(sub_hits) else len(exp_sec)
                a0, a1, a2, a3 = [latex_to_plain_text(x) for x in args]
                has_d1 = bool(re.search(r"\d{4}|present|current", a1, re.I))
                has_d3 = bool(re.search(r"\d{4}|present|current", a3, re.I))
                dates_raw, loc = (a1, a3) if (has_d1 or not has_d3) else (a3, a1)
                st, en = _split_latex_dates(dates_raw)
                parsed_exp.append({
                    "role": a0,
                    "company": a2,
                    "location": loc,
                    "start": st,
                    "end": en,
                    "bullets": _extract_bullets_between(exp_sec[hit_end:next_start]),
                })
            if parsed_exp:
                experience = parsed_exp

    projects = fallback_draft["projects"]
    if "projects" in raw_sections:
        proj_sec = raw_sections["projects"]
        proj_hits = _extract_macro_calls(proj_sec, "resumeProjectHeading", 2)
        if proj_hits:
            parsed_proj: list[dict] = []
            for idx, (_, hit_end, args) in enumerate(proj_hits):
                next_start = proj_hits[idx + 1][0] if idx + 1 < len(proj_hits) else len(proj_sec)
                hrefs = _extract_macro_calls(args[0] + " " + args[1], "href", 2)
                link = next((h[2][0].strip() for h in hrefs if h[2][0].strip().lower().startswith("http")), "")
                left = latex_to_plain_text(args[0])
                right = latex_to_plain_text(args[1])
                parts = [p.strip() for p in re.split(r"\s*[|–—]\s*", left, maxsplit=1) if p.strip()]
                if not link and right.lower().startswith("http"):
                    link = right
                parsed_proj.append({
                    "name": parts[0] if parts else left,
                    "tech": parts[1] if len(parts) > 1 else "",
                    "link": link,
                    "bullets": _extract_bullets_between(proj_sec[hit_end:next_start]),
                })
            if parsed_proj:
                projects = parsed_proj

    education = fallback_draft["education"]
    if "education" in raw_sections:
        edu_sec = raw_sections["education"]
        edu_hits = _extract_macro_calls(edu_sec, "resumeSubheading", 4)
        if edu_hits:
            parsed_edu: list[dict] = []
            deg_pat = re.compile(r"\b(?:b\.?tech|b\.?e\.?|b\.?s\.?|m\.?tech|m\.?s\.?|m\.?c\.?a|b\.?c\.?a|bachelor|master|phd|diploma|associate|degree)\b", re.I)
            for _, _, args in edu_hits:
                a0, a1, a2, a3 = [latex_to_plain_text(x) for x in args]
                dates = a1 if re.search(r"\d{4}", a1) else (a3 if re.search(r"\d{4}", a3) else a1)
                loc = a3 if dates == a1 else a1
                if deg_pat.search(a0) and not deg_pat.search(a2):
                    deg_raw, school = a0, a2
                else:
                    school, deg_raw = a0, a2
                details = ""
                m_det = re.search(r"\(([^)]*(?:cgpa|gpa|%|grade|honors)[^)]*)\)", deg_raw, re.I)
                if m_det:
                    details = m_det.group(1).strip()
                    deg_raw = deg_raw.replace(m_det.group(0), "").strip()
                parsed_edu.append({
                    "degree": deg_raw,
                    "school": school,
                    "location": loc,
                    "dates": dates,
                    "details": details,
                })
            if parsed_edu:
                education = parsed_edu

    certifications = fallback_draft["certifications"]
    if "certifications" in raw_sections:
        cert_bullets = _extract_bullets_between(raw_sections["certifications"])
        if cert_bullets:
            certifications = []
            for cb in cert_bullets:
                m_c = re.match(r"^(.*?)\s*\(([^)]+)\)\s*$", cb)
                if m_c:
                    sub = [x.strip() for x in re.split(r"\s*[—–|-]\s*", m_c.group(2), maxsplit=1) if x.strip()]
                    certifications.append({
                        "name": m_c.group(1).strip(),
                        "issuer": sub[0] if sub else "",
                        "date": sub[1] if len(sub) > 1 else "",
                    })
                else:
                    parts = [p.strip() for p in re.split(r"\s+[|–—-]\s+", cb) if p.strip()]
                    certifications.append({
                        "name": parts[0] if parts else cb,
                        "issuer": parts[1] if len(parts) > 1 else "",
                        "date": parts[2] if len(parts) > 2 else "",
                    })

    return normalize_draft({
        "template": "latex",
        "accent_color": fallback_draft.get("accent_color", DEFAULT_ACCENT),
        "personal": {
            "full_name": full_name or fallback_draft["personal"]["full_name"],
            "headline": headline or fallback_draft["personal"]["headline"],
            "email": email or fallback_draft["personal"]["email"],
            "phone": phone or fallback_draft["personal"]["phone"],
            "location": fallback_draft["personal"]["location"],
            "links": links or fallback_draft["personal"]["links"],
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
    """Render a crisp, single-column ATS-friendly PDF (including dense 1-page Overleaf LaTeX style)."""
    d = normalize_draft(draft)
    tpl = d["template"]
    is_latex = tpl == "latex"
    accent = _hex_to_rgb01(d["accent_color"])
    dark = (0.06, 0.07, 0.10) if is_latex else (0.08, 0.10, 0.15)
    muted = (0.28, 0.31, 0.36) if is_latex else (0.34, 0.39, 0.47)
    rule_rgb = dark if is_latex else (accent if tpl == "modern" else (0.75, 0.78, 0.84))

    total_bullets = sum(len([b for b in e["bullets"] if b.strip()]) for e in d["experience"]) + sum(
        len([b for b in pr["bullets"] if b.strip()]) for pr in d["projects"]
    )
    compact = is_latex and (total_bullets + len(d["skills"]) >= 8)
    pdf = _SimplePdfBuilder(
        serif=(tpl in ("classic", "latex")),
        margin_x=34.0 if is_latex else 44.0,
        margin_y=32.0 if is_latex else 40.0,
    )
    p = d["personal"]
    center_hdr = tpl in ("classic", "latex")

    if p["full_name"]:
        pdf.draw_wrapped(
            p["full_name"],
            size=17.5 if is_latex else (20.0 if tpl != "minimal" else 18.0),
            leading=20.0 if is_latex else 24.0,
            font="F2",
            bold=True,
            rgb=accent if tpl == "modern" else dark,
            center=center_hdr,
        )
    if p["headline"]:
        pdf.draw_wrapped(
            p["headline"],
            size=9.8 if is_latex else 10.8,
            leading=12.6 if is_latex else 14.5,
            font="F3" if tpl in ("classic", "latex") else "F2",
            bold=(tpl not in ("classic", "latex")),
            rgb=muted,
            center=center_hdr,
        )
    contact_bits = [x for x in (p["email"], p["phone"], p["location"]) if x] + p["links"]
    if contact_bits:
        pdf.draw_wrapped(
            "  |  ".join(contact_bits),
            size=8.6 if is_latex else 8.9,
            leading=11.4 if is_latex else 12.6,
            font="F1",
            rgb=muted,
            center=center_hdr,
        )
    pdf.space(2.5 if is_latex else 4.0)
    pdf.draw_line(
        pdf.margin_x,
        pdf.y,
        pdf.PAGE_W - pdf.margin_x,
        pdf.y,
        width=0.6 if is_latex else (1.1 if tpl == "modern" else 0.7),
        rgb=rule_rgb,
    )
    pdf.space(4.0 if is_latex else 6.0)

    body_sz = 9.0 if compact else (9.3 if is_latex else 9.5)
    body_lead = 11.7 if compact else (12.4 if is_latex else 13.1)

    def section_heading(title: str):
        pdf.ensure_space(28.0 if is_latex else 36.0)
        pdf.space(3.0 if is_latex else 5.0)
        label = title.upper()
        pdf.draw_wrapped(
            label,
            size=9.8 if is_latex else (10.2 if tpl != "minimal" else 9.6),
            leading=12.0 if is_latex else 13.5,
            font="F2",
            bold=True,
            rgb=accent if (tpl != "minimal" and not is_latex) else dark,
        )
        if tpl != "minimal":
            pdf.draw_line(
                pdf.margin_x,
                pdf.y + 1.5,
                pdf.PAGE_W - pdf.margin_x,
                pdf.y + 1.5,
                width=0.55 if is_latex else 0.6,
                rgb=(0.15, 0.17, 0.22) if is_latex else (0.82, 0.85, 0.90),
            )
            pdf.space(2.2 if is_latex else 3.5)
        else:
            pdf.space(2.0)

    if d["summary"]:
        section_heading("Summary")
        pdf.draw_wrapped(d["summary"], size=body_sz, leading=body_lead + 0.3, rgb=dark)

    skill_groups = [g for g in d["skills"] if g.get("items")]
    if skill_groups:
        section_heading("Technical Skills")
        for g in skill_groups:
            line = f"{g['category']}: {', '.join(g['items'])}"
            pdf.draw_wrapped(line, size=body_sz, leading=body_lead, rgb=dark)

    exp_blocks = [e for e in d["experience"] if e["role"] or e["company"] or e["bullets"]]
    if exp_blocks:
        section_heading("Experience")
        for idx, e in enumerate(exp_blocks):
            if idx > 0:
                pdf.space(2.5 if is_latex else 4.0)
            left = " - ".join([x for x in (e["role"], e["company"]) if x])
            dates = " - ".join([x for x in (e["start"], e["end"]) if x])
            right = " | ".join([x for x in (e["location"], dates) if x])
            if left or right:
                pdf.draw_left_right(
                    left,
                    right,
                    size=9.6 if is_latex else 10.2,
                    leading=12.6 if is_latex else 14.0,
                    left_font="F2",
                    right_font="F3",
                    left_rgb=dark,
                    right_rgb=muted,
                )
            for b in e["bullets"]:
                if b.strip():
                    pdf.draw_bullet(b.strip(), size=body_sz, leading=body_lead, rgb=dark)

    proj_blocks = [pr for pr in d["projects"] if pr["name"] or pr["bullets"]]
    if proj_blocks:
        section_heading("Projects")
        for idx, pr in enumerate(proj_blocks):
            if idx > 0:
                pdf.space(2.5 if is_latex else 4.0)
            left = pr["name"] + (f" ({pr['tech']})" if pr["tech"] else "")
            pdf.draw_left_right(
                left,
                pr["link"],
                size=9.5 if is_latex else 10.0,
                leading=12.5 if is_latex else 13.8,
                left_font="F2",
                right_font="F3",
                left_rgb=dark,
                right_rgb=muted,
            )
            for b in pr["bullets"]:
                if b.strip():
                    pdf.draw_bullet(b.strip(), size=body_sz, leading=body_lead, rgb=dark)

    edu_blocks = [ed for ed in d["education"] if ed["degree"] or ed["school"]]
    if edu_blocks:
        section_heading("Education")
        for idx, ed in enumerate(edu_blocks):
            if idx > 0:
                pdf.space(2.0 if is_latex else 3.0)
            left = " - ".join([x for x in (ed["degree"], ed["school"]) if x])
            right = " | ".join([x for x in (ed["location"], ed["dates"]) if x])
            pdf.draw_left_right(
                left,
                right,
                size=9.4 if is_latex else 9.9,
                leading=12.4 if is_latex else 13.6,
                left_font="F2",
                right_font="F3",
                left_rgb=dark,
                right_rgb=muted,
            )
            if ed["details"]:
                pdf.draw_wrapped(ed["details"], size=body_sz - 0.2, leading=body_lead - 0.3, rgb=muted)

    cert_blocks = [c for c in d["certifications"] if c["name"]]
    if cert_blocks:
        section_heading("Certifications")
        for c in cert_blocks:
            line = " | ".join([x for x in (c["name"], c["issuer"], c["date"]) if x])
            pdf.draw_bullet(line, size=body_sz, leading=body_lead - 0.2, rgb=dark)

    return pdf.build_bytes()


def cover_letter_to_pdf_bytes(
    profile: UserProfile,
    job_title: str,
    company: str,
    letter: str,
    recipient_name: str = "Hiring Team",
) -> bytes:
    """Render a clean, ATS-friendly 1-page Cover Letter PDF matched to the applicant's contact info."""
    dark = (0.08, 0.10, 0.15)
    muted = (0.35, 0.40, 0.48)
    accent = (0.12, 0.23, 0.54)
    pdf = _SimplePdfBuilder(serif=False, margin_x=54.0, margin_y=50.0)

    full_name = (getattr(profile, "full_name", "") or "Applicant").strip()
    email = (getattr(profile, "contact_email", "") or getattr(profile, "smtp_user", "") or "").strip()
    phone = (getattr(profile, "phone", "") or "").strip()
    location = (getattr(profile, "location", "") or "").strip()
    try:
        links = json.loads(getattr(profile, "links_json", "[]") or "[]")
    except Exception:
        links = []

    pdf.draw_wrapped(full_name, size=18.0, leading=22.0, font="F2", bold=True, rgb=accent)
    headline = (getattr(profile, "headline", "") or "").strip()
    if headline:
        pdf.draw_wrapped(headline, size=10.2, leading=14.0, font="F1", rgb=muted)
    contact_bits = [x for x in (email, phone, location) if x] + links[:2]
    if contact_bits:
        pdf.draw_wrapped("  |  ".join(contact_bits), size=8.9, leading=12.6, font="F1", rgb=muted)

    pdf.space(6)
    pdf.draw_line(pdf.margin_x, pdf.y, pdf.PAGE_W - pdf.margin_x, pdf.y, width=1.0, rgb=accent)
    pdf.space(14)

    today_str = datetime.utcnow().strftime("%B %d, %Y")
    pdf.draw_wrapped(today_str, size=9.6, leading=13.5, font="F1", rgb=muted)
    pdf.space(4)
    pdf.draw_wrapped(f"{recipient_name} — {company or 'Hiring Company'}", size=10.2, leading=14.0, font="F2", bold=True, rgb=dark)
    if job_title:
        pdf.draw_wrapped(f"Re: Application for {job_title}", size=10.0, leading=14.0, font="F2", bold=True, rgb=accent)
    pdf.space(10)

    clean_letter = (letter or "").replace("\r\n", "\n").strip()
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", clean_letter) if p.strip()]
    if not paragraphs:
        paragraphs = [
            f"Dear {recipient_name},",
            f"I am excited to apply for the {job_title or 'Software Engineering'} role at {company or 'your team'}.",
            f"Best regards,\n{full_name}",
        ]
    for para in paragraphs:
        for sub_line in para.splitlines():
            line_clean = sub_line.strip()
            if line_clean:
                pdf.draw_wrapped(line_clean, size=10.2, leading=14.8, font="F1", rgb=dark)
        pdf.space(7)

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

    font_name = "Georgia" if tpl in ("classic", "latex") else "Calibri"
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
        if tpl in ("classic", "latex"):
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
        if tpl in ("classic", "latex"):
            para.alignment = 1
        run = para.add_run(p["headline"])
        run.italic = tpl in ("classic", "latex")
        run.bold = tpl not in ("classic", "latex")
        run.font.size = Pt(10.5)
        run.font.color.rgb = muted_rgb

    contact_bits = [x for x in (p["email"], p["phone"], p["location"]) if x] + p["links"]
    if contact_bits:
        para = doc.add_paragraph()
        para.paragraph_format.space_before = Pt(0)
        para.paragraph_format.space_after = Pt(6)
        if tpl in ("classic", "latex"):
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


def resolve_base_resume_draft(profile: UserProfile) -> tuple[dict, bool]:
    """Return `(draft, has_saved_draft)` using saved editor draft, `.tex` source, or Overleaf default."""
    raw_saved = (getattr(profile, "resume_draft_json", "") or "").strip()
    if raw_saved:
        try:
            d = normalize_draft(json.loads(raw_saved))
            if d["experience"] or d["projects"] or d["skills"] or d["summary"]:
                return d, True
        except Exception:
            pass

    fname = (getattr(profile, "resume_filename", "") or "").lower()
    if fname.endswith(".tex"):
        raw_bytes = b""
        if getattr(profile, "resume_path", ""):
            try:
                from pathlib import Path
                p = Path(profile.resume_path)
                if p.is_file():
                    raw_bytes = p.read_bytes()
            except Exception:
                raw_bytes = b""
        if not raw_bytes and getattr(profile, "resume_blob", None):
            from backend.services.storage import unpack_resume_blob
            raw_bytes = unpack_resume_blob(profile.resume_blob)
        if raw_bytes:
            return parse_latex_to_draft(raw_bytes.decode("utf-8", errors="replace"), profile=profile), False

    d = parse_resume_to_draft(profile)
    # Default unedited resumes to the 1-page compact Overleaf LaTeX PDF template
    if d.get("template") == "modern":
        d["template"] = "latex"
    return d, False


def tailor_draft_for_job(
    profile: UserProfile,
    draft: dict,
    job_title: str = "",
    company: str = "",
    job_description: str = "",
    matched_skills: list[str] | None = None,
) -> tuple[dict, list[str], str]:
    """Adapt headline, summary, verified skills order, and project rank for a job without altering employers/dates."""
    d = normalize_draft(draft)
    custom_skills = json.loads(getattr(profile, "custom_skills_json", "[]") or "[]")
    jd_blob = f"{job_title or ''}\n{job_description or ''}".strip()
    jd_skills = find_skills(jd_blob, extra_skills=custom_skills) if jd_blob else []
    jd_kws = _extract_jd_keywords(jd_blob, extra_skills=custom_skills) if jd_blob else []

    # Build verified-skills lookup solely from the candidate's real profile, GitHub, and resume
    verified_map: dict[str, str] = {}
    for g in d["skills"]:
        for item in g.get("items") or []:
            verified_map.setdefault(item.strip().lower(), item.strip())
    for sk in get_profile_skills(profile):
        verified_map.setdefault(sk.strip().lower(), sk.strip())
    draft_txt_low = draft_to_plain_text(d).lower()
    for sk in find_skills(draft_txt_low, extra_skills=custom_skills):
        verified_map.setdefault(sk.strip().lower(), sk.strip())

    # Preserve exact JD ordering across real verified candidate skills
    matched_real: list[str] = []
    seen_low: set[str] = set()
    for raw_k in list(jd_skills) + list(matched_skills or []) + list(jd_kws):
        low = str(raw_k or "").strip().lower()
        if low in verified_map and low not in seen_low:
            seen_low.add(low)
            matched_real.append(verified_map[low])

    jd_kw_low = {str(k).lower() for k in jd_kws} | {str(k).lower() for k in jd_skills} | seen_low
    changes: list[str] = []

    # 1. Promote JD-matching verified skills to front of skill groups (+ add up to 3 missed verified skills)
    if matched_real:
        existing_skill_low = {s.strip().lower() for g in d["skills"] for s in (g.get("items") or [])}
        add_verified = [s for s in matched_real if s.lower() not in existing_skill_low][:3]
        if add_verified:
            if d["skills"]:
                d["skills"][0]["items"] = add_verified + d["skills"][0]["items"]
            else:
                d["skills"] = [{"category": "Technical Skills", "items": add_verified}]
        reordered_any = bool(add_verified)
        for g in d["skills"]:
            items = list(g.get("items") or [])
            if len(items) < 2:
                continue
            front = [s for s in items if s.strip().lower() in seen_low]
            back = [s for s in items if s.strip().lower() not in seen_low]
            combined = front + back
            if combined != items:
                g["items"] = combined
                reordered_any = True
        if reordered_any:
            changes.append(f"skills prioritized ({', '.join(matched_real[:4])})")

    # 2. Sort projects so highest JD keyword overlap is #1
    if len(d["projects"]) > 1 and jd_kw_low:
        orig_first = d["projects"][0].get("name", "")
        scored_projects = []
        for idx, pr in enumerate(d["projects"]):
            blob = f"{pr.get('name', '')} {pr.get('tech', '')} {' '.join(pr.get('bullets') or [])}".lower()
            overlap = sum(1 for kw in jd_kw_low if kw and re.search(r"(?<![\w+#.])" + re.escape(kw) + r"(?![\w+#])", blob))
            scored_projects.append((-overlap, idx, pr))
        scored_projects.sort(key=lambda x: (x[0], x[1]))
        if scored_projects[0][0] < 0:
            d["projects"] = [x[2] for x in scored_projects]
            new_first = d["projects"][0].get("name", "")
            if new_first and new_first != orig_first:
                changes.append(f"featured '{new_first}' first")

    # 3. Align headline cleanly to target role & real top matched skills
    clean_role = re.sub(r"\s*[\[(].*?[\])]\s*$", "", job_title or "").strip()[:54]
    clean_role = re.sub(r"\s+[-–—|]\s+.*$", "", clean_role).strip() or clean_role
    if clean_role and matched_real:
        tailored_hl = f"{clean_role} | {' · '.join(matched_real[:3])}"[:95]
        if tailored_hl.lower() != (d["personal"].get("headline") or "").lower():
            d["personal"]["headline"] = tailored_hl
            changes.append("headline aligned")

    # 4. Adapt summary opener cleanly around real matching stack without altering work history/dates
    if clean_role and matched_real:
        top_stack = ", ".join(matched_real[:4])
        orig_sum = (d.get("summary") or "").strip()
        if not orig_sum:
            d["summary"] = (
                f"{clean_role} experienced in designing and shipping scalable applications using {top_stack}."
            )
            changes.append("summary tailored")
        elif clean_role.lower() not in orig_sum[:90].lower():
            lead = f"{clean_role} focused on {top_stack}."
            merged = f"{lead} {orig_sum}"
            if len(merged) > 460:
                # Trim gently at word boundary to keep clean 1-page Overleaf density
                merged = merged[:455].rsplit(" ", 1)[0].rstrip(",;.") + "."
            d["summary"] = merged
            changes.append("summary focused")

    note = f"Tailored Resume PDF ({company or clean_role}): {'; '.join(changes[:3])}" if changes else ""
    return d, changes, note


def build_tailored_resume_for_job(
    profile: UserProfile,
    job_title: str = "",
    company: str = "",
    job_description: str = "",
    matched_skills: list[str] | None = None,
    require_ats_gate: bool = True,
) -> dict:
    """Build a verified, ATS-checked per-job tailored PDF on-the-fly with 0 extra DB storage."""
    base_draft, _ = resolve_base_resume_draft(profile)
    p = base_draft.get("personal") or {}
    if not ((p.get("email") or "").strip() and (base_draft.get("experience") or base_draft.get("projects"))):
        return {
            "used_tailored": False,
            "pdf_bytes": None,
            "filename": "",
            "note": "",
            "changes": [],
            "ats": None,
            "fallback_reason": "Base resume draft lacks contact email or experience/projects; keeping original file.",
        }

    tailored_draft, changes, note = tailor_draft_for_job(
        profile,
        base_draft,
        job_title=job_title,
        company=company,
        job_description=job_description,
        matched_skills=matched_skills,
    )
    pdf_bytes = draft_to_pdf_bytes(tailored_draft)

    name_slug = re.sub(r"[^A-Za-z0-9]+", "_", (p.get("full_name") or "Candidate").strip()).strip("_")[:24] or "Candidate"
    comp_slug = re.sub(r"[^A-Za-z0-9]+", "_", (company or "").strip()).strip("_")[:24]
    fname = f"{name_slug}_Resume_{comp_slug}.pdf" if comp_slug else f"{name_slug}_Resume.pdf"

    custom_skills = json.loads(getattr(profile, "custom_skills_json", "[]") or "[]")
    jd_blob = f"{job_title or ''}\n{job_description or ''}".strip()
    ats_rep = analyze_resume_ats(
        resume_text=draft_to_plain_text(tailored_draft),
        filename=fname,
        raw_bytes=pdf_bytes,
        job_description=jd_blob,
        custom_skills=custom_skills,
    )
    if require_ats_gate and not ats_rep.get("ats_friendly", False):
        blockers = "; ".join(ats_rep.get("gate_blockers") or ["ATS pre-check failed"])
        return {
            "used_tailored": False,
            "pdf_bytes": None,
            "filename": "",
            "note": "",
            "changes": changes,
            "ats": ats_rep,
            "fallback_reason": f"ATS gate fallback to original PDF ({blockers})",
        }

    return {
        "used_tailored": True,
        "pdf_bytes": pdf_bytes,
        "filename": fname,
        "note": note,
        "changes": changes,
        "ats": ats_rep,
        "fallback_reason": "",
    }
