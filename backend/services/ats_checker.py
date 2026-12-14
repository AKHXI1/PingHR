import io
import json
import re
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

from backend.models import UserProfile
from backend.services.matcher import extract_resume_text, find_skills, strip_latex_comments

_ACTION_VERBS = {
    "accelerated", "accelerate", "architected", "architect", "automated", "automate",
    "built", "build", "conducted", "conduct", "configured", "configure",
    "created", "create", "debugged", "debug", "delivered", "deliver",
    "deployed", "deploy", "designed", "design", "developed", "develop",
    "engineered", "engineer", "enhanced", "enhance", "established", "establish",
    "executed", "execute", "expanded", "expand", "implemented", "implement",
    "improved", "improve", "increased", "increase", "integrated", "integrate",
    "launched", "launch", "led", "lead", "maintained", "maintain",
    "migrated", "migrate", "modernized", "modernize", "optimized", "optimize",
    "orchestrated", "orchestrate", "owned", "own", "pioneered", "pioneer",
    "progressed", "reduced", "reduce", "refactored", "refactor",
    "resolved", "resolve", "scaled", "scale", "secured", "secure",
    "shipped", "ship", "simplified", "simplify", "spearheaded", "spearhead",
    "streamlined", "streamline", "tested", "test", "trained", "train",
    "transformed", "transform", "upgraded", "upgrade",
}

_CREATIVE_NOISE_TOOLS = {
    "photoshop", "adobe illustrator", "illustrator", "premiere pro",
    "after effects", "canva", "coreldraw", "indesign",
}

_WEAK_BULLET_PREFIX_RE = re.compile(r"^[•\-*–◦▪]\s*(?:worked\s+on|responsible\s+for|helped\s+with|assisted\s+in|tasked\s+with|involved\s+in)\b", re.I)
_CLICHE_FLUFF_RE = re.compile(r"\b(?:hard[\s-]?working|fast\s+learner|quick\s+learner|team\s+player|self[\s-]?motivated|go[\s-]?getter|passionate\s+individual)\b", re.I)

_JD_STOPWORDS = {
    "about", "above", "across", "after", "again", "against", "all", "also", "among", "and",
    "any", "are", "around", "because", "been", "before", "being", "below", "between", "both",
    "build", "building", "but", "can", "company", "create", "data", "degree", "description",
    "design", "develop", "developer", "development", "education", "engineer", "engineering",
    "ensure", "etc", "experience", "experienced", "for", "from", "good", "have", "having",
    "help", "high", "including", "into", "job", "join", "knowledge", "like", "looking",
    "maintain", "make", "more", "most", "must", "need", "new", "not", "other", "our", "out",
    "over", "part", "people", "position", "preferred", "problem", "product", "products",
    "projects", "required", "requirements", "responsibilities", "role", "roles", "same", "senior", "junior", "fresher", "lead", "staff", "intern", "should",
    "skills", "software", "solutions", "some", "strong", "such", "support", "system",
    "systems", "team", "teams", "tech", "technical", "technology", "than", "that", "their",
    "them", "then", "there", "these", "they", "this", "those", "through", "time", "tools",
    "under", "understanding", "use", "using", "very", "want", "well", "what", "when",
    "where", "which", "while", "who", "will", "with", "within", "without", "work", "working",
    "world", "would", "year", "years", "you", "your",
}


