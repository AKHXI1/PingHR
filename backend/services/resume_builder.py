import io
import json
import re
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any

from backend.models import UserProfile
from backend.services.ats_checker import (
    _ACTION_VERBS,
    _CLICHE_FLUFF_RE,
    _CREATIVE_NOISE_TOOLS,
    _extract_jd_keywords,
    analyze_resume_ats,
)
from backend.services.matcher import (
    expand_latex_macros,
    extract_latex_macros,
    find_skills,
    get_profile_skills,
    latex_to_plain_text,
    read_latex_args,
    read_latex_bracket_opt,
    read_latex_group,
    strip_latex_comments,
    unescape_latex_url,
)

VALID_TEMPLATES = ("modern", "classic", "minimal", "latex")
DEFAULT_ACCENT = "#1e3a8a"

_SECTION_HEADERS = {
    "summary": re.compile(
        r"^(?:professional\s+summary|executive\s+summary|career\s+summary|summary|profile|about\s+me|objective|career\s+objective)$",
        re.I,
    ),
    "skills": re.compile(
        r"^(?:technical\s+skills|core\s+skills|skills|technologies|tech\s+stack|skills\s*&\s*tools|skills\s*&\s*expertise|competencies|core\s+competencies|key\s+skills|programming\s+languages)$",
        re.I,
    ),
    "experience": re.compile(
        r"^(?:work\s+experience|professional\s+experience|relevant\s+experience|industry\s+experience|experience|employment\s+history|employment|work\s+history|internships?|career\s+history)$",
        re.I,
    ),
    "projects": re.compile(
        r"^(?:technical\s+projects?|software\s+projects?|engineering\s+projects?|academic\s+projects?|major\s+projects?|mini\s+projects?|projects?|key\s+projects?|personal\s+projects?|selected\s+projects?|notable\s+projects?)$",
        re.I,
    ),
    "leadership": re.compile(
        r"^(?:leadership(?:\s*&\s*community(?:\s+involvement)?)?|community\s+involvement|extracurricular(?:\s+activities)?|co-?curricular(?:\s+activities)?|positions?\s+of\s+responsibility|volunteering(?:\s+experience)?|activities(?:\s*&\s*leadership)?)$",
        re.I,
    ),
    "education": re.compile(
        r"^(?:education|academic\s+background|academic\s+qualifications?|academics|qualifications?|education\s*&\s*training)$",
        re.I,
    ),
    "certifications": re.compile(
        r"^(?:certifications?|licenses?\s*&\s*certifications?|awards?\s*&\s*certifications?|honors?\s*&\s*awards?|awards?\s*&\s*honors?|achievements?|awards?|honors?|courses?|publications?)$",
        re.I,
    ),
}