def _inspect_file_structure(raw_bytes: bytes | None, filename: str, extracted_text: str) -> dict:
    ext = Path(filename or "resume.txt").suffix.lower()
    info = {
        "ext": ext,
        "pages": 1,
        "last_page_chars": len(extracted_text),
        "images": 0,
        "tables": 0,
        "textboxes": 0,
        "chars_per_page": len(extracted_text),
        "short_line_ratio": 0.0,
        "garbled_chars": 0,
        "hyphen_breaks": [],
        "latex_multicol": False,
        "latex_no_hyphen": False,
    }
    if raw_bytes and ext == ".pdf":
        try:
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(raw_bytes))
            info["pages"] = max(1, len(reader.pages))
            info["chars_per_page"] = round(len(extracted_text) / info["pages"])
            try:
                info["last_page_chars"] = len((reader.pages[-1].extract_text() or "").strip())
            except Exception:
                pass
            img_cnt = 0
            for pg in reader.pages:
                try:
                    img_cnt += len(getattr(pg, "images", []) or [])
                except Exception:
                    pass
            info["images"] = img_cnt
        except Exception:
            pass
    elif raw_bytes and ext == ".docx":
        try:
            import docx
            doc = docx.Document(io.BytesIO(raw_bytes))
            info["tables"] = len(doc.tables)
            xml_str = doc.element.xml
            info["textboxes"] = len(re.findall(r"txbxContent", xml_str or ""))
            info["pages"] = max(1, round(len(extracted_text.split()) / 420))
        except Exception:
            pass
    elif ext == ".tex":
        tex_src = ""
        if raw_bytes:
            tex_src = strip_latex_comments(bytes(raw_bytes).decode("utf-8", errors="replace"))
        info["pages"] = max(1, round(len(extracted_text.split()) / 480))
        info["latex_multicol"] = bool(re.search(r"\\begin\{multicols\}|\\documentclass\[[^\]]*\btwocolumn\b", tex_src))
        info["latex_no_hyphen"] = bool(re.search(r"\\usepackage\[[^\]]*\bnone\b[^\]]*\]\{hyphenat\}|\\hyphenpenalty\s*=\s*10000", tex_src))
    else:
        info["pages"] = max(1, round(len(extracted_text.split()) / 420))

    lines = [ln.strip() for ln in (extracted_text or "").splitlines() if ln.strip()]
    if lines:
        short_lines = sum(1 for ln in lines if 1 <= len(ln.split()) <= 2)
        info["short_line_ratio"] = round(short_lines / len(lines), 2)
    info["garbled_chars"] = len(re.findall(r"[\ufffd\x00-\x08\x0b\x0c\x0e-\x1f]", extracted_text or ""))
    info["hyphen_breaks"] = [
        f"{m[0]}-{m[1]}"
        for m in re.findall(r"\b([A-Za-z]{3,})-\s*\r?\n\s*([a-z]{2,})\b", extracted_text or "")
    ]
    return info


def _extract_jd_keywords(jd_text: str, extra_skills: list[str] | None = None) -> list[str]:
    skills = find_skills(jd_text, extra_skills=extra_skills)
    raw_words = re.findall(r"[A-Za-z][A-Za-z0-9+#/\-]*", (jd_text or "").lower())
    words = [w.strip("./-") for w in raw_words if len(w.strip("./-")) >= 2]
    counts = Counter(w for w in words if len(w) >= 3 and w not in _JD_STOPWORDS and not w.isdigit())
    extra_kws = [w for w, cnt in counts.most_common(25) if (cnt >= 2 or len(counts) <= 18) and w not in skills]
    combined = list(dict.fromkeys(skills + extra_kws[:12]))
    return combined[:30]


def analyze_resume_ats(
    resume_text: str,
    filename: str = "resume.txt",
    raw_bytes: bytes | None = None,
    job_description: str = "",
    custom_skills: list[str] | None = None,
) -> dict:
    txt = (resume_text or "").strip()
    if not txt:
        raise ValueError("Resume text is empty. Upload a readable PDF, DOCX, TXT, or MD resume first.")

    struct = _inspect_file_structure(raw_bytes, filename, txt)
    words = re.findall(r"\b\w+\b", txt)
    word_count = len(words)
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
    detected_skills = find_skills(txt, extra_skills=custom_skills)

    checks: list[dict] = []

    def add_check(category: str, status: str, title: str, detail: str, fix_id: str = "", fix_label: str = ""):
        item = {"category": category, "status": status, "title": title, "detail": detail}
        if fix_id and status != "pass":
            item["fix_id"] = fix_id
            item["fix_label"] = fix_label or "Fix"
        checks.append(item)

    # 1. Parseability & File Structure (0-25)
    parse_score = 25
    if struct["ext"] not in (".pdf", ".docx", ".tex", ".txt", ".md"):
        parse_score -= 10
        add_check("parseability", "warn", "Unusual file format", "Prefer text-based .pdf, .docx, or Overleaf .tex for maximum ATS compatibility.")
    else:
        fmt_note = "Overleaf LaTeX single-column source parses cleanly." if struct["ext"] == ".tex" else "File format is standard across Greenhouse, Lever, Workday, and Taleo."
        add_check("parseability", "pass", f"ATS-supported format ({struct['ext']})", fmt_note)

    if struct.get("latex_multicol"):
        parse_score -= 9
        add_check("parseability", "critical", "Multi-column LaTeX (multicols / twocolumn) detected", "Single-column Jake's Resume / article LaTeX templates parse reliably; multi-column templates can scramble text order.")

    if struct["ext"] == ".pdf" and struct["chars_per_page"] < 120:
        parse_score -= 18
        add_check("parseability", "critical", "Low selectable text (possible scanned PDF)", f"Only ~{struct['chars_per_page']} characters extracted per page. Export a text-based PDF instead of an image scan.")
    elif word_count >= 150:
        add_check("parseability", "pass", "Text extraction is clean", f"Extracted {word_count} words across {struct['pages']} page(s).")

    if struct["tables"] > 0 or struct["textboxes"] > 0:
        parse_score -= 7
        add_check("parseability", "warn", "Tables or text boxes detected in DOCX", f"Found {struct['tables']} table(s) and {struct['textboxes']} text box(es). Legacy ATS parsers may skip or reorder table content.")

    if struct["short_line_ratio"] > 0.58 and len(lines) > 15:
        parse_score -= 6
        add_check("parseability", "warn", "Possible multi-column fragmentation", f"{int(struct['short_line_ratio']*100)}% of extracted lines have 1-2 words. Single-column layouts parse most reliably.")
    else:
        add_check("parseability", "pass", "Linear reading order", "Extracted lines flow cleanly without heavy multi-column fragmentation.")

    if struct["images"] > 2:
        parse_score -= 4
        add_check("parseability", "warn", f"Embedded images detected ({struct['images']})", "Avoid placing skills, charts, or contact info inside images or icons.")

    if struct["garbled_chars"] > 3:
        parse_score -= 5
        add_check("parseability", "warn", "Encoding / special glyph artifacts", f"Detected {struct['garbled_chars']} unreadable control/replacement characters.")

    hy_breaks = struct["hyphen_breaks"]
    if len(hy_breaks) >= 2:
        parse_score -= 3
        add_check(
            "parseability",
            "warn",
            f"Hyphenated words split across lines ({len(hy_breaks)} found)",
            f"Broken words ({', '.join(hy_breaks[:4])}) split ATS tokens across line wraps — disable hyphenation or widen margins.",
            fix_id="fix_hyphen_breaks",
            fix_label="Fix Wraps",
        )

    if struct["ext"] == ".pdf" and struct["pages"] >= 2 and (word_count <= 650 or struct["last_page_chars"] < 1100):
        parse_score -= 3
        add_check(
            "parseability",
            "warn",
            f"Sparse Page {struct['pages']} overflow ({word_count} words total)",
            f"Page {struct['pages']} holds only {struct['last_page_chars']} characters. Tighten spacing/older school lines to fit cleanly on 1 page.",
            fix_id="tighten_page_fit",
            fix_label="Fit 1 Page",
        )

    parse_score = max(0, min(25, parse_score))

    # 2. Sections, Dates & Contact Info (0-25)
    sec_score = 0
    emails_found = list(dict.fromkeys(re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", txt)))
    phones_found = list(dict.fromkeys(
        m.strip() for m in re.findall(r"(?:\+\d{1,3}[\s.-]?)?(?:\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}|\d{5}[\s.-]?\d{5})", txt)
    ))
    links_found = list(dict.fromkeys(
        re.findall(r"(?:https?://[^\s|,)>\]]+|(?:linkedin\.com|github\.com|gitlab\.com)/[A-Za-z0-9_.\-/%]+)", txt, re.I)
    ))
    has_email = bool(emails_found)
    has_phone = bool(phones_found)
    has_linkedin = any("linkedin.com" in lk.lower() for lk in links_found)
    has_code_or_site = bool(re.search(r"(?:github\.com|gitlab\.com|https?://|[a-z0-9-]+\.(?:dev|io|me|com)/?)", txt, re.I))

    if has_email:
        sec_score += 4
        add_check("sections", "pass", "Email address detected", "Recruiters and ATS parsers can capture your email.")
    else:
        add_check("sections", "critical", "Missing email address", "Include a plain-text email address in the main body (not inside a header/footer image).")

    if has_phone:
        sec_score += 4
    else:
        add_check("sections", "warn", "Phone number not clearly detected", "Add a standard 10+ digit phone number with country/area code.")

    if has_linkedin and has_code_or_site:
        sec_score += 4
        add_check("sections", "pass", "LinkedIn & GitHub/Portfolio URLs found", "Key profile links are extractable in plain text.")
    elif has_linkedin or has_code_or_site:
        sec_score += 2
        add_check("sections", "warn", "Add both LinkedIn and GitHub/Portfolio links", "Including both LinkedIn and GitHub improves recruiter verification.", fix_id="add_profile_links", fix_label="Add Link")
    else:
        add_check("sections", "warn", "No LinkedIn / GitHub URL found", "Include full plain-text URLs to your GitHub or LinkedIn profile.", fix_id="add_profile_links", fix_label="Add Links")

    heading_lines = [ln for ln in lines if len(ln.split()) <= 5]
    section_defs = [
        ("Experience", r"\b(work\s+experience|professional\s+experience|experience|employment|internships?)\b", 2),
        ("Education", r"\b(education|academic|qualifications?)\b", 2),
        ("Skills", r"\b(technical\s+skills|core\s+skills|skills|technologies|tech\s+stack)\b", 2),
        ("Projects / Summary", r"\b(projects?|technical\s+projects|summary|professional\s+summary|profile|objective)\b", 2),
    ]
    missing_secs = []
    prose_only_secs = []
    for sec_name, pat, pts in section_defs:
        if any(re.search(pat, hln, re.I) for hln in heading_lines):
            sec_score += pts
        elif re.search(pat, txt, re.I):
            sec_score += max(1, pts // 2)
            prose_only_secs.append(sec_name)
        else:
            missing_secs.append(sec_name)
    if not missing_secs and not prose_only_secs:
        add_check("sections", "pass", "Standard standalone ATS headings present", "Detected Experience, Education, Skills, and Projects/Summary headings.")
    else:
        msg_parts = []
        if missing_secs:
            msg_parts.append(f"Missing: {', '.join(missing_secs)}")
        if prose_only_secs:
            msg_parts.append(f"Use dedicated heading lines for: {', '.join(prose_only_secs)}")
        add_check("sections", "warn", "Section heading structure can be clearer", " | ".join(msg_parts), fix_id="fix_section_headings", fix_label="Add Section")

    date_range_pat = (
        r"(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{4}|(?:19|20)\d{2})"
        r"\s*[–\-—to]+\s*"
        r"(?:present|current|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{4}|(?:19|20)\d{2})"
    )
    date_ranges_found = list(dict.fromkeys(m.group(0).strip() for m in re.finditer(date_range_pat, txt, re.I)))
    has_date_ranges = bool(date_ranges_found)
    lowercase_months = re.findall(r"\b(january|february|march|april|june|july|august|september|october|november|december)\s+\d{4}\b", txt)
    if has_date_ranges:
        sec_score += 5
        if lowercase_months:
            sec_score -= 2
            add_check("sections", "warn", f"Lowercase month formatting ({lowercase_months[0]})", "Capitalize all month names consistently (e.g. 'April 2026', not 'april 2026').", fix_id="fix_lowercase_months", fix_label="Fix Dates")
    else:
        sec_score += 1
        add_check("sections", "warn", "Standard date ranges not clearly detected", "Use standard 'Month YYYY – Month YYYY' or 'Present' dates for ATS timeline parsing.")

    sec_score = max(0, min(25, sec_score))

    # 3. Quantified Impact & Action Verbs (0-25)
    imp_score = 0
    all_bullets = [ln for ln in lines if re.match(r"^[•\-*–◦▪]\s+", ln)]
    work_bullets = [
        ln for ln in all_bullets
        if len(ln.split()) >= 6 and not re.match(r"^[•\-*–◦▪]\s*(?:cgpa|gpa|percentage|score)\b", ln, re.I)
    ]
    eval_bullets = work_bullets or all_bullets
    metric_pat = re.compile(
        r"(?:\b\d+(?:\.\d+)?%|\$\s?\d+[\d,.kKmMbB]*|₹\s?\d+[\d,.kKlLcC]*|\b\d+(?:\+|x)\b|\b\d{2,}\s*(?:ms|sec|min|hr|hrs|users|clients|requests|repos|students|modules|projects|schools|colleges|integrations|orders|customers)\b)",
        re.I,
    )
    metrics = metric_pat.findall(txt)
    metric_cnt = len(metrics)
    quant_bullets = [b for b in eval_bullets if metric_pat.search(b)]
    metric_bullet_cnt = len(quant_bullets)
    quant_ratio = (metric_bullet_cnt / len(eval_bullets)) if eval_bullets else 0.0

    if quant_ratio >= 0.50 and metric_bullet_cnt >= 3:
        imp_score += 11
        add_check("impact", "pass", f"Strong quantified impact ({metric_bullet_cnt}/{len(eval_bullets)} bullets)", "Numbers, percentages, and scale metrics back up your impact clearly.")
    elif quant_ratio >= 0.25 or metric_bullet_cnt >= 2:
        imp_score += 6
        add_check(
            "impact",
            "warn",
            f"Only {metric_bullet_cnt}/{max(1, len(eval_bullets))} work/project bullets quantified ({round(quant_ratio * 100)}%)",
            "Add measurable results (%, response time, throughput, users, or scale) to at least 50% of your experience & project bullets.",
            fix_id="fix_quantified_metrics",
            fix_label="Add Metrics",
        )
    elif metric_bullet_cnt >= 1:
        imp_score += 3
        add_check("impact", "warn", f"Limited quantified metrics ({metric_bullet_cnt} bullet)", "Aim for 4+ bullets with concrete numbers or percentages.", fix_id="fix_quantified_metrics", fix_label="Add Metrics")
    else:
        add_check("impact", "critical", "No quantified metrics in experience/project bullets", "Add measurable outcomes (%, latency, users, revenue, time saved) to your bullets.", fix_id="fix_quantified_metrics", fix_label="Add Metrics")

    bullet_verb_starts = 0
    weak_starts = 0
    for b in eval_bullets:
        cleaned_b = re.sub(r"^[•\-*–◦▪]\s+", "", b).strip()
        first_w = re.split(r"[^A-Za-z]+", cleaned_b)[0].lower() if cleaned_b else ""
        if first_w in _ACTION_VERBS:
            bullet_verb_starts += 1
        if _WEAK_BULLET_PREFIX_RE.match(b):
            weak_starts += 1
    lower_words = {w.lower() for w in words}
    used_verbs = sorted(lower_words & _ACTION_VERBS)
    verb_start_ratio = (bullet_verb_starts / len(eval_bullets)) if eval_bullets else (1.0 if len(used_verbs) >= 6 else 0.0)

    if verb_start_ratio >= 0.80 and len(used_verbs) >= 5 and weak_starts == 0:
        imp_score += 8
        add_check("impact", "pass", f"Strong action-verb bullet openings ({len(used_verbs)} verbs)", f"Examples: {', '.join(used_verbs[:6])}.")
    elif verb_start_ratio >= 0.50 or len(used_verbs) >= 3:
        imp_score += 5
        add_check("impact", "warn", f"Improve action-verb consistency ({bullet_verb_starts}/{max(1, len(eval_bullets))} bullets)", "Start every work/project bullet with a decisive past/present action verb (avoid 'Worked on...', 'Responsible for...').", fix_id="fix_action_verbs", fix_label="Fix Verbs")
    else:
        imp_score += 2
        add_check("impact", "warn", "Very few action verbs leading bullets", "Start bullets with Built, Architected, Engineered, Automated, Optimized, Reduced.", fix_id="fix_action_verbs", fix_label="Fix Verbs")
    if weak_starts > 0:
        imp_score = max(0, imp_score - 2)

    bullet_lines = all_bullets
    if len(eval_bullets) >= 5:
        imp_score += 4
        add_check("impact", "pass", f"Clean bulleted structure ({len(eval_bullets)} work/project bullets)", "Bullet points make achievements easy to scan.")
    else:
        imp_score += 1
        add_check("impact", "warn", "Few work/project bullet points detected", "Use concise bullet points instead of dense paragraphs for experience & projects.")

    pronouns = len(re.findall(r"\b(i|my|me|myself)\b", txt))
    if pronouns <= 1:
        imp_score += 2
    else:
        add_check("impact", "warn", f"First-person pronouns used ({pronouns}x)", "Resumes traditionally omit 'I', 'my', and 'me' for crisper ATS readability.", fix_id="fix_pronouns", fix_label="Remove I/My")

    imp_score = max(0, min(25, imp_score))

    # 4. Focus, Length & Skills Density (0-25)
    read_score = 0
    if 300 <= word_count <= 850 and not (struct["ext"] == ".pdf" and struct["pages"] >= 2 and word_count <= 650):
        read_score += 9
        add_check("readability", "pass", f"Ideal resume length ({word_count} words)", "Fits cleanly within the standard ATS sweet spot.")
    elif struct["pages"] >= 2 or word_count > 850:
        read_score += 6 if word_count <= 950 else 3
        add_check("readability", "warn", f"Length / page fit needs tightening ({word_count} words, {struct['pages']} page(s))", "Target 350–700 concise words fitting cleanly on 1 page (or full 2 pages for 5+ yrs).", fix_id="tighten_page_fit", fix_label="Fit 1 Page")
    elif word_count >= 200:
        read_score += 7
        add_check("readability", "warn", f"Resume is brief ({word_count} words, {struct['pages']} page)", "Add concise impact details or technical skills to reach 300–700 words on 1 page.")
    else:
        read_score += 3
        add_check("readability", "critical", f"Resume word count ({word_count}) is too low", "Aim for 350–750 focused words.")

    if len(detected_skills) >= 10:
        read_score += 10
        add_check("readability", "pass", f"Rich technical keyword density ({len(detected_skills)} skills)", "ATS keyword filters can easily index your stack.")
    elif len(detected_skills) >= 5:
        read_score += 7
        add_check("readability", "warn", f"Moderate technical skill count ({len(detected_skills)} skills)", "Explicitly list frameworks, databases, and tools in a dedicated Skills section.")
    else:
        read_score += 3
        add_check("readability", "critical", f"Low recognizable technical skills ({len(detected_skills)})", "Spell out technologies clearly (avoid vague terms or abbreviations only).")

    focus_score = 6
    txt_low = txt.lower()
    creative_hits = [t for t in _CREATIVE_NOISE_TOOLS if t in txt_low]
    if len(detected_skills) >= 6 and len(creative_hits) >= 2:
        focus_score -= 2
        add_check(
            "readability",
            "warn",
            f"Unfocused non-SWE design tools ({', '.join(creative_hits[:4])})",
            "Trim Photoshop/Illustrator/Premiere tools when applying to backend or software engineering ATS portals.",
            fix_id="trim_creative_tools",
            fix_label="Trim Tools",
        )
    if re.search(r"\b(?:b\.?tech|bachelor|b\.?s\.?|mca)\b", txt, re.I) and re.search(r"\b(?:class\s*x+|secondary\s+school|higher\s+secondary)\b", txt, re.I):
        focus_score -= 2
        add_check(
            "readability",
            "warn",
            "School marks (Class X / XII) take space below Bachelor's degree",
            "Remove Class X / XII percentages after graduation to shorten to 1 page and improve keyword density.",
            fix_id="remove_school_marks",
            fix_label="Remove Marks",
        )
    if _CLICHE_FLUFF_RE.search(txt):
        focus_score -= 1
        add_check("readability", "warn", "Generic buzzwords detected", "Replace soft filler ('fast learner', 'team player', 'hardworking') with concrete technical outcomes.", fix_id="fix_cliche_buzzwords", fix_label="Remove Fluff")

    read_score += max(0, focus_score)
    read_score = max(0, min(25, read_score))

    structure_score = max(0, min(100, parse_score + sec_score + imp_score + read_score))

    # 5. Optional Job Description Keyword Match ("As Per Apply")
    jd_clean = (job_description or "").strip()
    jd_match = None
    if jd_clean:
        jd_kws = _extract_jd_keywords(jd_clean, extra_skills=custom_skills)
        matched_kws = [kw for kw in jd_kws if re.search(r"(?<![\w+#.])" + re.escape(kw) + r"(?![\w+#])", txt, re.I)]
        missing_kws = [kw for kw in jd_kws if kw not in matched_kws]
        jd_pct = round((len(matched_kws) / max(1, len(jd_kws))) * 100) if jd_kws else 0
        jd_match = {
            "score": jd_pct,
            "total_keywords": len(jd_kws),
            "matched_keywords": matched_kws,
            "missing_keywords": missing_kws,
        }
        if jd_pct >= 70:
            add_check("keywords", "pass", f"Strong JD alignment ({jd_pct}%)", f"Matched {len(matched_kws)} of {len(jd_kws)} key terms from the job description.")
        elif jd_pct >= 40:
            add_check("keywords", "warn", f"Moderate JD alignment ({jd_pct}%)", f"Add missing relevant keywords if you have them: {', '.join(missing_kws[:6])}.")
        else:
            add_check("keywords", "critical", f"Low JD keyword overlap ({jd_pct}%)", f"Only matched {len(matched_kws)}/{len(jd_kws)} terms. Missing: {', '.join(missing_kws[:8])}.")

        overall = round(structure_score * 0.45 + jd_pct * 0.55)
    else:
        overall = structure_score

    overall = max(0, min(100, int(overall)))

    # 6. ATS-Friendly Pre-Check Gate + Parsed Extraction Proof
    headings_found = [s for s, _, _ in section_defs if s not in missing_secs]
    gate_blockers: list[str] = []
    if (struct["ext"] == ".pdf" and struct["chars_per_page"] < 120) or word_count < 85:
        gate_blockers.append("Unreadable or scanned resume text — upload a selectable text PDF, DOCX, or LaTeX (.tex) file.")
    if (struct["short_line_ratio"] > 0.62 and len(lines) > 15) or struct.get("latex_multicol"):
        gate_blockers.append("Multi-column / fragmented layout detected — switch to a clean 1-column alignment (e.g. Overleaf LaTeX template).")
    if struct["tables"] >= 2 or struct["textboxes"] >= 1:
        gate_blockers.append("Complex layout tables or text boxes detected — convert to standard linear headings & bullets.")
    if struct["garbled_chars"] > 5:
        gate_blockers.append("Unreadable font glyph encoding detected in extracted text.")
    if not has_email:
        gate_blockers.append("Email address could not be fetched from selectable text.")
    if len(missing_secs) >= 2:
        gate_blockers.append(f"Missing core ATS section headings: {', '.join(missing_secs)}.")
    if not has_date_ranges:
        gate_blockers.append("Clear experience/education timeline dates could not be parsed (use 'Month YYYY – Month YYYY' or 'Present').")

    ats_friendly = len(gate_blockers) == 0
    if not ats_friendly:
        overall = min(overall, 59)
        grade = "Fix ATS Format First"
    else:
        grade = "ATS Ready" if overall >= 80 else ("Needs Polish" if overall >= 60 else "High ATS Risk")

    layout_mode = (
        "Scanned / image PDF"
        if (struct["ext"] == ".pdf" and struct["chars_per_page"] < 120)
        else "Multi-column / fragmented"
        if ((struct["short_line_ratio"] > 0.62 and len(lines) > 15) or struct.get("latex_multicol"))
        else "Tables / text boxes"
        if (struct["tables"] > 0 or struct["textboxes"] > 0)
        else "Single-column linear"
    )
    extracted_summary = {
        "source_format": struct["ext"] or ".txt",
        "layout_mode": layout_mode,
        "emails": emails_found[:3],
        "phones": phones_found[:2],
        "links": links_found[:6],
        "headings_found": headings_found,
        "headings_missing": missing_secs,
        "date_ranges": date_ranges_found[:8],
        "skills_preview": detected_skills[:24],
        "skills_count": len(detected_skills),
    }

    return {
        "overall_score": overall,
        "structure_score": structure_score,
        "grade": grade,
        "ats_friendly": ats_friendly,
        "gate_status": "passed" if ats_friendly else "blocked",
        "gate_blockers": gate_blockers,
        "jd_match_blocked": bool(jd_match and not ats_friendly),
        "extracted_summary": extracted_summary,
        "filename": filename,
        "categories": {
            "parseability": {"score": parse_score, "max": 25, "label": "Parseability & Format"},
            "sections": {"score": sec_score, "max": 25, "label": "Sections & Contact"},
            "impact": {"score": imp_score, "max": 25, "label": "Impact & Action Verbs"},
            "readability": {"score": read_score, "max": 25, "label": "Length & Skill Density"},
        },
        "jd_match": jd_match,
        "checks": checks,
        "stats": {
            "pages": struct["pages"],
            "word_count": word_count,
            "bullet_count": len(bullet_lines),
            "metric_count": metric_cnt,
            "action_verb_count": len(used_verbs),
            "skills_detected": detected_skills,
        },
        "extracted_text": txt[:12000],
    }


def run_ai_ats_review(
    profile: UserProfile,
    secrets_dict: dict,
    resume_text: str,
    ats_report: dict,
    job_description: str = "",
) -> dict | None:
    gemini_key = secrets_dict.get("gemini_api_key", "")
    claude_key = secrets_dict.get("anthropic_api_key", "")
    if not (gemini_key or claude_key):
        return None

    missing = ", ".join((ats_report.get("jd_match") or {}).get("missing_keywords", [])[:10]) or "none"
    prompt = (
        "You are a senior technical recruiter and ATS specialist. Review this extracted resume text and ATS diagnostics.\n"
        f"ATS Score: {ats_report['overall_score']}/100 ({ats_report['grade']})\n"
        f"Missing JD keywords: {missing}\n"
        "Return STRICT JSON with keys:\n"
        "- executive_verdict: 2 concise sentences summarizing strengths and biggest ATS gap.\n"
        "- top_improvements: array of 3-5 concrete, actionable edits.\n"
        "- bullet_rewrites: array of up to 3 objects with {original, improved, reason} rewriting weak bullets from the resume using real facts (never invent metrics/skills).\n\n"
        f"RESUME:\n{resume_text[:4500]}\n\n"
        + (f"TARGET JOB DESCRIPTION:\n{job_description[:2500]}" if job_description.strip() else "")
    )

    provider = (profile.ai_provider or "auto").lower()
    if gemini_key and provider in ("auto", "gemini"):
        model = profile.gemini_model or "gemini-flash-lite-latest"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(gemini_key)}"
        body = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 900, "temperature": 0.4},
        }).encode("utf-8")
        try:
            req = urllib.request.Request(url, data=body, method="POST", headers={"content-type": "application/json"})
            with urllib.request.urlopen(req, timeout=25) as r:
                raw_txt = json.loads(r.read().decode("utf-8"))["candidates"][0]["content"]["parts"][0]["text"].strip()
                m = re.search(r"\{.*\}", raw_txt, re.S)
                return json.loads(m.group(0) if m else raw_txt)
        except Exception:
            pass

    if claude_key and provider in ("auto", "claude"):
        body = json.dumps({
            "model": profile.claude_model or "claude-sonnet-5-5",
            "max_tokens": 900,
            "temperature": 0.4,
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
                    return json.loads(m.group(0))
        except Exception:
            pass

    return None