_DATE_RANGE_RE = re.compile(
    r"((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?,?\s+\d{4}|\d{1,2}/\d{4}|\b(?:19|20)\d{2})\s*(?:[-–—]+|\bto\b)\s*((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?,?\s+\d{4}|\d{1,2}/\d{4}|\b(?:19|20)\d{2}|Present|Current|Now|Ongoing)",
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


_MONTH_CAP_RE = re.compile(
    r"\b(january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|present|current|ongoing)\b",
    re.I,
)


def _capitalize_months(val: str) -> str:
    if not val:
        return ""
    return _MONTH_CAP_RE.sub(lambda m: m.group(1).capitalize(), val)


def _clean_hex_color(color: Any) -> str:
    s = _clean_str(color, 16)
    if re.fullmatch(r"#[0-9a-fA-F]{6}", s):
        return s.lower()
    return DEFAULT_ACCENT


_LEADERSHIP_TECH_RE = re.compile(r"^(?:leadership\s*&\s*community|.*\s*·\s*leadership)$", re.I)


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
            "start": _capitalize_months(_clean_str(item.get("start"), 50)),
            "end": _capitalize_months(_clean_str(item.get("end"), 50)),
            "bullets": bullets[:15],
        })

    projects_out = []
    seen_exp_keys = {
        (e.get("role", "").lower(), e.get("company", "").lower())
        for e in experience_out
    }
    for item in (data.get("projects") or []):
        if not isinstance(item, dict):
            continue
        raw_bullets = item.get("bullets") or []
        if isinstance(raw_bullets, str):
            bullets = [_BULLET_PREFIX_RE.sub("", b.strip()) for b in raw_bullets.splitlines() if b.strip()]
        else:
            bullets = [_BULLET_PREFIX_RE.sub("", _clean_str(b, 600)) for b in raw_bullets if _clean_str(b, 600)]
        proj_name = _clean_str(item.get("name"), 160)
        proj_tech = _clean_str(item.get("tech"), 220)
        if _LEADERSHIP_TECH_RE.match(proj_tech):
            comp_name = re.sub(r"\s*·\s*Leadership$", "", proj_tech, flags=re.I).strip()
            if not comp_name or comp_name.lower() == "leadership & community":
                comp_name = "College Leadership"
            role_name = proj_name or "Leadership Role"
            exp_key = (role_name.lower(), comp_name.lower())
            if exp_key not in seen_exp_keys:
                seen_exp_keys.add(exp_key)
                experience_out.append({
                    "role": role_name,
                    "company": comp_name,
                    "location": "",
                    "start": "",
                    "end": "",
                    "bullets": bullets[:15],
                })
            continue
        projects_out.append({
            "name": proj_name,
            "tech": proj_tech,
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
            "dates": _capitalize_months(_clean_str(item.get("dates"), 60)),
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


_REPO_ACRONYMS = {"ai", "api", "apis", "ml", "ui", "ux", "erp", "sql", "cli", "pdf", "ats", "pos", "llm", "nlp", "ocr", "crm", "iot"}


def _format_repo_title(raw_name: str) -> str:
    name = (raw_name or "").strip()
    if not name:
        return ""
    if " " not in name and ("-" in name or "_" in name):
        parts = [p for p in re.split(r"[-_]+", name) if p]
        out = []
        for p in parts:
            if p.lower() in _REPO_ACRONYMS:
                out.append(p.upper() if p.lower() != "apis" else "APIs")
            elif p.isupper() or any(c.isupper() for c in p[1:]):
                out.append(p)
            else:
                out.append(p.capitalize())
        return " ".join(out)
    return name


_TECH_DISPLAY_MAP = {
    "python": "Python", "javascript": "JavaScript", "typescript": "TypeScript",
    "html": "HTML", "css": "CSS", "scss": "SCSS", "sql": "SQL",
    "node.js": "Node.js", "react": "React", "next.js": "Next.js",
    "fastapi": "FastAPI", "django": "Django", "flask": "Flask",
    "express": "Express", "postgresql": "PostgreSQL", "mongodb": "MongoDB",
    "tensorflow": "TensorFlow", "pytorch": "PyTorch", "docker": "Docker",
    "kubernetes": "Kubernetes", "machine learning": "Machine Learning",
    "computer vision": "Computer Vision", "chrome extension": "Chrome Extension",
    "handlebars": "Handlebars", "tailwind": "Tailwind CSS", "git": "Git",
}


def github_projects_to_draft_entries(gh_data: dict | None, limit: int = 40) -> list[dict]:
    """Convert cached/synced GitHub repositories into clean ResumeDraft project items."""
    if not isinstance(gh_data, dict):
        return []
    entries: list[dict] = []
    for repo in (gh_data.get("projects") or [])[:limit]:
        if not isinstance(repo, dict) or repo.get("fork"):
            continue
        raw_name = (repo.get("name") or "").strip()
        if not raw_name:
            continue
        display_name = _format_repo_title(raw_name)
        seen_tech: set[str] = set()
        tech_list: list[str] = []
        primary_lang = [repo.get("language")] if repo.get("language") else []
        for tok in list(repo.get("languages") or []) + primary_lang + list(repo.get("skills") or []):
            t_raw = str(tok or "").strip()
            if not t_raw:
                continue
            disp = _TECH_DISPLAY_MAP.get(t_raw.lower(), t_raw if any(c.isupper() for c in t_raw) else t_raw.title())
            key = disp.lower()
            if key not in seen_tech:
                seen_tech.add(key)
                tech_list.append(disp)
        tech_str = ", ".join(tech_list[:6])

        raw_summary_lines = [
            re.sub(r"\s+", " ", str(ln or "").strip())
            for ln in (repo.get("summary_lines") or [])
            if str(ln or "").strip()
        ]
        desc = re.sub(r"\s+", " ", (repo.get("description") or "").strip())
        bullets: list[str] = []
        for ln in raw_summary_lines[:2]:
            b = ln[0].upper() + ln[1:] if len(ln) > 1 else ln.upper()
            if not b.endswith((".", "!", "?")):
                b += "."
            if b not in bullets:
                bullets.append(b)
        if not bullets and desc:
            b = desc[0].upper() + desc[1:] if len(desc) > 1 else desc.upper()
            if not b.endswith((".", "!", "?")):
                b += "."
            bullets.append(b)
        if not bullets and tech_str:
            bullets.append(f"Built {display_name} using {tech_str}.")

        concept = re.sub(r"\s+", " ", (repo.get("concept") or desc or "").strip())
        if not concept and bullets:
            concept = bullets[0]

        entries.append({
            "name": display_name,
            "repo_name": raw_name,
            "concept": concept[:180],
            "tech": tech_str,
            "link": (repo.get("url") or "").strip(),
            "bullets": bullets[:2],
            "stars": int(repo.get("stars") or 0),
            "language": (repo.get("language") or "").strip(),
            "readme_found": bool(repo.get("readme_found")),
            "readme_excerpt": (repo.get("readme_excerpt") or "").strip()[:600],
        })
    return entries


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
                comp_raw = _DATE_RANGE_RE.sub("", ln).strip(" |,-–—")
                comp_parts = [p.strip() for p in re.split(r"\s*[|—]\s*", comp_raw, maxsplit=1) if p.strip()]
                cur_exp["company"] = comp_parts[0] if comp_parts else comp_raw
                if len(comp_parts) > 1 and not cur_exp["location"]:
                    cur_exp["location"] = comp_parts[1]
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

    # College Leadership / Community Involvement entries belong under Experience, never under Projects
    if sections["leadership"]:
        cur_lead: dict | None = None
        for ln in _unwrap_bullet_lines(sections["leadership"]):
            is_bullet = bool(_BULLET_PREFIX_RE.match(ln))
            if is_bullet:
                btxt = _BULLET_PREFIX_RE.sub("", ln).strip()
                if cur_lead is None:
                    cur_lead = {
                        "role": "Leadership Role",
                        "company": "College Leadership",
                        "location": "",
                        "start": "",
                        "end": "",
                        "bullets": [],
                    }
                    experience.append(cur_lead)
                if btxt:
                    cur_lead["bullets"].append(btxt)
            elif cur_lead is None or (len(cur_lead["bullets"]) > 0 and len(ln) < 95 and not ln.endswith(".")):
                parts = [p.strip() for p in re.split(r"\s*[|–—]\s*", ln, maxsplit=1) if p.strip()]
                role_v = parts[0] if parts else ln
                comp_v = parts[1] if len(parts) > 1 else "College Leadership"
                cur_lead = {
                    "role": role_v,
                    "company": comp_v,
                    "location": "",
                    "start": "",
                    "end": "",
                    "bullets": [],
                }
                experience.append(cur_lead)
            elif cur_lead["company"] == "College Leadership" and len(ln) < 90 and not ln.endswith("."):
                cur_lead["company"] = ln
            else:
                cur_lead["bullets"].append(ln)

    # Fallback: pull top GitHub repos if no projects parsed
    if not projects:
        try:
            gh = json.loads(getattr(profile, "github_cache_json", "{}") or "{}")
            for pr in github_projects_to_draft_entries(gh, limit=3):
                projects.append({
                    "name": pr["name"],
                    "tech": pr["tech"],
                    "link": pr["link"],
                    "bullets": pr["bullets"],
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


_ROLE_HINT_RE = re.compile(
    r"\b(?:developer|engineer|intern|trainee|architect|analyst|designer|scientist|manager|lead|specialist|consultant|administrator|programmer|coordinator|associate|fellow|assistant|researcher|head|director|officer|founder|freelancer|technician|devops|sre|qa)\b",
    re.I,
)
_COMPANY_HINT_RE = re.compile(
    r"\b(?:inc\.?|ltd\.?|llc|llp|pvt\.?|corp\.?|corporation|technologies|technology|solutions|systems|services|studio|studios|labs|group|enterprises|holdings|university|college|institute|school|freelance|agency|partners|ventures|consulting)\b",
    re.I,
)
_DEGREE_HINT_RE = re.compile(
    r"\b(?:b\.?tech|m\.?tech|b\.?e\.?|m\.?e\.?|b\.?s\.?|m\.?s\.?|b\.?sc\.?|m\.?sc\.?|b\.?c\.?a|m\.?c\.?a|b\.?b\.?a|m\.?b\.?a|bachelor|master|ph\.?d|doctorate|diploma|associate|degree|higher\s+secondary|secondary\s+school|class\s*x+|high\s+school|sslc|hsc|puc)\b",
    re.I,
)
_SCHOOL_HINT_RE = re.compile(
    r"\b(?:university|college|institute|school|academy|polytechnic|iit|nit|iiit|bits)\b",
    re.I,
)
_SINGLE_DATE_RE = re.compile(
    r"^(?:(?:expected\s+)?(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?,?\s+\d{4}|(?:19|20)\d{2}|Present|Current|Ongoing)$",
    re.I,
)
_PHONE_RE = re.compile(
    r"(?:\+\d{1,3}[\s.-]?)?(?:\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}|\d{4,5}[\s.-]?\d{5,6})"
)
_LINK_RE = re.compile(
    r"(?:https?://[^\s,;|)>\]}]+|(?:www\.)?(?:github\.com|linkedin\.com/in|gitlab\.com)/[^\s,;|)>\]}]+)",
    re.I,
)


def _canon_url_key(url: str) -> str:
    s = (url or "").strip().lower()
    s = re.sub(r"^https?://", "", s)
    s = re.sub(r"^www\.", "", s)
    return s.rstrip("/")


def _normalize_link_url(raw_url: str) -> str:
    s = unescape_latex_url(raw_url).rstrip(".,;)")
    if s and not re.match(r"^(?:https?://|mailto:)", s, re.I):
        s = f"https://{s}"
    return s


def _add_unique_link(links: list[str], seen_keys: set[str], raw_url: str) -> None:
    norm = _normalize_link_url(raw_url)
    if not norm or norm.lower().startswith("mailto:"):
        return
    key = _canon_url_key(norm)
    if key and key not in seen_keys:
        seen_keys.add(key)
        links.append(norm)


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
        out: list[str] = []
        for _, _, args in items:
            txt = re.sub(r"\s+", " ", latex_to_plain_text(args[0])).strip()
            if txt:
                out.append(txt)
        return out

    bullets: list[str] = []
    for part in re.split(r"\\item\b", chunk)[1:]:
        opt = read_latex_bracket_opt(part, 0)
        if opt:
            part = part[opt[1]:]
        part = re.split(r"\\resumeItemListEnd|\\end\{(?:itemize|enumerate)\}", part, maxsplit=1)[0]
        cleaned = re.sub(r"\s+", " ", latex_to_plain_text(part)).strip()
        cleaned = _BULLET_PREFIX_RE.sub("", cleaned).strip()
        if cleaned:
            bullets.append(cleaned)
    return bullets


def _split_latex_dates(s: str) -> tuple[str, str]:
    clean = latex_to_plain_text(s).replace("--", "–")
    parts = [p.strip() for p in re.split(r"\s*(?:–|—|-|\bto\b)\s*", clean, maxsplit=1) if p.strip()]
    if len(parts) == 2:
        return parts[0], parts[1]
    return clean, ""


def _find_latex_sections(body: str) -> list[tuple[int, int, str]]:
    """Locate `\\section`, `\\cvsection`, `\\resheading`, and `\\begin{rSection}` boundaries."""
    markers: list[tuple[int, int, str]] = []
    sec_pat = re.compile(r"\\(?:section|cvsection|resheading|sectiontitle)\*?\s*")
    pos = 0
    while True:
        m = sec_pat.search(body, pos)
        if not m:
            break
        cur = m.end()
        opt = read_latex_bracket_opt(body, cur)
        if opt and "\n" not in opt[0]:
            cur = opt[1]
        args = read_latex_args(body, cur, 1)
        if args:
            title = latex_to_plain_text(args[0][0])
            markers.append((m.start(), args[1], title))
            pos = args[1]
        else:
            pos = m.end()

    rsec_pat = re.compile(r"\\begin\s*\{rSection\}")
    pos = 0
    while True:
        m = rsec_pat.search(body, pos)
        if not m:
            break
        args = read_latex_args(body, m.end(), 1)
        if args:
            title = latex_to_plain_text(args[0][0])
            markers.append((m.start(), args[1], title))
            pos = args[1]
        else:
            pos = m.end()

    markers.sort(key=lambda x: x[0])
    deduped: list[tuple[int, int, str]] = []
    for item in markers:
        if not deduped or item[0] >= deduped[-1][1]:
            deduped.append(item)
    return deduped


def _find_top_level_latex_lists(src: str) -> list[tuple[int, int, int, int, str]]:
    """Return `(start, inner_start, inner_end, end, opt_str)` for depth-0 `itemize`/`enumerate` blocks."""
    tok_pat = re.compile(r"\\(begin|end)\s*\{(itemize|enumerate)\}")
    results: list[tuple[int, int, int, int, str]] = []
    depth = 0
    cur_start = -1
    cur_inner_start = -1
    cur_opt = ""
    pos = 0
    n = len(src)

    while pos < n:
        m = tok_pat.search(src, pos)
        if not m:
            break
        kind = m.group(1)
        after = m.end()
        if kind == "begin":
            opt_str = ""
            opt = read_latex_bracket_opt(src, after)
            if opt:
                opt_str = opt[0]
                after = opt[1]
            if depth == 0:
                cur_start = m.start()
                cur_inner_start = after
                cur_opt = opt_str
            depth += 1
            pos = after
        else:
            if depth > 0:
                depth -= 1
                if depth == 0 and cur_start != -1:
                    results.append((cur_start, cur_inner_start, m.start(), after, cur_opt))
                    cur_start = -1
            pos = after
    return results


def _split_depth0_items(inner: str) -> list[str]:
    """Split a list body at `\\item` tokens occurring at nesting depth 0."""
    tok_pat = re.compile(r"\\(begin|end)\s*\{(itemize|enumerate)\}|(\\item\b)")
    depth = 0
    splits: list[int] = []
    ends: list[int] = []
    pos = 0
    n = len(inner)

    while pos < n:
        m = tok_pat.search(inner, pos)
        if not m:
            break
        if m.group(1) == "begin":
            depth += 1
            after = m.end()
            opt = read_latex_bracket_opt(inner, after)
            pos = opt[1] if opt else after
        elif m.group(1) == "end":
            if depth > 0:
                depth -= 1
            pos = m.end()
        else:
            if depth == 0:
                after = m.end()
                opt = read_latex_bracket_opt(inner, after)
                splits.append(m.start())
                ends.append(opt[1] if opt else after)
                pos = opt[1] if opt else after
            else:
                pos = m.end()

    if not splits:
        return []
    slices: list[str] = []
    for idx, content_start in enumerate(ends):
        content_end = splits[idx + 1] if idx + 1 < len(splits) else len(inner)
        chunk = inner[content_start:content_end]
        if chunk.strip():
            slices.append(chunk)
    return slices


def _split_header_subblocks(before: str) -> list[str]:
    """Split a pre-list chunk into separate entry headers when it holds multiple distinct entries."""
    txt = (before or "").strip()
    if not txt:
        return []
    tab_starts = [m.start() for m in re.finditer(r"\\begin\s*\{tabular[*xXy]?\}", txt)]
    if len(tab_starts) >= 2:
        blocks = [txt[tab_starts[i]:(tab_starts[i + 1] if i + 1 < len(tab_starts) else len(txt))].strip() for i in range(len(tab_starts))]
        prefix = txt[:tab_starts[0]].strip()
        if prefix and latex_to_plain_text(prefix):
            blocks.insert(0, prefix)
        return [b for b in blocks if latex_to_plain_text(b)]

    paras = [p.strip() for p in re.split(r"\n\s*\n", txt) if p.strip() and latex_to_plain_text(p)]
    if len(paras) >= 2:
        entry_like = sum(
            1 for p in paras
            if _DATE_RANGE_RE.search(latex_to_plain_text(p)) or "\\textbf" in p or "\\begin{tabular" in p
        )
        if entry_like >= 2:
            return paras
    return [txt] if latex_to_plain_text(txt) else []


def _extract_latex_entries_and_bullets(sec_tex: str) -> list[tuple[str, list[str]]]:
    """Extract `(header_tex, bullets)` entry pairs from any standard Overleaf section body."""
    entries: list[tuple[str, list[str]]] = []
    lists = _find_top_level_latex_lists(sec_tex)
    if not lists:
        for blk in _split_header_subblocks(sec_tex):
            if "\\resumeItem" in blk:
                first_item = blk.find("\\resumeItem")
                entries.append((blk[:first_item].strip(), _extract_bullets_between(blk[first_item:])))
            else:
                entries.append((blk, []))
        return entries

    pos = 0
    for l_start, i_start, i_end, l_end, opt_str in lists:
        before = sec_tex[pos:l_start]
        inner = sec_tex[i_start:i_end]
        nested = _find_top_level_latex_lists(inner)
        has_empty_label = bool(re.search(r"label\s*=\s*(?:\{\s*\}|\s*(?:,|\]|$))", opt_str or ""))
        is_outer = has_empty_label or bool(nested)

        if is_outer:
            for blk in _split_header_subblocks(before):
                entries.append((blk, []))
            item_slices = _split_depth0_items(inner)
            if item_slices:
                for it_tex in item_slices:
                    it_nested = _find_top_level_latex_lists(it_tex)
                    if it_nested:
                        bullets: list[str] = []
                        hdr_parts: list[str] = []
                        it_pos = 0
                        for nl_s, _, _, nl_e, _ in it_nested:
                            hdr_parts.append(it_tex[it_pos:nl_s])
                            bullets.extend(_extract_bullets_between(it_tex[nl_s:nl_e]))
                            it_pos = nl_e
                        hdr_parts.append(it_tex[it_pos:])
                        hdr_tex = "\n".join(p for p in hdr_parts if p.strip())
                    else:
                        hdr_tex = it_tex
                        bullets = _extract_bullets_between(it_tex) if "\\resumeItem" in it_tex else []
                    if latex_to_plain_text(hdr_tex) or bullets:
                        entries.append((hdr_tex, bullets))
            else:
                entries.extend(_extract_latex_entries_and_bullets(inner))
        else:
            bullets = _extract_bullets_between(sec_tex[l_start:l_end])
            blocks = _split_header_subblocks(before)
            if blocks:
                for blk in blocks[:-1]:
                    entries.append((blk, []))
                entries.append((blocks[-1], bullets))
            elif entries and not entries[-1][1]:
                entries[-1] = (entries[-1][0], bullets)
            elif bullets:
                entries.append(("", bullets))
        pos = l_end

    tail = sec_tex[pos:]
    for blk in _split_header_subblocks(tail):
        entries.append((blk, []))
    return entries


def _strip_dates_from_lines(lines: list[str]) -> tuple[list[str], str, str]:
    """Extract `(cleaned_lines, start, end)` across 1+ header lines."""
    start, end = "", ""
    cleaned: list[str] = []
    for ln in lines:
        ln_clean = _BULLET_PREFIX_RE.sub("", ln).strip()
        if not ln_clean:
            continue
        m = _DATE_RANGE_RE.search(ln_clean)
        if m and not (start or end):
            start, end = m.group(1).strip(), m.group(2).strip()
            ln_clean = (ln_clean[:m.start()] + " " + ln_clean[m.end():]).strip(" |,-–—")
        else:
            segs = [s.strip() for s in re.split(r"\s*\|\s*", ln_clean) if s.strip()]
            kept_segs: list[str] = []
            for s in segs:
                if not start and _SINGLE_DATE_RE.fullmatch(s):
                    start = s
                else:
                    kept_segs.append(s)
            ln_clean = " | ".join(kept_segs)
        if ln_clean:
            cleaned.append(ln_clean)
    return cleaned, start, end


def _parse_latex_exp_header(header_tex: str) -> dict:
    plain = latex_to_plain_text(header_tex)
    raw_lines = [ln.strip() for ln in plain.splitlines() if ln.strip()]
    lines, start, end = _strip_dates_from_lines(raw_lines)
    line_segs = [
        [s.strip() for s in re.split(r"\s*[|—]\s*", ln) if s.strip()]
        for ln in lines
    ]
    line_segs = [segs for segs in line_segs if segs]

    role, company, location = "", "", ""
    if len(line_segs) == 1:
        segs = line_segs[0]
        if len(segs) == 1:
            role, company, _, _ = _split_role_company(segs[0])
        elif len(segs) == 2:
            if re.search(r"\s+[–—@]\s+|\s+at\s+", segs[0]) and not re.search(r"\s+[–—@]\s+|\s+at\s+", segs[1]):
                role, company, _, _ = _split_role_company(segs[0])
                location = segs[1]
            elif _COMPANY_HINT_RE.search(segs[0]) and _ROLE_HINT_RE.search(segs[1]) and not _ROLE_HINT_RE.search(segs[0]):
                company, role = segs[0], segs[1]
            else:
                role, company = segs[0], segs[1]
        else:
            role, company, location = segs[0], segs[1], ", ".join(segs[2:])
    elif len(line_segs) >= 2:
        s0, s1 = line_segs[0], line_segs[1]
        if len(s0) >= 2 and len(s1) == 1:
            if _ROLE_HINT_RE.search(s1[0]) and not _ROLE_HINT_RE.search(s0[0]):
                company, location, role = s0[0], ", ".join(s0[1:]), s1[0]
            else:
                role, company, location = s0[0], s0[1], s1[0]
        elif len(s0) == 1 and len(s1) >= 2:
            if _COMPANY_HINT_RE.search(s0[0]) and _ROLE_HINT_RE.search(s1[0]) and not _ROLE_HINT_RE.search(s0[0]):
                company, role, location = s0[0], s1[0], ", ".join(s1[1:])
            else:
                role, company, location = s0[0], s1[0], ", ".join(s1[1:])
        else:
            if _COMPANY_HINT_RE.search(s0[0]) and _ROLE_HINT_RE.search(s1[0]) and not _ROLE_HINT_RE.search(s0[0]):
                company, role = s0[0], s1[0]
            else:
                role, company = s0[0], s1[0]
            if len(s1) >= 2:
                location = ", ".join(s1[1:])
            elif len(s0) >= 2:
                location = ", ".join(s0[1:])
            elif len(line_segs) >= 3:
                location = ", ".join(line_segs[2])

    return {
        "role": role,
        "company": company,
        "location": location,
        "start": start,
        "end": end,
    }


def _parse_latex_proj_header(header_tex: str) -> dict:
    link = ""
    cleaned_tex = header_tex
    for _, _, h_args in _extract_macro_calls(header_tex, "href", 2):
        url = _normalize_link_url(h_args[0])
        if url.lower().startswith("http"):
            if not link:
                link = url
            lbl_plain = latex_to_plain_text(h_args[1]).strip().lower()
            if lbl_plain in ("github", "live", "live demo", "demo", "link", "repo", "source", "code", "website", "portfolio"):
                cleaned_tex = re.sub(
                    r"\\href\s*\{" + re.escape(h_args[0]) + r"\}\s*\{" + re.escape(h_args[1]) + r"\}",
                    "",
                    cleaned_tex,
                    count=1,
                )
    if not link:
        for _, _, u_args in _extract_macro_calls(header_tex, "url", 1):
            url = _normalize_link_url(u_args[0])
            if url.lower().startswith("http"):
                link = url
                break

    plain = latex_to_plain_text(cleaned_tex)
    if not link:
        m_u = _LINK_RE.search(plain)
        if m_u:
            link = _normalize_link_url(m_u.group(0))
    if link:
        no_scheme = re.sub(r"^https?://(?:www\.)?", "", link, flags=re.I).rstrip("/")
        plain = re.sub(re.escape(link), "", plain, flags=re.I)
        if no_scheme:
            plain = re.sub(re.escape(no_scheme), "", plain, flags=re.I)

    lines = [_BULLET_PREFIX_RE.sub("", ln).strip(" |–—-") for ln in plain.splitlines() if ln.strip(" |–—-\t")]
    extra_bullets: list[str] = []
    if len(lines) >= 2 and (len(lines[-1]) > 85 or lines[-1].endswith(".")):
        head_lines = [lines[0]]
        for ln in lines[1:]:
            if len(ln) > 85 or ln.endswith("."):
                extra_bullets.append(ln)
            else:
                head_lines.append(ln)
        lines = head_lines

    segs: list[str] = []
    for ln in lines:
        for s in re.split(r"\s*[|–—]\s*", ln):
            s = s.strip()
            if s and s.lower() not in ("github", "live demo", "demo", "link", "source"):
                segs.append(s)

    name = segs[0] if segs else ""
    tech_parts = [s for s in segs[1:] if not _DATE_RANGE_RE.fullmatch(s) and not _SINGLE_DATE_RE.fullmatch(s)]
    tech = ", ".join(tech_parts) if len(tech_parts) > 1 else (tech_parts[0] if tech_parts else "")
    return {"name": name, "tech": tech, "link": link, "extra_bullets": extra_bullets}


def _parse_latex_edu_entry(header_tex: str, bullets: list[str]) -> dict:
    plain = latex_to_plain_text(header_tex)
    raw_lines = [_BULLET_PREFIX_RE.sub("", ln).strip() for ln in plain.splitlines() if ln.strip()]
    lines, start, end = _strip_dates_from_lines(raw_lines)
    dates = " – ".join(x for x in (start, end) if x)

    segs: list[str] = []
    for ln in lines:
        for s in re.split(r"\s*[|—]\s*", ln):
            s = s.strip()
            if s:
                segs.append(s)

    degree, school, location, details = "", "", "", ""
    extra_details: list[str] = []
    leftover: list[str] = []
    for s in segs:
        m_gpa = re.search(r"\b(?:cgpa|gpa|percentage|grade|score)\s*[:\-]?\s*[\d./]+%?", s, re.I)
        m_paren = re.search(r"\(([^)]*(?:cgpa|gpa|%|grade|honors)[^)]*)\)", s, re.I)
        if m_paren:
            extra_details.append(m_paren.group(1).strip())
            s = s.replace(m_paren.group(0), "").strip(" ,-|")
        elif m_gpa and len(s) <= 40:
            extra_details.append(s)
            continue
        if not s:
            continue
        if _DEGREE_HINT_RE.search(s) and not degree:
            degree = s
        elif _SCHOOL_HINT_RE.search(s) and not school:
            school = s
        else:
            leftover.append(s)

    for s in leftover:
        if not school:
            school = s
        elif not degree:
            degree = s
        elif not location:
            location = s
        else:
            extra_details.append(s)

    for b in bullets:
        if b.strip():
            extra_details.append(b.strip())
    details = " • ".join(dict.fromkeys(extra_details))
    return {
        "degree": degree,
        "school": school,
        "location": location,
        "dates": dates,
        "details": details,
    }


def _parse_latex_header(header_tex: str, raw_no_comments: str, profile: UserProfile | None) -> dict:
    """Extract clean header fields (`full_name`, `headline`, `email`, `phone`, `location`, `links`) from `.tex`."""
    header_plain = latex_to_plain_text(header_tex)
    header_lines = [ln.strip(" |•\t") for ln in header_plain.splitlines() if ln.strip(" |•\t")]

    links: list[str] = []
    seen_links: set[str] = set()
    email = ""
    for _, _, href_args in _extract_macro_calls(header_tex, "href", 2):
        url = unescape_latex_url(href_args[0])
        if url.lower().startswith("mailto:"):
            if not email:
                email = url[7:].strip()
        elif url.lower().startswith("http") or "." in url:
            _add_unique_link(links, seen_links, url)

    for _, _, url_args in _extract_macro_calls(header_tex, "url", 1):
        _add_unique_link(links, seen_links, url_args[0])

    if not email:
        em = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", header_plain)
        if em:
            email = em.group(0)

    for bare in _LINK_RE.findall(header_plain):
        _add_unique_link(links, seen_links, bare)

    phone_m = _PHONE_RE.search(header_plain)
    phone = phone_m.group(0).strip() if phone_m else (profile.phone or "" if profile else "")

    full_name = ""
    name_hits = _extract_macro_calls(raw_no_comments, "name", 1)
    if name_hits:
        n_end = name_hits[0][1]
        n0 = latex_to_plain_text(name_hits[0][2][0]).strip()
        n1_grp = read_latex_group(raw_no_comments, n_end)
        if n1_grp:
            n1 = latex_to_plain_text(n1_grp[0]).strip()
            full_name = " ".join(x for x in (n0, n1) if x)
        else:
            full_name = n0
    if not full_name:
        for ln in header_lines:
            if (
                "@" not in ln
                and "|" not in ln
                and not _LINK_RE.search(ln)
                and not re.search(r"\d{4,}", ln)
                and 1 <= len(ln.split()) <= 5
                and ln.lower() not in ("resume", "curriculum vitae", "cv")
            ):
                full_name = ln
                break
    if not full_name and profile:
        full_name = (profile.full_name or "").strip()

    headline = ""
    location = ""
    addr_hits = _extract_macro_calls(raw_no_comments, "address", 1)
    if addr_hits:
        addr_txt = latex_to_plain_text(addr_hits[0][2][0]).strip()
        if addr_txt and "@" not in addr_txt and not _LINK_RE.search(addr_txt):
            location = addr_txt

    for ln in header_lines:
        if ln == full_name:
            continue
        is_contact_line = ("@" in ln) or ("|" in ln) or bool(_PHONE_RE.search(ln)) or bool(_LINK_RE.search(ln))
        if is_contact_line:
            segs = [s.strip() for s in re.split(r"\s*[|•]\s*", ln) if s.strip()]
            for seg in segs:
                if (
                    "@" in seg
                    or _LINK_RE.search(seg)
                    or _PHONE_RE.search(seg)
                    or re.search(r"\d{5,}", seg)
                    or seg.lower() in ("email", "phone", "mobile", "linkedin", "github", "gitlab", "portfolio", "website", "link")
                ):
                    continue
                if not location and 1 <= len(seg.split()) <= 6:
                    location = seg
        else:
            if not headline and _ROLE_HINT_RE.search(ln) and len(ln) <= 100:
                headline = ln
            elif not location and ("," in ln or re.search(r"\b(?:india|uae|usa|uk|remote|kochi|bengaluru|dubai|kerala)\b", ln, re.I)) and len(ln) <= 80:
                location = ln
            elif not headline and len(ln) <= 90 and not re.search(r"\d{4,}", ln):
                headline = ln

    if not headline and profile:
        headline = (profile.headline or "").strip()
    if not location and profile:
        location = (profile.location or "").strip()

    return {
        "full_name": full_name,
        "headline": headline,
        "email": email,
        "phone": phone,
        "location": location,
        "links": links,
    }


def parse_latex_to_draft(tex_source: str, profile: UserProfile | None = None) -> dict:
    """Reverse-engineer Overleaf LaTeX `.tex` source into a structured `ResumeDraft` with `template='latex'`."""
    raw = (tex_source or "").replace("\r\n", "\n")
    no_comments = strip_latex_comments(raw)
    m_doc = re.search(r"\\begin\{document\}(.*?)(?:\\end\{document\}|\Z)", no_comments, re.S)
    preamble = no_comments[:m_doc.start()] if m_doc else ""
    body = m_doc.group(1) if m_doc else no_comments

    macros: dict[str, tuple[int, str | None, str]] = {}
    if preamble:
        macros, _ = extract_latex_macros(preamble)
    body_macros, body = extract_latex_macros(body)
    macros.update(body_macros)

    if not m_doc:
        body = "\n".join(
            ln for ln in body.splitlines()
            if not re.match(
                r"^\s*\\(?:documentclass|usepackage|pagestyle|thispagestyle|setlength|addtolength|geometry|titleformat|titlespacing|hypersetup|setlist|definecolor|pdfgentounicode|hyphenpenalty|exhyphenpenalty|urlstyle|raggedbottom|raggedright|fancyhf|fancyfoot|fancyhead)\b",
                ln,
            )
        )

    protected = {
        k for k, expected in (("resumeSubheading", 4), ("resumeProjectHeading", 2), ("resumeItem", 1), ("resumeSubItem", 1))
        if k not in macros or macros[k][0] == expected
    }
    body = expand_latex_macros(body, macros, skip_names=protected)
    # Normalize Jake's list start/end macros if not defined in preamble
    body = re.sub(r"\\resumeSubHeadingListStart\b", r"\\begin{itemize}[leftmargin=0.15in, label={}]", body)
    body = re.sub(r"\\resumeSubHeadingListEnd\b", r"\\end{itemize}", body)
    body = re.sub(r"\\resumeItemListStart\b", r"\\begin{itemize}", body)
    body = re.sub(r"\\resumeItemListEnd\b", r"\\end{itemize}", body)

    sec_markers = _find_latex_sections(body)
    header_tex = body[: sec_markers[0][0]] if sec_markers else body
    raw_sections: dict[str, str] = {}
    for idx, (_, content_start, title) in enumerate(sec_markers):
        content_end = sec_markers[idx + 1][0] if idx + 1 < len(sec_markers) else len(body)
        chunk = re.sub(r"\\end\s*\{rSection\}\s*$", "", body[content_start:content_end].strip())
        canon = _match_section_heading(title) or title.lower().strip()
        if canon in raw_sections:
            raw_sections[canon] = raw_sections[canon] + "\n" + chunk
        else:
            raw_sections[canon] = chunk

    if not sec_markers:
        # Limit header scan to lines before first plain-text section heading
        plain_lines = latex_to_plain_text(body).splitlines()
        cut_idx = len(plain_lines)
        for idx_ln, ln in enumerate(plain_lines):
            if _match_section_heading(ln):
                cut_idx = idx_ln
                break
        header_info = _parse_latex_header("\n".join(plain_lines[:cut_idx]), no_comments, profile)
        # Merge hrefs/urls from top of body too
        for _, _, href_args in _extract_macro_calls(body, "href", 2):
            u = unescape_latex_url(href_args[0])
            if u.lower().startswith("mailto:") and not header_info["email"]:
                header_info["email"] = u[7:].strip()
        seen_top = {_canon_url_key(x) for x in header_info["links"]}
        for _, _, href_args in _extract_macro_calls(body[:600], "href", 2):
            _add_unique_link(header_info["links"], seen_top, href_args[0])
    else:
        header_info = _parse_latex_header(header_tex, no_comments, profile)

    plain_all = latex_to_plain_text(raw)
    base_profile = profile or UserProfile(
        user_id=0,
        full_name=header_info["full_name"],
        contact_email=header_info["email"],
        phone=header_info["phone"],
        location=header_info["location"],
    )
    temp_profile = UserProfile(
        user_id=getattr(base_profile, "user_id", 0),
        full_name=header_info["full_name"] or getattr(base_profile, "full_name", ""),
        headline=header_info["headline"] or getattr(base_profile, "headline", ""),
        contact_email=header_info["email"] or getattr(base_profile, "contact_email", ""),
        phone=header_info["phone"] or getattr(base_profile, "phone", ""),
        location=header_info["location"] or getattr(base_profile, "location", ""),
        links_json=json.dumps(header_info["links"]) if header_info["links"] else getattr(base_profile, "links_json", "[]"),
        github_user=getattr(base_profile, "github_user", ""),
        github_cache_json=getattr(base_profile, "github_cache_json", "{}"),
        custom_skills_json=getattr(base_profile, "custom_skills_json", "[]"),
        resume_skills_json=getattr(base_profile, "resume_skills_json", "[]"),
        resume_text=plain_all,
    )
    fallback_draft = parse_resume_to_draft(temp_profile)

    summary = ""
    if "summary" in raw_sections:
        sum_lines = [
            _BULLET_PREFIX_RE.sub("", ln).strip()
            for ln in latex_to_plain_text(raw_sections["summary"]).splitlines()
            if ln.strip()
        ]
        summary = " ".join(sum_lines).strip()
    if not summary and not sec_markers:
        summary = fallback_draft["summary"]

    skills_groups = fallback_draft["skills"] if not sec_markers else []
    if "skills" in raw_sections:
        parsed_skills: list[dict] = []
        loose_skills: list[str] = []
        sk_plain = latex_to_plain_text(raw_sections["skills"])
        for ln in [re.sub(r"^[•\-*]\s*", "", x).strip() for x in sk_plain.splitlines() if x.strip()]:
            if ":" in ln and len(ln.split(":", 1)[0].strip()) <= 45:
                cat, items_str = ln.split(":", 1)
                items = [i.strip() for i in re.split(r"[,|;]", items_str) if i.strip()]
                if items:
                    parsed_skills.append({"category": cat.strip()[:60], "items": items})
            elif parsed_skills:
                extra = [i.strip() for i in re.split(r"[,|;]", ln) if i.strip()]
                parsed_skills[-1]["items"].extend(extra)
            else:
                loose_skills.extend([i.strip() for i in re.split(r"[,|;]", ln) if i.strip()])
        if parsed_skills:
            skills_groups = parsed_skills
        elif loose_skills:
            skills_groups = [{"category": "Technical Skills", "items": list(dict.fromkeys(loose_skills))}]

    experience = fallback_draft["experience"] if not sec_markers else []
    if "experience" in raw_sections:
        exp_sec = raw_sections["experience"]
        sub_hits = _extract_macro_calls(exp_sec, "resumeSubheading", 4)
        parsed_exp: list[dict] = []
        if sub_hits:
            for idx, (_, hit_end, args) in enumerate(sub_hits):
                next_start = sub_hits[idx + 1][0] if idx + 1 < len(sub_hits) else len(exp_sec)
                a0, a1, a2, a3 = [latex_to_plain_text(x) for x in args]
                has_d1 = bool(re.search(r"\d{4}|present|current|ongoing", a1, re.I))
                has_d3 = bool(re.search(r"\d{4}|present|current|ongoing", a3, re.I))
                dates_raw, loc = (a1, a3) if (has_d1 or not has_d3) else (a3, a1)
                st, en = _split_latex_dates(dates_raw)
                if _COMPANY_HINT_RE.search(a0) and _ROLE_HINT_RE.search(a2) and not _ROLE_HINT_RE.search(a0):
                    role_val, comp_val = a2, a0
                else:
                    role_val, comp_val = a0, a2
                if not loc:
                    for sep in (" | ", " — ", " – "):
                        if sep in comp_val:
                            c_part, l_part = comp_val.split(sep, 1)
                            comp_val, loc = c_part.strip(), l_part.strip()
                            break
                parsed_exp.append({
                    "role": role_val,
                    "company": comp_val,
                    "location": loc,
                    "start": st,
                    "end": en,
                    "bullets": _extract_bullets_between(exp_sec[hit_end:next_start]),
                })
        else:
            rsub_pat = re.compile(r"\\begin\s*\{rSubsection\}")
            r_pos = 0
            r_hits: list[tuple[int, int, list[str]]] = []
            while True:
                rm = rsub_pat.search(exp_sec, r_pos)
                if not rm:
                    break
                r_args = read_latex_args(exp_sec, rm.end(), 4)
                end_m = re.search(r"\\end\s*\{rSubsection\}", exp_sec[rm.end():])
                if r_args and end_m:
                    r_hits.append((r_args[1], rm.end() + end_m.start(), r_args[0]))
                    r_pos = rm.end() + end_m.end()
                else:
                    r_pos = rm.end()
            if r_hits:
                for body_s, body_e, args in r_hits:
                    comp_val, dates_raw, role_val, loc = [latex_to_plain_text(x) for x in args]
                    st, en = _split_latex_dates(dates_raw)
                    parsed_exp.append({
                        "role": role_val,
                        "company": comp_val,
                        "location": loc,
                        "start": st,
                        "end": en,
                        "bullets": _extract_bullets_between(exp_sec[body_s:body_e]),
                    })
            else:
                cv_hits = _extract_macro_calls(exp_sec, "cventry", 6)
                if cv_hits:
                    for _, _, args in cv_hits:
                        dates_raw, role_val, comp_val, loc, gpa, desc = [latex_to_plain_text(x) for x in args]
                        st, en = _split_latex_dates(dates_raw)
                        b_list = [x.strip() for x in (gpa, desc) if x.strip()]
                        parsed_exp.append({
                            "role": role_val,
                            "company": comp_val,
                            "location": loc,
                            "start": st,
                            "end": en,
                            "bullets": b_list,
                        })
                else:
                    for hdr_tex, bullets in _extract_latex_entries_and_bullets(exp_sec):
                        info = _parse_latex_exp_header(hdr_tex)
                        if info["role"] or info["company"] or bullets:
                            parsed_exp.append({**info, "bullets": bullets})
        if parsed_exp:
            experience = parsed_exp

    projects = fallback_draft["projects"] if not sec_markers else []
    if "projects" in raw_sections:
        proj_sec = raw_sections["projects"]
        proj_hits = _extract_macro_calls(proj_sec, "resumeProjectHeading", 2)
        parsed_proj: list[dict] = []
        if proj_hits:
            for idx, (_, hit_end, args) in enumerate(proj_hits):
                next_start = proj_hits[idx + 1][0] if idx + 1 < len(proj_hits) else len(proj_sec)
                info = _parse_latex_proj_header(args[0] + " | " + args[1])
                parsed_proj.append({
                    "name": info["name"],
                    "tech": info["tech"],
                    "link": info["link"],
                    "bullets": _extract_bullets_between(proj_sec[hit_end:next_start]),
                })
        else:
            sub_proj_hits = _extract_macro_calls(proj_sec, "resumeSubheading", 4)
            if sub_proj_hits:
                for idx, (_, hit_end, args) in enumerate(sub_proj_hits):
                    next_start = sub_proj_hits[idx + 1][0] if idx + 1 < len(sub_proj_hits) else len(proj_sec)
                    hrefs = _extract_macro_calls(" ".join(args), "href", 2)
                    link = next((_normalize_link_url(h[2][0]) for h in hrefs if _normalize_link_url(h[2][0]).lower().startswith("http")), "")
                    parsed_proj.append({
                        "name": latex_to_plain_text(args[0]),
                        "tech": latex_to_plain_text(args[2]) or latex_to_plain_text(args[1]),
                        "link": link,
                        "bullets": _extract_bullets_between(proj_sec[hit_end:next_start]),
                    })
            else:
                for hdr_tex, bullets in _extract_latex_entries_and_bullets(proj_sec):
                    info = _parse_latex_proj_header(hdr_tex)
                    all_bullets = bullets or info.get("extra_bullets") or []
                    if info["name"] or all_bullets:
                        parsed_proj.append({
                            "name": info["name"],
                            "tech": info["tech"],
                            "link": info["link"],
                            "bullets": all_bullets,
                        })
        if parsed_proj:
            projects = parsed_proj

    if "leadership" in raw_sections:
        lead_sec = raw_sections["leadership"]
        lead_hits = _extract_macro_calls(lead_sec, "resumeSubheading", 4)
        if lead_hits:
            for idx, (_, hit_end, args) in enumerate(lead_hits):
                next_start = lead_hits[idx + 1][0] if idx + 1 < len(lead_hits) else len(lead_sec)
                a0, a1, a2, a3 = [latex_to_plain_text(x) for x in args]
                has_d1 = bool(re.search(r"\d{4}|present|current|ongoing|year", a1, re.I))
                has_d3 = bool(re.search(r"\d{4}|present|current|ongoing|year", a3, re.I))
                dates_raw, loc = (a1, a3) if (has_d1 or not has_d3) else (a3, a1)
                st, en = _split_latex_dates(dates_raw)
                experience.append({
                    "role": a0 or a2 or "Leadership Role",
                    "company": a2 if a0 else "College Leadership",
                    "location": loc,
                    "start": st,
                    "end": en,
                    "bullets": _extract_bullets_between(lead_sec[hit_end:next_start]),
                })
        else:
            for hdr_tex, bullets in _extract_latex_entries_and_bullets(lead_sec):
                info = _parse_latex_exp_header(hdr_tex)
                if info["role"] or info["company"] or bullets:
                    experience.append({
                        "role": info["role"] or info["company"] or "Leadership Role",
                        "company": info["company"] if info["role"] else "College Leadership",
                        "location": info["location"],
                        "start": info["start"],
                        "end": info["end"],
                        "bullets": bullets,
                    })

    education = fallback_draft["education"] if not sec_markers else []
    if "education" in raw_sections:
        edu_sec = raw_sections["education"]
        edu_hits = _extract_macro_calls(edu_sec, "resumeSubheading", 4)
        parsed_edu: list[dict] = []
        if edu_hits:
            for idx, (_, hit_end, args) in enumerate(edu_hits):
                next_start = edu_hits[idx + 1][0] if idx + 1 < len(edu_hits) else len(edu_sec)
                a0, a1, a2, a3 = [latex_to_plain_text(x) for x in args]
                dates = a1 if re.search(r"\d{4}", a1) else (a3 if re.search(r"\d{4}", a3) else a1)
                loc = a3 if dates == a1 else a1
                if _DEGREE_HINT_RE.search(a0) and not _DEGREE_HINT_RE.search(a2):
                    deg_raw, school = a0, a2
                else:
                    school, deg_raw = a0, a2
                details = ""
                m_det = re.search(r"\(([^)]*(?:cgpa|gpa|%|grade|honors)[^)]*)\)", deg_raw, re.I)
                if m_det:
                    details = m_det.group(1).strip()
                    deg_raw = deg_raw.replace(m_det.group(0), "").strip()
                edu_bullets = _extract_bullets_between(edu_sec[hit_end:next_start])
                if edu_bullets:
                    details = " • ".join([x for x in (details, *edu_bullets) if x])
                parsed_edu.append({
                    "degree": deg_raw,
                    "school": school,
                    "location": loc,
                    "dates": dates,
                    "details": details,
                })
        else:
            for hdr_tex, bullets in _extract_latex_entries_and_bullets(edu_sec):
                ed = _parse_latex_edu_entry(hdr_tex, bullets)
                if ed["degree"] or ed["school"]:
                    parsed_edu.append(ed)
        if parsed_edu:
            education = parsed_edu

    certifications = fallback_draft["certifications"] if not sec_markers else []
    if "certifications" in raw_sections:
        cert_sec = raw_sections["certifications"]
        cert_bullets = _extract_bullets_between(cert_sec)
        if not cert_bullets:
            cert_bullets = [
                _BULLET_PREFIX_RE.sub("", ln).strip()
                for ln in latex_to_plain_text(cert_sec).splitlines()
                if ln.strip()
            ]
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
                    parts = [p.strip() for p in re.split(r"\s*[|–—]\s*|\s+-\s+", cb) if p.strip()]
                    certifications.append({
                        "name": parts[0] if parts else cb,
                        "issuer": parts[1] if len(parts) > 1 else "",
                        "date": parts[2] if len(parts) > 2 else "",
                    })

    return normalize_draft({
        "template": "latex",
        "accent_color": fallback_draft.get("accent_color", DEFAULT_ACCENT),
        "personal": {
            "full_name": header_info["full_name"] or fallback_draft["personal"]["full_name"],
            "headline": header_info["headline"] or fallback_draft["personal"]["headline"],
            "email": header_info["email"] or fallback_draft["personal"]["email"],
            "phone": header_info["phone"] or fallback_draft["personal"]["phone"],
            "location": header_info["location"] or fallback_draft["personal"]["location"],
            "links": header_info["links"] or fallback_draft["personal"]["links"],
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


_GITHUB_USER_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?)(?:(/[^\s),?#]+))?(?=[?\s),#]|$)",
    re.I,
)
_GITHUB_RESERVED_SEGMENTS = {
    "topics", "explore", "orgs", "features", "about", "settings", "marketplace",
    "sponsors", "pulls", "issues", "notifications", "login", "signup", "join",
    "collections", "events", "trending", "apps", "search", "enterprise", "pricing",
}
_LOCATION_HINT_RE = re.compile(
    r"\b(?:remote|hybrid|india|usa|united states|u\.s\.|uk|united kingdom|canada|germany|"
    r"netherlands|france|spain|ireland|australia|singapore|uae|dubai|abu dhabi|japan|"
    r"new york|san francisco|seattle|austin|boston|chicago|los angeles|london|manchester|"
    r"toronto|vancouver|berlin|munich|amsterdam|sydney|melbourne|bengaluru|bangalore|"
    r"hyderabad|mumbai|pune|chennai|delhi|ncr|noida|gurgaon|gurugram|kolkata|kochi|trivandrum)\b",
    re.I,
)
_CITY_REGION_RE = re.compile(r"^[A-Za-z .'-]{2,32},\s*[A-Za-z .'-]{2,32}(?:\s+\d{4,6})?$")
_EXP_EXPLICIT_YEARS_RE = re.compile(
    r"\b(\d{1,2}(?:\.\d+)?)\+?\s*(?:years?|yrs?)\s+(?:of\s+)?(?:[\w/&+-]+\s+){0,3}experience\b",
    re.I,
)
_MONTH_MAP = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6,
    "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_YEAR_TOKEN_RE = re.compile(
    r"(?:(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s*[,.'-]?\s*)?"
    r"(19[89]\d|20[0-4]\d)\b",
    re.I,
)
_SECTION_BREAK_RE = re.compile(
    r"^(?:summary|profile|objective|about(?:\s+me)?|experience|work\s+experience|"
    r"professional\s+experience|employment|education|skills|technical\s+skills|"
    r"projects|certifications|achievements|publications|awards|languages)\s*:?$",
    re.I,
)
_SKILL_ROLE_SIGNALS: tuple[tuple[str, set[str], set[str]], ...] = (
    ("Full Stack Developer", {"react", "next.js", "vue", "angular"}, {"node.js", "django", "fastapi", "flask", "spring boot", "express", "postgresql", "mongodb"}),
    ("Python Developer", {"python"}, {"django", "fastapi", "flask", "sqlalchemy", "celery"}),
    ("Frontend Developer", {"react", "vue", "angular", "next.js", "typescript", "tailwind css"}, set()),
    ("Backend Engineer", {"node.js", "go", "golang", "java", "spring boot", "fastapi", "django", "c#", ".net", "rust"}, set()),
    ("Machine Learning Engineer", {"pytorch", "tensorflow", "scikit-learn", "langchain", "llm", "machine learning"}, set()),
    ("Data Analyst", {"sql", "pandas", "power bi", "tableau", "excel"}, set()),
    ("DevOps Engineer", {"docker", "kubernetes", "terraform", "aws", "gcp", "azure", "ci/cd"}, set()),
    ("Mobile Developer", {"flutter", "react native", "swift", "kotlin", "android", "ios"}, set()),
)
_SENIORITY_PREFIX_RE = re.compile(r"^(?:senior|sr\.?|lead|principal|staff|junior|jr\.?|associate)\s+", re.I)


def _extract_header_meta_from_plain(plain_text: str) -> dict:
    """Extract candidate personal metadata from the top header block of plain resume text."""
    lines = [ln.strip() for ln in (plain_text or "").splitlines() if ln.strip()]
    header_lines: list[str] = []
    for idx, ln in enumerate(lines[:18]):
        cleaned_hdr = ln.strip(" :-|_•")
        if idx >= 1 and _SECTION_BREAK_RE.fullmatch(cleaned_hdr):
            break
        header_lines.append(ln)

    header_blob = "\n".join(header_lines)
    top_blob = "\n".join(lines[:35])

    email = ""
    em = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", top_blob)
    if em:
        email = em.group(0).strip()

    phone = ""
    for ln in header_lines:
        clean_ln = _LINK_RE.sub(" ", ln)
        pm = _PHONE_RE.search(clean_ln)
        if pm:
            cand = pm.group(0).strip()
            if len(re.sub(r"\D", "", cand)) >= 7:
                phone = cand
                break

    links: list[str] = []
    seen_links: set[str] = set()
    for raw_url in _LINK_RE.findall(top_blob):
        _add_unique_link(links, seen_links, raw_url)

    full_name = ""
    for ln in header_lines[:6]:
        if (
            "@" not in ln
            and "|" not in ln
            and "•" not in ln
            and not _LINK_RE.search(ln)
            and not re.search(r"\d{4,}", ln)
            and 1 <= len(ln.split()) <= 5
            and ln.lower() not in ("resume", "curriculum vitae", "cv")
        ):
            full_name = ln
            break

    headline = ""
    location = ""
    for ln in header_lines:
        if ln == full_name:
            continue
        is_contact_line = ("@" in ln) or ("|" in ln) or ("•" in ln) or bool(_PHONE_RE.search(ln)) or bool(_LINK_RE.search(ln))
        if is_contact_line:
            segs = [s.strip() for s in re.split(r"\s*[|•]\s*", ln) if s.strip()]
            for seg in segs:
                if (
                    "@" in seg
                    or _LINK_RE.search(seg)
                    or _PHONE_RE.search(seg)
                    or re.search(r"\d{5,}", seg)
                    or seg.lower() in ("email", "phone", "mobile", "linkedin", "github", "gitlab", "portfolio", "website", "link")
                ):
                    continue
                if not headline and _ROLE_HINT_RE.search(seg) and len(seg) <= 90:
                    headline = seg
                    continue
                if not location and 1 <= len(seg.split()) <= 6 and not _ROLE_HINT_RE.search(seg):
                    if _CITY_REGION_RE.fullmatch(seg) or _LOCATION_HINT_RE.search(seg) or len(seg.split()) <= 3:
                        location = seg
        else:
            if not headline and _ROLE_HINT_RE.search(ln) and len(ln) <= 100:
                headline = ln
            elif not location and len(ln) <= 70 and not _ROLE_HINT_RE.search(ln) and (
                _CITY_REGION_RE.fullmatch(ln) or _LOCATION_HINT_RE.search(ln)
            ):
                location = ln

    return {
        "full_name": full_name,
        "headline": headline,
        "email": email,
        "phone": phone,
        "location": location,
        "links": links,
    }


def _extract_github_username_from_resume(links: list[str], plain_text: str) -> str:
    """Extract a clean GitHub username only from explicit GitHub profile/repo links in the resume."""
    profile_hits: list[str] = []
    repo_hits: list[str] = []
    scan_sources = list(links or []) + _LINK_RE.findall(plain_text or "")
    for item in scan_sources:
        m = _GITHUB_USER_URL_RE.search(item or "")
        if not m:
            continue
        user = m.group(1).strip()
        if user.lower() in _GITHUB_RESERVED_SEGMENTS:
            continue
        if m.group(2):
            repo_hits.append(user)
        else:
            profile_hits.append(user)

    if profile_hits:
        return profile_hits[0]
    unique_repo_owners = list(dict.fromkeys(repo_hits))
    if len(unique_repo_owners) == 1:
        return unique_repo_owners[0]
    m_lbl = re.search(r"\bgithub\s*(?:username|handle|:)\s*@?([A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?)\b", plain_text or "", re.I)
    if m_lbl and m_lbl.group(1).lower() not in _GITHUB_RESERVED_SEGMENTS:
        return m_lbl.group(1)
    return ""


def _parse_month_year_token(text: str, is_end: bool = False) -> int | None:
    """Convert a date string into total months since year 0 for duration estimation."""
    from datetime import datetime

    raw = (text or "").strip().lower()
    if not raw:
        return None
    if is_end and any(k in raw for k in ("present", "current", "now", "till", "ongoing", "today")):
        now = datetime.utcnow()
        return now.year * 12 + now.month
    matches = list(_YEAR_TOKEN_RE.finditer(raw))
    if not matches:
        return None
    m = matches[-1] if is_end else matches[0]
    mon_tok = (m.group(1) or "").lower()
    yr = int(m.group(2))
    mon = _MONTH_MAP.get(mon_tok, 6 if is_end else 1)
    return yr * 12 + mon


def _estimate_experience_years(draft: dict, plain_text: str) -> str:
    """Estimate total professional experience in years as a clean numeric string."""
    explicit_vals = [float(m.group(1)) for m in _EXP_EXPLICIT_YEARS_RE.finditer(plain_text or "")]
    best_explicit = max(explicit_vals) if explicit_vals else 0.0

    intervals: list[tuple[int, int]] = []
    for exp in draft.get("experience") or []:
        s_m = _parse_month_year_token(exp.get("start", ""), is_end=False)
        e_m = _parse_month_year_token(exp.get("end", ""), is_end=True)
        if s_m and e_m and e_m >= s_m:
            intervals.append((s_m, max(s_m + 1, e_m)))

    total_months = 0
    if intervals:
        intervals.sort()
        cur_s, cur_e = intervals[0]
        for s_m, e_m in intervals[1:]:
            if s_m <= cur_e:
                cur_e = max(cur_e, e_m)
            else:
                total_months += (cur_e - cur_s)
                cur_s, cur_e = s_m, e_m
        total_months += (cur_e - cur_s)

    computed_years = total_months / 12.0 if total_months else 0.0
    best = max(best_explicit, computed_years)
    if best >= 0.75:
        return str(max(1, int(round(best))))
    if intervals or re.search(r"\b(?:intern|internship|trainee|fresher|entry[- ]level|graduate)\b", plain_text or "", re.I):
        return "0"
    return ""


def _infer_suggested_titles(headline: str, draft: dict, skills: list[str]) -> list[str]:
    """Infer up to 5 clean target job role titles from headline, experience history, and skills."""
    out: list[str] = []
    seen: set[str] = set()

    def _add(cand: str) -> None:
        clean = re.sub(r"\s*\([^)]*\)\s*", " ", cand or "").strip(" |-/•·,")
        clean = re.sub(r"\s+", " ", clean)
        if not clean or len(clean) < 3 or len(clean) > 48:
            return
        if not _ROLE_HINT_RE.search(clean):
            return
        key = clean.lower()
        if key not in seen:
            seen.add(key)
            out.append(clean)

    if headline:
        for seg in re.split(r"\s*[|/•·—]\s*", headline):
            _add(seg)
            base = _SENIORITY_PREFIX_RE.sub("", seg).strip()
            if base and base.lower() != seg.strip().lower():
                _add(base)

    for exp in (draft.get("experience") or [])[:3]:
        role = (exp.get("role") or "").strip()
        if role:
            _add(role)
            base = _SENIORITY_PREFIX_RE.sub("", role).strip()
            if base and base.lower() != role.lower():
                _add(base)

    if len(out) < 3 and skills:
        skill_set = {s.strip().lower() for s in skills if s.strip()}
        for title, primary, secondary in _SKILL_ROLE_SIGNALS:
            has_primary = bool(skill_set & primary)
            has_secondary = True if not secondary else bool(skill_set & secondary)
            if has_primary and has_secondary:
                _add(title)
            if len(out) >= 5:
                break

    return out[:5]


def extract_profile_fields_from_resume(
    profile: UserProfile | None,
    raw_bytes: bytes,
    filename: str,
    resume_text: str,
) -> dict:
    """Parse an uploaded resume and extract clean personal fields, skills, experience, and target roles."""
    from backend.services.matcher import find_skills

    is_tex = (filename or "").lower().endswith(".tex")
    raw_source = raw_bytes.decode("utf-8", errors="replace") if (is_tex and raw_bytes) else (resume_text or "")
    plain_text = latex_to_plain_text(raw_source) if is_tex else (resume_text or "")

    header_cand = _extract_header_meta_from_plain(plain_text)
    temp_profile = UserProfile(
        user_id=getattr(profile, "user_id", 0) or 0,
        full_name=header_cand["full_name"] or (getattr(profile, "full_name", "") or ""),
        headline=header_cand["headline"] or (getattr(profile, "headline", "") or ""),
        contact_email=header_cand["email"] or (getattr(profile, "contact_email", "") or ""),
        phone=header_cand["phone"] or (getattr(profile, "phone", "") or ""),
        location=header_cand["location"] or (getattr(profile, "location", "") or ""),
        links_json=json.dumps(header_cand["links"]) if header_cand["links"] else (getattr(profile, "links_json", "[]") or "[]"),
        github_user=getattr(profile, "github_user", "") or "",
        github_cache_json=getattr(profile, "github_cache_json", "{}") or "{}",
        custom_skills_json=getattr(profile, "custom_skills_json", "[]") or "[]",
        resume_skills_json=getattr(profile, "resume_skills_json", "[]") or "[]",
        resume_filename=filename or (getattr(profile, "resume_filename", "") or ""),
        resume_text=raw_source if is_tex else plain_text,
    )

    draft = parse_latex_to_draft(raw_source, temp_profile) if is_tex else parse_resume_to_draft(temp_profile)
    personal = draft.get("personal") or {}

    full_name = (personal.get("full_name") or header_cand["full_name"] or "").strip()
    contact_email = (personal.get("email") or header_cand["email"] or "").strip()
    phone = (personal.get("phone") or header_cand["phone"] or "").strip()
    location = (personal.get("location") or header_cand["location"] or "").strip()
    headline = (personal.get("headline") or header_cand["headline"] or "").strip()
    if not headline:
        for exp in draft.get("experience") or []:
            role = (exp.get("role") or "").strip()
            if role:
                headline = role
                break

    merged_links: list[str] = []
    seen_links: set[str] = set()
    for link in (personal.get("links") or []) + header_cand["links"]:
        _add_unique_link(merged_links, seen_links, link)

    github_user = _extract_github_username_from_resume(merged_links, plain_text)
    skills = list(dict.fromkeys(find_skills(plain_text)))
    if not skills:
        for grp in draft.get("skills") or []:
            for item in grp.get("items") or []:
                if item and item not in skills:
                    skills.append(item)

    experience_years = _estimate_experience_years(draft, plain_text)
    suggested_titles = _infer_suggested_titles(headline, draft, skills)
    suggested_locations = [location] if location else []
    summary = (draft.get("summary") or "").strip()

    return {
        "full_name": full_name,
        "headline": headline,
        "contact_email": contact_email,
        "phone": phone,
        "location": location,
        "github_user": github_user,
        "links": merged_links,
        "summary": summary,
        "skills": skills,
        "experience_years": experience_years,
        "suggested_titles": suggested_titles,
        "suggested_locations": suggested_locations,
        "draft": draft,
    }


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


def _wrap_spans(
    spans: list[tuple[str, str, tuple[float, float, float]]],
    max_width: float,
    font_size: float,
) -> list[list[tuple[str, str, tuple[float, float, float]]]]:
    tokens: list[tuple[str, str, tuple[float, float, float]]] = []
    for text, font, rgb in spans:
        if not text:
            continue
        for part in re.findall(r"\S+|\s+", text):
            tokens.append((part, font, rgb))
    if not tokens:
        return []

    lines: list[list[tuple[str, str, tuple[float, float, float]]]] = []
    cur: list[tuple[str, str, tuple[float, float, float]]] = []
    cur_w = 0.0

    def push_seg(
        line: list[tuple[str, str, tuple[float, float, float]]],
        seg_txt: str,
        seg_font: str,
        seg_rgb: tuple[float, float, float],
    ):
        if line and line[-1][1] == seg_font and line[-1][2] == seg_rgb:
            prev_txt, _, _ = line[-1]
            line[-1] = (prev_txt + seg_txt, seg_font, seg_rgb)
        else:
            line.append((seg_txt, seg_font, seg_rgb))

    for tok, font, rgb in tokens:
        if tok.isspace():
            if not cur:
                continue
            sp_w = _measure_text(" ", font_size, bold=(font == "F2"))
            if cur_w + sp_w <= max_width:
                push_seg(cur, " ", font, rgb)
                cur_w += sp_w
            continue

        tw = _measure_text(tok, font_size, bold=(font == "F2"))
        if cur and cur_w + tw > max_width:
            if cur[-1][0].endswith(" "):
                trimmed = cur[-1][0].rstrip(" ")
                if trimmed:
                    cur[-1] = (trimmed, cur[-1][1], cur[-1][2])
                else:
                    cur.pop()
            if cur:
                lines.append(cur)
            cur = [(tok, font, rgb)]
            cur_w = tw
        else:
            push_seg(cur, tok, font, rgb)
            cur_w += tw

    if cur:
        if cur[-1][0].endswith(" "):
            trimmed = cur[-1][0].rstrip(" ")
            if trimmed:
                cur[-1] = (trimmed, cur[-1][1], cur[-1][2])
            else:
                cur.pop()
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

    def draw_rich_spans(
        self,
        spans: list[tuple[str, str, tuple[float, float, float]]],
        x: float | None = None,
        max_w: float | None = None,
        size: float = 9.7,
        leading: float = 13.4,
    ):
        x0 = self.margin_x if x is None else x
        mw = self.content_w if max_w is None else max_w
        for segs in _wrap_spans(spans, mw, size):
            self.ensure_space(leading)
            self.y -= leading * 0.78
            dx = x0
            for seg_txt, seg_font, seg_rgb in segs:
                self.draw_text(seg_txt, dx, self.y, size=size, font=seg_font, rgb=seg_rgb)
                dx += _measure_text(seg_txt, size, bold=(seg_font == "F2"))
            self.y -= leading * 0.22

    def draw_left_right_spans(
        self,
        left_spans: list[tuple[str, str, tuple[float, float, float]]],
        right: str = "",
        size: float = 10.2,
        leading: float = 14.0,
        right_font: str = "F3",
        right_rgb: tuple[float, float, float] = (0.35, 0.4, 0.48),
    ):
        right_w = _measure_text(right, size - 0.5, bold=(right_font == "F2")) + (14.0 if right else 0.0)
        left_lines = _wrap_spans(left_spans, max(120.0, self.content_w - right_w), size)
        if not left_lines and right:
            left_lines = [[]]
        for idx, segs in enumerate(left_lines):
            self.ensure_space(leading)
            self.y -= leading * 0.78
            dx = self.margin_x
            for seg_txt, seg_font, seg_rgb in segs:
                self.draw_text(seg_txt, dx, self.y, size=size, font=seg_font, rgb=seg_rgb)
                dx += _measure_text(seg_txt, size, bold=(seg_font == "F2"))
            if idx == 0 and right:
                rw = _measure_text(right, size - 0.5, bold=(right_font == "F2"))
                rx = max(self.margin_x + 120.0, self.PAGE_W - self.margin_x - rw)
                self.draw_text(right, rx, self.y, size=size - 0.5, font=right_font, rgb=right_rgb)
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
        spans = [(left, left_font, left_rgb)] if left else []
        self.draw_left_right_spans(
            spans,
            right=right,
            size=size,
            leading=leading,
            right_font=right_font,
            right_rgb=right_rgb,
        )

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


def _render_pdf_with_pages(draft: dict, tight: bool = False) -> tuple[bytes, int]:
    """Render a single-column ATS-friendly PDF returning `(pdf_bytes, page_count)`."""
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
    compact = tight or (is_latex and (total_bullets + len(d["skills"]) >= 8))
    margin_x = (28.0 if is_latex else 34.0) if tight else (34.0 if is_latex else 44.0)
    margin_y = (22.0 if is_latex else 28.0) if tight else (32.0 if is_latex else 40.0)
    pdf = _SimplePdfBuilder(
        serif=(tpl in ("classic", "latex")),
        margin_x=margin_x,
        margin_y=margin_y,
    )
    p = d["personal"]
    center_hdr = tpl in ("classic", "latex")

    if p["full_name"]:
        pdf.draw_wrapped(
            p["full_name"],
            size=16.5 if tight else (17.5 if is_latex else (20.0 if tpl != "minimal" else 18.0)),
            leading=18.5 if tight else (20.0 if is_latex else 24.0),
            font="F2",
            bold=True,
            rgb=accent if tpl == "modern" else dark,
            center=center_hdr,
        )
    if p["headline"]:
        pdf.draw_wrapped(
            p["headline"],
            size=9.2 if tight else (9.8 if is_latex else 10.8),
            leading=11.5 if tight else (12.6 if is_latex else 14.5),
            font="F3" if tpl in ("classic", "latex") else "F2",
            bold=(tpl not in ("classic", "latex")),
            rgb=muted,
            center=center_hdr,
        )
    contact_bits = [x for x in (p["email"], p["phone"], p["location"]) if x] + p["links"]
    if contact_bits:
        pdf.draw_wrapped(
            "  |  ".join(contact_bits),
            size=8.2 if tight else (8.6 if is_latex else 8.9),
            leading=10.5 if tight else (11.4 if is_latex else 12.6),
            font="F1",
            rgb=muted,
            center=center_hdr,
        )
    pdf.space(1.8 if tight else (2.5 if is_latex else 4.0))
    pdf.draw_line(
        pdf.margin_x,
        pdf.y,
        pdf.PAGE_W - pdf.margin_x,
        pdf.y,
        width=0.6 if is_latex else (1.1 if tpl == "modern" else 0.7),
        rgb=rule_rgb,
    )
    pdf.space(2.5 if tight else (4.0 if is_latex else 6.0))

    body_sz = (8.4 if is_latex else 8.8) if tight else (9.0 if compact else (9.3 if is_latex else 9.5))
    body_lead = (10.4 if is_latex else 11.4) if tight else (11.7 if compact else (12.4 if is_latex else 13.1))

    def section_heading(title: str):
        pdf.ensure_space(22.0 if tight else (28.0 if is_latex else 36.0))
        pdf.space(1.8 if tight else (3.0 if is_latex else 5.0))
        label = title.upper()
        pdf.draw_wrapped(
            label,
            size=9.3 if tight else (9.8 if is_latex else (10.2 if tpl != "minimal" else 9.6)),
            leading=11.2 if tight else (12.0 if is_latex else 13.5),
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
            pdf.space(1.6 if tight else (2.2 if is_latex else 3.5))
        else:
            pdf.space(1.5 if tight else 2.0)

    if d["summary"]:
        section_heading("Summary")
        pdf.draw_wrapped(d["summary"], size=body_sz, leading=body_lead + 0.2, rgb=dark)

    skill_groups = [g for g in d["skills"] if g.get("items")]
    if skill_groups:
        section_heading("Technical Skills")
        for g in skill_groups:
            pdf.draw_rich_spans(
                [(f"{g['category']}: ", "F2", dark), (", ".join(g["items"]), "F1", dark)],
                size=body_sz,
                leading=body_lead,
            )

    exp_blocks = [e for e in d["experience"] if e["role"] or e["company"] or e["bullets"]]
    if exp_blocks:
        section_heading("Experience")
        for idx, e in enumerate(exp_blocks):
            if idx > 0:
                pdf.space(1.5 if tight else (2.5 if is_latex else 4.0))
            dates = " - ".join([x for x in (e["start"], e["end"]) if x])
            if is_latex:
                primary = e["role"] or e["company"]
                if primary or dates:
                    pdf.draw_left_right(
                        primary,
                        dates,
                        size=9.1 if tight else 9.6,
                        leading=11.0 if tight else 12.2,
                        left_font="F2",
                        right_font="F1",
                        left_rgb=dark,
                        right_rgb=dark,
                    )
                sub_company = e["company"] if (e["role"] and e["company"]) else ""
                if sub_company or e["location"]:
                    pdf.draw_left_right(
                        sub_company,
                        e["location"],
                        size=body_sz,
                        leading=body_lead - 0.5,
                        left_font="F3",
                        right_font="F3",
                        left_rgb=muted,
                        right_rgb=muted,
                    )
            else:
                left = " - ".join([x for x in (e["role"], e["company"]) if x])
                right = " | ".join([x for x in (e["location"], dates) if x])
                if left or right:
                    pdf.draw_left_right(
                        left,
                        right,
                        size=9.1 if tight else 10.2,
                        leading=11.4 if tight else 14.0,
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
                pdf.space(1.5 if tight else (2.5 if is_latex else 4.0))
            proj_spans: list[tuple[str, str, tuple[float, float, float]]] = [(pr["name"], "F2", dark)]
            if pr["tech"]:
                proj_spans.extend([(" | ", "F1", muted), (pr["tech"], "F3", muted)])
            pdf.draw_left_right_spans(
                proj_spans,
                right=pr["link"],
                size=9.0 if tight else (9.5 if is_latex else 10.0),
                leading=11.1 if tight else (12.3 if is_latex else 13.8),
                right_font="F3",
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
                pdf.space(1.4 if tight else (2.0 if is_latex else 3.0))
            if is_latex:
                primary = ed["school"] or ed["degree"]
                if primary or ed["location"]:
                    pdf.draw_left_right(
                        primary,
                        ed["location"],
                        size=8.9 if tight else 9.4,
                        leading=10.8 if tight else 12.0,
                        left_font="F2",
                        right_font="F1",
                        left_rgb=dark,
                        right_rgb=dark,
                    )
                sub_deg = ed["degree"] if (ed["school"] and ed["degree"]) else ""
                if sub_deg or ed["dates"]:
                    pdf.draw_left_right(
                        sub_deg,
                        ed["dates"],
                        size=body_sz,
                        leading=body_lead - 0.5,
                        left_font="F3",
                        right_font="F3",
                        left_rgb=muted,
                        right_rgb=muted,
                    )
            else:
                left = " - ".join([x for x in (ed["degree"], ed["school"]) if x])
                right = " | ".join([x for x in (ed["location"], ed["dates"]) if x])
                pdf.draw_left_right(
                    left,
                    right,
                    size=8.9 if tight else 9.9,
                    leading=11.2 if tight else 13.6,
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

    return pdf.build_bytes(), len(pdf.pages)


def draft_to_pdf_bytes(draft: dict) -> bytes:
    """Render a crisp, single-column ATS-friendly PDF (including dense 1-page Overleaf LaTeX style)."""
    d = normalize_draft(draft)
    pdf_bytes, pages = _render_pdf_with_pages(d, tight=False)
    if pages > 1 and d.get("template") == "latex":
        tight_bytes, _ = _render_pdf_with_pages(d, tight=True)
        return tight_bytes
    return pdf_bytes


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


def _call_ai_json(
    profile: UserProfile | None,
    secrets_dict: dict | None,
    prompt: str,
    max_tokens: int = 1200,
    temperature: float = 0.35,
) -> tuple[dict | None, str]:
    """Call Gemini or Claude (respecting user provider preference) and parse strict JSON."""
    secs = secrets_dict or {}
    gemini_key = secs.get("gemini_api_key", "")
    claude_key = secs.get("anthropic_api_key", "")
    if not (gemini_key or claude_key):
        return None, ""

    provider = (getattr(profile, "ai_provider", "auto") or "auto").lower()
    if gemini_key and provider in ("auto", "gemini"):
        model = getattr(profile, "gemini_model", "") or "gemini-flash-lite-latest"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(gemini_key)}"
        body = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": max_tokens, "temperature": temperature},
        }).encode("utf-8")
        try:
            req = urllib.request.Request(url, data=body, method="POST", headers={"content-type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                raw_txt = json.loads(r.read().decode("utf-8"))["candidates"][0]["content"]["parts"][0]["text"].strip()
                m = re.search(r"\{.*\}", raw_txt, re.S)
                return json.loads(m.group(0) if m else raw_txt), "gemini"
        except Exception:
            pass

    if claude_key and provider in ("auto", "claude"):
        body = json.dumps({
            "model": getattr(profile, "claude_model", "") or "claude-sonnet-5-5",
            "max_tokens": max_tokens,
            "temperature": temperature,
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
                    return json.loads(m.group(0)), "claude"
        except Exception:
            pass

    return None, ""


def ai_generate_single_github_project(
    profile: UserProfile | None,
    secrets_dict: dict | None,
    project_in: dict,
) -> dict:
    """Generate a resume-ready Project Name, Tech Stack, and 2 ATS bullets for one GitHub repo using AI (with README fallback)."""
    raw_name = _clean_str(project_in.get("repo_name") or project_in.get("name"), 140)
    display_name = _clean_str(project_in.get("name"), 160) or _format_repo_title(raw_name) or "GitHub Project"
    link = _clean_str(project_in.get("link") or project_in.get("url"), 300)
    tech = _clean_str(project_in.get("tech"), 220)
    concept = _clean_str(project_in.get("concept") or project_in.get("description"), 220)
    excerpt = _clean_str(project_in.get("readme_excerpt"), 1800)
    langs = ", ".join(str(x) for x in (project_in.get("languages") or []) if x)
    skills = ", ".join(str(x) for x in (project_in.get("skills") or []) if x)

    base_bullets: list[str] = []
    for b in (project_in.get("bullets") or []):
        cb = _BULLET_PREFIX_RE.sub("", _clean_str(b, 320))
        if cb:
            if not cb.endswith((".", "!", "?")):
                cb += "."
            base_bullets.append(cb)
        if len(base_bullets) >= 2:
            break
    if not base_bullets and concept:
        c_line = concept[0].upper() + concept[1:] if len(concept) > 1 else concept.upper()
        if not c_line.endswith((".", "!", "?")):
            c_line += "."
        base_bullets.append(c_line)
    if not base_bullets and (tech or langs):
        base_bullets.append(f"Built {display_name} utilizing {tech or langs}.")

    secs = secrets_dict or {}
    if not (secs.get("gemini_api_key") or secs.get("anthropic_api_key")):
        fallback_name = f"{display_name} — {concept[:55].rstrip(' .,:;')}" if concept and len(concept) <= 65 and concept.lower() not in display_name.lower() else display_name
        return {
            "name": fallback_name[:160],
            "tech": tech or langs or skills,
            "link": link,
            "bullets": base_bullets[:2],
            "engine": "readme_summary",
        }

    repo_payload = {
        "repo_slug": raw_name,
        "display_name": display_name,
        "url": link,
        "detected_tech": tech,
        "languages": langs,
        "skills": skills,
        "concept_or_description": concept,
        "readme_excerpt": excerpt,
        "existing_summary": base_bullets,
    }
    prompt = (
        "You are an expert software engineering resume writer.\n"
        "Given the GitHub repository metadata and README excerpt below, write a crisp, ATS-ready resume project entry:\n"
        "- name: clean, impressive project title based on the repo (e.g. 'Sign Sync — AI Sign Language Translator', max 75 chars; keep repo name recognizable).\n"
        "- tech: comma-separated list of the real technologies/frameworks/languages used (max 6 items).\n"
        "- bullets: array of 2 strong ATS-ready resume bullet points starting with past-tense action verbs "
        "(e.g. Architected, Engineered, Built, Developed, Automated, Integrated), explaining what the project does and its technical architecture.\n"
        "STRICT RULES: Ground every claim strictly in the repo metadata and README excerpt. Never invent metrics or fake technologies.\n"
        "Return STRICT JSON ONLY: {\"name\": str, \"tech\": str, \"bullets\": [str, str]}.\n\n"
        f"REPO DATA:\n{json.dumps(repo_payload)[:4000]}"
    )
    ai_out, used_engine = _call_ai_json(profile, secs, prompt, max_tokens=700, temperature=0.25)
    if not isinstance(ai_out, dict):
        return {
            "name": display_name,
            "tech": tech or langs or skills,
            "link": link,
            "bullets": base_bullets[:2],
            "engine": "readme_summary",
        }

    out_name = _clean_str(ai_out.get("name"), 160) or display_name
    raw_tech = ai_out.get("tech")
    if isinstance(raw_tech, list):
        out_tech = ", ".join(_clean_str(t, 40) for t in raw_tech if _clean_str(t, 40))[:220]
    else:
        out_tech = _clean_str(raw_tech, 220) or tech
    out_bullets: list[str] = []
    for raw_b in (ai_out.get("bullets") or [])[:2]:
        b = _BULLET_PREFIX_RE.sub("", _clean_str(raw_b, 320))
        if b:
            b = b[0].upper() + b[1:] if len(b) > 1 else b.upper()
            if not b.endswith((".", "!", "?")):
                b += "."
            out_bullets.append(b)
    if not out_bullets:
        out_bullets = base_bullets[:2]

    return {
        "name": out_name,
        "tech": out_tech,
        "link": link,
        "bullets": out_bullets,
        "engine": used_engine or "readme_summary",
    }


def ai_polish_github_project_summaries(
    profile: UserProfile | None,
    secrets_dict: dict | None,
    projects: list[dict],
) -> tuple[list[dict], str]:
    """Optional AI refinement of GitHub README summaries into 1-line concept + 1-2 crisp resume bullets."""
    if not projects:
        return [], "readme_summary"
    secs = secrets_dict or {}
    if not (secs.get("gemini_api_key") or secs.get("anthropic_api_key")):
        return projects, "readme_summary"

    compact_in = [
        {
            "index": idx,
            "name": p.get("name", ""),
            "tech": p.get("tech", ""),
            "concept": p.get("concept", ""),
            "readme_excerpt": (p.get("readme_excerpt") or "")[:450],
            "bullets": (p.get("bullets") or [])[:2],
        }
        for idx, p in enumerate(projects[:15])
    ]
    prompt = (
        "You are a technical resume writer summarizing GitHub repositories for a candidate.\n"
        "For each repository in the input JSON, write:\n"
        "- concept: crisp 1-sentence core idea of the project (max 14 words)\n"
        "- summary_lines: 1 or 2 concise ATS-ready resume bullet lines describing what was built and how it works, "
        "starting with strong past-tense action verbs (e.g. Built, Engineered, Developed, Automated).\n"
        "RULES: Ground every fact strictly in name, tech, concept, readme_excerpt, or bullets. Never invent metrics, users, or claims.\n"
        "Return STRICT JSON: {\"projects\": [{\"index\": int, \"concept\": str, \"summary_lines\": [str, ...]}]}.\n\n"
        f"REPOSITORIES:\n{json.dumps(compact_in)[:6000]}"
    )
    ai_out, used_engine = _call_ai_json(profile, secs, prompt, max_tokens=1400, temperature=0.25)
    if not isinstance(ai_out, dict):
        return projects, "readme_summary"

    updated = [dict(p) for p in projects]
    for item in (ai_out.get("projects") or []):
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get("index", -1))
        except Exception:
            continue
        if not (0 <= idx < len(updated)):
            continue
        concept = _clean_str(item.get("concept"), 180)
        lines = [_clean_str(ln, 220) for ln in (item.get("summary_lines") or []) if _clean_str(ln, 220)][:2]
        if concept:
            updated[idx]["concept"] = concept
        if lines:
            clean_lines = []
            for ln in lines:
                ln = ln[0].upper() + ln[1:] if len(ln) > 1 else ln.upper()
                if not ln.endswith((".", "!", "?")):
                    ln += "."
                clean_lines.append(ln)
            updated[idx]["bullets"] = clean_lines
    return updated, (used_engine or "readme_summary")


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

    secs = secrets_dict or {}
    if not (secs.get("gemini_api_key") or secs.get("anthropic_api_key")):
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

    ai_out, used_engine = _call_ai_json(profile, secs, prompt, max_tokens=1200, temperature=0.35)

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


def _count_jd_hits(text: str, jd_kw_low: set[str]) -> int:
    low = (text or "").lower()
    if not low or not jd_kw_low:
        return 0
    return sum(
        1 for kw in jd_kw_low
        if kw and re.search(r"(?<![\w+#.])" + re.escape(kw) + r"(?![\w+#])", low)
    )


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

    # 2. Sort projects and experience bullets so highest JD keyword overlap leads
    if len(d["projects"]) > 1 and jd_kw_low:
        orig_first = d["projects"][0].get("name", "")
        scored_projects = []
        for idx, pr in enumerate(d["projects"]):
            blob = f"{pr.get('name', '')} {pr.get('tech', '')} {' '.join(pr.get('bullets') or [])}"
            scored_projects.append((-_count_jd_hits(blob, jd_kw_low), idx, pr))
        scored_projects.sort(key=lambda x: (x[0], x[1]))
        if scored_projects[0][0] < 0:
            d["projects"] = [x[2] for x in scored_projects]
            new_first = d["projects"][0].get("name", "")
            if new_first and new_first != orig_first:
                changes.append(f"featured '{new_first}' first")

    if jd_kw_low:
        reordered_exp = False
        for exp in d["experience"]:
            bullets = list(exp.get("bullets") or [])
            if len(bullets) < 2:
                continue
            scored_bullets = [(-_count_jd_hits(b, jd_kw_low), idx, b) for idx, b in enumerate(bullets)]
            scored_bullets.sort(key=lambda x: (x[0], x[1]))
            if scored_bullets[0][0] < 0:
                sorted_b = [x[2] for x in scored_bullets]
                if sorted_b != bullets:
                    exp["bullets"] = sorted_b
                    reordered_exp = True
        if reordered_exp:
            changes.append("experience bullets prioritized")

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
    pdf_bytes, pages = _render_pdf_with_pages(tailored_draft, tight=False)
    compacted = False
    if pages > 1:
        tight_bytes, tight_pages = _render_pdf_with_pages(tailored_draft, tight=True)
        if tight_pages == 1:
            pdf_bytes = tight_bytes
            compacted = True
        else:
            fitted = json.loads(json.dumps(tailored_draft))
            while tight_pages > 1 and len(fitted.get("projects") or []) > 2:
                fitted["projects"].pop()
                tight_bytes, tight_pages = _render_pdf_with_pages(fitted, tight=True)
            while tight_pages > 1 and len(fitted.get("certifications") or []) > 2:
                fitted["certifications"].pop()
                tight_bytes, tight_pages = _render_pdf_with_pages(fitted, tight=True)
            if tight_pages < pages:
                tailored_draft = fitted
                pdf_bytes = tight_bytes
                compacted = True
    if compacted:
        changes.append("1-page compact fit")
        label_target = company or re.sub(r"\s*[\[(].*?[\])]\s*$", "", job_title or "").strip()[:54]
        note = f"Tailored Resume PDF ({label_target}): {'; '.join(changes[:3])}"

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


_SCHOOL_MARK_EDU_RE = re.compile(
    r"\b(?:class\s*x+|10th|12th|sslc|hsc|plus\s*two|higher\s*secondary|secondary\s+school|high\s+school|matriculation)\b",
    re.I,
)
_COLLEGE_DEGREE_RE = re.compile(
    r"\b(?:b\.?\s*tech|b\.?\s*e\.?|b\.?\s*sc|bachelor|bca|mca|m\.?\s*tech|m\.?\s*sc|master|mba|ph\.?d|diploma)\b",
    re.I,
)
_GERUND_TO_VERB = {
    "building": "Built", "developing": "Developed", "designing": "Designed",
    "implementing": "Implemented", "integrating": "Integrated", "optimizing": "Optimized",
    "automating": "Automated", "creating": "Created", "engineering": "Engineered",
    "managing": "Managed", "leading": "Led", "testing": "Tested",
    "deploying": "Deployed", "maintaining": "Maintained", "configuring": "Configured",
    "streamlining": "Streamlined", "migrating": "Migrated", "refactoring": "Refactored",
    "scaling": "Scaled", "monitoring": "Monitored", "reducing": "Reduced",
    "delivering": "Delivered", "supporting": "Supported", "enhancing": "Enhanced",
}
_WORD_NUM_MAP = {
    "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
    "seven": "7", "eight": "8", "nine": "9", "ten": "10", "twelve": "12",
}
_WORD_NUM_RE = re.compile(
    r"\b(" + "|".join(_WORD_NUM_MAP.keys()) + r")\s+(clients?|modules?|projects?|users?|apis?|endpoints?|teams?|services?|dashboards?|schools?|colleges?|integrations?|features?|models?|stages?|stores?|companies)\b",
    re.I,
)
_METRIC_DETECT_RE = re.compile(
    r"(?:\b\d+(?:\.\d+)?%|\$\s?\d+[\d,.kKmMbB]*|₹\s?\d+[\d,.kKlLcC]*|\b\d+(?:\+|x)\b|\b\d{2,}\s*(?:ms|sec|min|hr|hrs|users|clients|requests|repos|students|modules|projects|schools|colleges|integrations|orders|customers)\b)",
    re.I,
)


def _fix_remove_school_marks(d: dict, changes: list[str]) -> None:
    edus = d.get("education") or []
    has_college = any(
        _COLLEGE_DEGREE_RE.search(f"{e.get('degree', '')} {e.get('school', '')}")
        for e in edus
    )
    if not has_college:
        return
    kept = [
        e for e in edus
        if not _SCHOOL_MARK_EDU_RE.search(f"{e.get('degree', '')} {e.get('school', '')} {e.get('details', '')}")
    ]
    if len(kept) < len(edus):
        removed = len(edus) - len(kept)
        d["education"] = kept
        changes.append(f"removed {removed} Class X/XII school education row(s)")


def _fix_trim_creative_tools(d: dict, changes: list[str]) -> None:
    noise_low = {t.lower() for t in _CREATIVE_NOISE_TOOLS}
    removed_items: list[str] = []
    new_skills = []
    for grp in (d.get("skills") or []):
        items = list(grp.get("items") or [])
        kept = []
        for item in items:
            ilow = item.strip().lower()
            is_noise = ilow in noise_low or any(re.search(r"\b" + re.escape(nt) + r"\b", ilow) for nt in noise_low)
            if is_noise:
                removed_items.append(item.strip())
            else:
                kept.append(item)
        if kept:
            new_skills.append({"category": grp.get("category") or "Technical Skills", "items": kept})
    if removed_items:
        d["skills"] = new_skills
        changes.append(f"trimmed non-SWE design tools ({', '.join(removed_items[:4])})")


def _fix_cliche_and_pronouns(d: dict, changes: list[str], do_cliche: bool = True, do_pronouns: bool = True) -> None:
    def _clean_txt(txt: str) -> str:
        s = txt or ""
        if do_pronouns:
            s = re.sub(r"\bI\s+am\s+a\s+", "Experienced ", s, flags=re.I)
            s = re.sub(r"\bI\s+have\s+", "Experienced with ", s, flags=re.I)
            s = re.sub(r"\bmy\s+team\b", "the team", s, flags=re.I)
            s = re.sub(r"\b(?:I|my|me|myself)\b\s*", "", s)
        if do_cliche:
            s = _CLICHE_FLUFF_RE.sub("", s)
        s = re.sub(r"\s{2,}", " ", s)
        s = re.sub(r"\s+([,.;:])", r"\1", s)
        s = re.sub(r"^[,.;:\s]+", "", s).strip()
        if s and s[0].islower():
            s = s[0].upper() + s[1:]
        return s

    touched = False
    if d.get("summary"):
        ns = _clean_txt(d["summary"])
        if ns != d["summary"]:
            d["summary"] = ns
            touched = True
    for sec in ("experience", "projects"):
        for entry in (d.get(sec) or []):
            nb = []
            for b in (entry.get("bullets") or []):
                cb = _clean_txt(b)
                if cb != b:
                    touched = True
                if cb:
                    nb.append(cb)
            entry["bullets"] = nb
    if touched:
        changes.append("cleaned cliché filler and first-person pronouns")


def _rewrite_single_bullet_action_verb(bullet: str, sec_name: str) -> str:
    s = _BULLET_PREFIX_RE.sub("", (bullet or "").strip()).strip()
    if not s:
        return ""
    for pat, repl in _PASSIVE_REWRITES:
        if pat.search(s):
            s = pat.sub(repl, s, count=1).strip()
            break
    s = re.sub(r"^using\s+([^,]+?),\s+", lambda m: f"Leveraged {m.group(1)} to ", s, flags=re.I)
    s = re.sub(r"^(?:a|an|the)\s+", "", s, flags=re.I).strip()

    first_w = re.split(r"[^A-Za-z]+", s)[0].lower() if s else ""
    if first_w in _GERUND_TO_VERB:
        verb = _GERUND_TO_VERB[first_w]
        s = verb + s[len(first_w):]
        first_w = verb.lower()

    if first_w not in _ACTION_VERBS:
        # Preserve acronyms (API, SQL, ERP) or capitalized brand names (Odoo, React); lowercase regular leading nouns
        lead_tok = s.split()[0] if s.split() else ""
        if len(s) > 1 and not (len(lead_tok) >= 2 and (lead_tok.isupper() or any(ch.isupper() for ch in lead_tok[1:]))):
            s_tail = s[0].lower() + s[1:]
        else:
            s_tail = s
        prefix = "Built" if sec_name == "projects" else "Engineered"
        s = f"{prefix} {s_tail}"

    if s and s[0].islower():
        s = s[0].upper() + s[1:]
    if s and not s.endswith((".", "!", "?")):
        s += "."
    return s


def _fix_action_verbs(d: dict, profile: UserProfile | None, secrets_dict: dict | None, changes: list[str]) -> None:
    weak_targets = []
    for sec in ("experience", "projects"):
        for e_idx, entry in enumerate(d.get(sec) or []):
            for b_idx, b in enumerate(entry.get("bullets") or []):
                cleaned = _BULLET_PREFIX_RE.sub("", (b or "").strip()).strip()
                first_w = re.split(r"[^A-Za-z]+", cleaned)[0].lower() if cleaned else ""
                if not cleaned or first_w not in _ACTION_VERBS:
                    weak_targets.append({"section": sec, "entry_index": e_idx, "bullet_index": b_idx, "text": b})

    if weak_targets and secrets_dict and (secrets_dict.get("gemini_api_key") or secrets_dict.get("anthropic_api_key")):
        prompt = (
            "Rewrite each resume bullet below so it starts with a strong past-tense software engineering action verb "
            "(e.g. Built, Engineered, Architected, Developed, Integrated, Automated, Optimized, Reduced, Led).\n"
            "STRICT RULES: Keep facts 100% faithful to the original bullet. Never invent metrics or technologies. Keep each under 24 words.\n"
            'Return STRICT JSON: {"rewrites": [{"section": str, "entry_index": int, "bullet_index": int, "improved": str}]}\n\n'
            f"BULLETS:\n{json.dumps(weak_targets[:12])}"
        )
        ai_out, _ = _call_ai_json(profile, secrets_dict, prompt, max_tokens=900, temperature=0.2)
        if isinstance(ai_out, dict):
            for rw in (ai_out.get("rewrites") or []):
                if not isinstance(rw, dict):
                    continue
                sec = rw.get("section")
                if sec not in ("experience", "projects"):
                    continue
                try:
                    ei, bi = int(rw.get("entry_index", -1)), int(rw.get("bullet_index", -1))
                except Exception:
                    continue
                imp = _clean_str(rw.get("improved"), 400)
                entries = d.get(sec) or []
                if imp and 0 <= ei < len(entries) and 0 <= bi < len(entries[ei].get("bullets") or []):
                    entries[ei]["bullets"][bi] = imp

    fixed_cnt = 0
    for sec in ("experience", "projects"):
        for entry in (d.get(sec) or []):
            bullets = entry.get("bullets") or []
            new_bullets = []
            for b in bullets:
                rewritten = _rewrite_single_bullet_action_verb(b, sec)
                if rewritten != b:
                    fixed_cnt += 1
                if rewritten:
                    new_bullets.append(rewritten)
            entry["bullets"] = new_bullets
    if fixed_cnt:
        changes.append(f"upgraded {fixed_cnt} bullet(s) to lead with strong action verbs")


def _fix_add_profile_links(d: dict, profile: UserProfile | None, changes: list[str]) -> None:
    if not profile:
        return
    cur_links = list((d.get("personal") or {}).get("links") or [])
    cur_low = {x.strip().lower().rstrip("/") for x in cur_links}
    added = []
    try:
        prof_links = json.loads(getattr(profile, "links_json", "[]") or "[]")
    except Exception:
        prof_links = []
    for lk in prof_links:
        clean = _clean_str(lk, 300)
        if clean and clean.lower().rstrip("/") not in cur_low:
            cur_links.append(clean)
            cur_low.add(clean.lower().rstrip("/"))
            added.append(clean)
    gh_user = _clean_str(getattr(profile, "github_user", ""), 100)
    if gh_user and not any("github.com" in x for x in cur_low):
        gh_url = f"https://github.com/{gh_user}"
        cur_links.append(gh_url)
        added.append(gh_url)
    if added:
        d["personal"]["links"] = cur_links[:8]
        changes.append(f"added {len(added)} profile link(s)")


def _fix_tighten_page_fit(d: dict, changes: list[str]) -> None:
    _fix_remove_school_marks(d, changes)
    _fix_trim_creative_tools(d, changes)
    _fix_cliche_and_pronouns(d, changes)

    def _cur_pages() -> int:
        is_ltx = d.get("template") == "latex"
        _, pgs = _render_pdf_with_pages(d, tight=is_ltx)
        return pgs

    pages = _cur_pages()
    if pages > 1 and d.get("template") != "latex":
        d["template"] = "latex"
        changes.append("switched to compact 1-page Overleaf LaTeX layout")
        pages = _cur_pages()

    if pages > 1 and d.get("summary"):
        words = d["summary"].split()
        if len(words) > 38:
            sentences = re.split(r"(?<=[.!?])\s+", d["summary"].strip())
            trimmed = " ".join(sentences[:2]).strip()
            if len(trimmed.split()) > 40 or not trimmed:
                trimmed = " ".join(words[:36]).rstrip(",;:") + "."
            if trimmed != d["summary"]:
                d["summary"] = trimmed
                changes.append("tightened summary length")
                pages = _cur_pages()

    if pages > 1:
        trimmed_bullets = False
        for pr in (d.get("projects") or []):
            if len(pr.get("bullets") or []) > 2:
                pr["bullets"] = pr["bullets"][:2]
                trimmed_bullets = True
        if trimmed_bullets:
            changes.append("capped project bullets to 2 concise lines each")
            pages = _cur_pages()

    dropped_proj = 0
    while pages > 1 and len(d.get("projects") or []) > 3:
        d["projects"].pop()
        dropped_proj += 1
        pages = _cur_pages()
    if dropped_proj:
        changes.append(f"trimmed {dropped_proj} overflow project(s) for clean 1-page fit")

    if pages > 1 and len(d.get("certifications") or []) > 2:
        d["certifications"] = d["certifications"][:2]
        changes.append("trimmed older certifications for 1-page fit")
        pages = _cur_pages()

    while pages > 1 and len(d.get("projects") or []) > 2:
        d["projects"].pop()
        changes.append("trimmed overflow project for 1-page fit")
        pages = _cur_pages()


def _metric_hint_for_bullet(bullet: str) -> tuple[str, str]:
    low = (bullet or "").lower()
    if any(k in low for k in ("api", "endpoint", "query", "sql", "database", "latency", "backend")):
        return "Add latency %, endpoint count, or query speedup", "cutting API response time by 35% across 12+ endpoints"
    if any(k in low for k in ("odoo", "erp", "pos", "client", "workflow", "automation", "automate")):
        return "Add modules, client count, or hours saved", "automating 5+ workflows and saving 6 hrs/week for 4 clients"
    if any(k in low for k in ("react", "ui", "frontend", "dashboard", "portal", "app", "mobile")):
        return "Add user count, load speed %, or screens", "serving 200+ users with 30% faster page loads"
    if any(k in low for k in ("ai", "ml", "model", "mediapipe", "lstm", "tensorflow", "llm")):
        return "Add accuracy %, dataset size, or inference ms", "achieving 92%+ accuracy at <100ms inference latency"
    return "Add %, users, modules, or time saved", "improving execution speed by 30% across 3+ core modules"


def _build_metric_prompts_and_convert_words(
    d: dict,
    profile: UserProfile | None,
    secrets_dict: dict | None,
    changes: list[str],
) -> list[dict]:
    converted = 0
    for sec in ("experience", "projects"):
        for entry in (d.get(sec) or []):
            nb = []
            for b in (entry.get("bullets") or []):
                b2 = _WORD_NUM_RE.sub(lambda m: f"{_WORD_NUM_MAP.get(m.group(1).lower(), m.group(1))} {m.group(2)}", b)
                if b2 != b:
                    converted += 1
                nb.append(b2)
            entry["bullets"] = nb
    if converted:
        changes.append(f"converted {converted} written number(s) into scannable ATS digits")

    candidates = []
    for sec in ("experience", "projects"):
        for e_idx, entry in enumerate(d.get(sec) or []):
            label = entry.get("role") or entry.get("name") or sec.title()
            for b_idx, b in enumerate(entry.get("bullets") or []):
                if not _METRIC_DETECT_RE.search(b):
                    hint, ex = _metric_hint_for_bullet(b)
                    candidates.append({
                        "section": sec,
                        "entry_index": e_idx,
                        "bullet_index": b_idx,
                        "entry_label": label,
                        "original": b,
                        "hint": hint,
                        "example": ex,
                    })
    if not candidates:
        return []

    prompts_out = []
    ai_map: dict[tuple[str, int, int], str] = {}
    if secrets_dict and (secrets_dict.get("gemini_api_key") or secrets_dict.get("anthropic_api_key")):
        prompt = (
            "For each unquantified resume bullet below, suggest a concise metric-ready rewrite that keeps ALL original facts "
            "and adds a realistic bracketed placeholder like [30%] or [500+ users] ONLY where the candidate should fill their real metric.\n"
            'Return STRICT JSON: {"items": [{"section": str, "entry_index": int, "bullet_index": int, "suggested": str}]}\n\n'
            f"BULLETS:\n{json.dumps([{k: c[k] for k in ('section', 'entry_index', 'bullet_index', 'entry_label', 'original')} for c in candidates[:5]])}"
        )
        ai_out, _ = _call_ai_json(profile, secrets_dict, prompt, max_tokens=700, temperature=0.25)
        if isinstance(ai_out, dict):
            for it in (ai_out.get("items") or []):
                if isinstance(it, dict):
                    try:
                        key = (str(it.get("section")), int(it.get("entry_index", -1)), int(it.get("bullet_index", -1)))
                        sug = _clean_str(it.get("suggested"), 350)
                        if sug:
                            ai_map[key] = sug
                    except Exception:
                        pass

    for c in candidates[:5]:
        key = (c["section"], c["entry_index"], c["bullet_index"])
        base_orig = c["original"].rstrip(". ")
        fallback_sug = f"{base_orig}, {c['example']}."
        prompts_out.append({
            **c,
            "suggested": ai_map.get(key) or fallback_sug,
        })
    return prompts_out


def apply_ats_fixes_to_draft(
    profile: UserProfile | None,
    secrets_dict: dict | None,
    draft: dict,
    fix_id: str = "all",
    job_description: str = "",
) -> dict:
    """Apply 1-click ATS diagnostic fixes safely to a resume draft without fabricating metrics."""
    d = normalize_draft(draft)
    fid = (fix_id or "all").strip().lower()
    changes: list[str] = []
    metric_prompts: list[dict] = []

    if fid in ("remove_school_marks", "all"):
        _fix_remove_school_marks(d, changes)
    if fid in ("trim_creative_tools", "all"):
        _fix_trim_creative_tools(d, changes)
    if fid in ("fix_cliche_buzzwords", "fix_pronouns", "all"):
        _fix_cliche_and_pronouns(
            d,
            changes,
            do_cliche=(fid in ("fix_cliche_buzzwords", "all")),
            do_pronouns=(fid in ("fix_pronouns", "all")),
        )
    if fid in ("add_profile_links", "all"):
        _fix_add_profile_links(d, profile, changes)
    if fid == "fix_section_headings":
        if not (d.get("summary") or "").strip():
            role_lbl = (d.get("personal") or {}).get("headline") or "Software Developer"
            sk = [x for g in (d.get("skills") or []) for x in (g.get("items") or [])][:5]
            sk_txt = ", ".join(sk) or "Python and modern web technologies"
            d["summary"] = f"Results-driven {role_lbl} experienced in designing and shipping reliable software using {sk_txt}."
            changes.append("added concise Summary section")
    if fid in ("fix_lowercase_months", "fix_hyphen_breaks", "all"):
        before = json.dumps(d, sort_keys=True)
        d = normalize_draft(d)
        if json.dumps(d, sort_keys=True) != before:
            changes.append("normalized date capitalization and line wraps")
    if fid in ("fix_action_verbs", "all"):
        _fix_action_verbs(d, profile, secrets_dict, changes)
    if fid in ("tighten_page_fit", "all"):
        _fix_tighten_page_fit(d, changes)
    if fid in ("fix_quantified_metrics", "all"):
        metric_prompts = _build_metric_prompts_and_convert_words(d, profile, secrets_dict, changes)

    d = normalize_draft(d)
    return {
        "draft": d,
        "changes": list(dict.fromkeys(changes)),
        "metric_prompts": metric_prompts,
    }
