import io
import json
import re
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

from backend.models import UserProfile
from backend.services.matcher import extract_resume_text, find_skills

_ACTION_VERBS = {
    "accelerated", "architected", "automated", "built", "configured", "created",
    "debugged", "delivered", "deployed", "designed", "developed", "engineered",
    "enhanced", "established", "executed", "expanded", "implemented", "improved",
    "increased", "integrated", "launched", "led", "maintained", "migrated",
    "modernized", "optimized", "orchestrated", "owned", "pioneered", "reduced",
    "refactored", "resolved", "scaled", "shipped", "simplified", "spearheaded",
    "streamlined", "tested", "trained", "transformed", "upgraded",
}

_JD_STOPWORDS = {
    "about", "above", "across", "after", "again", "against", "all", "also", "among", "and",
    "any", "are", "around", "because", "been", "before", "being", "below", "between", "both",
    "build", "building", "but", "can", "company", "create", "data", "degree", "description",
    "design", "develop", "developer", "development", "education", "engineer", "engineering",
    "ensure", "etc", "experience", "experienced", "for", "from", "good", "have", "having",
    "help", "high", "including", "into", "job", "join", "knowledge", "like", "looking",
    "maintain", "make", "more", "most", "must", "need", "new", "not", "other", "our", "out",
    "over", "part", "people", "position", "preferred", "problem", "product", "products",
    "projects", "required", "requirements", "responsibilities", "role", "same", "should",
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
        "images": 0,
        "tables": 0,
        "textboxes": 0,
        "chars_per_page": len(extracted_text),
        "short_line_ratio": 0.0,
        "garbled_chars": 0,
    }
    if raw_bytes and ext == ".pdf":
        try:
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(raw_bytes))
            info["pages"] = max(1, len(reader.pages))
            info["chars_per_page"] = round(len(extracted_text) / info["pages"])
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
    else:
        info["pages"] = max(1, round(len(extracted_text.split()) / 420))

    lines = [ln.strip() for ln in (extracted_text or "").splitlines() if ln.strip()]
    if lines:
        short_lines = sum(1 for ln in lines if 1 <= len(ln.split()) <= 2)
        info["short_line_ratio"] = round(short_lines / len(lines), 2)
    info["garbled_chars"] = len(re.findall(r"[\ufffd\x00-\x08\x0b\x0c\x0e-\x1f]", extracted_text or ""))
    return info


def _extract_jd_keywords(jd_text: str, extra_skills: list[str] | None = None) -> list[str]:
    skills = find_skills(jd_text, extra_skills=extra_skills)
    words = re.findall(r"[A-Za-z][A-Za-z0-9+#.\-]{2,}", (jd_text or "").lower())
    counts = Counter(w for w in words if w not in _JD_STOPWORDS and not w.isdigit())
    extra_kws = [w for w, cnt in counts.most_common(25) if cnt >= 2 and w not in skills]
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

    def add_check(category: str, status: str, title: str, detail: str):
        checks.append({"category": category, "status": status, "title": title, "detail": detail})

    # 1. Parseability & File Structure (0-25)
    parse_score = 25
    if struct["ext"] not in (".pdf", ".docx", ".txt", ".md"):
        parse_score -= 10
        add_check("parseability", "warn", "Unusual file format", "Prefer text-based .pdf or .docx for maximum ATS compatibility.")
    else:
        add_check("parseability", "pass", f"ATS-supported format ({struct['ext']})", "File format is standard across Greenhouse, Lever, Workday, and Taleo.")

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

    parse_score = max(0, min(25, parse_score))

    # 2. Sections & Contact Info (0-25)
    sec_score = 0
    has_email = bool(re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", txt))
    has_phone = bool(re.search(r"(?:\+?\d[\d\s\-().]{7,}\d)", txt))
    has_links = bool(re.search(r"(?:linkedin\.com|github\.com|https?://)", txt, re.I))

    if has_email:
        sec_score += 5
        add_check("sections", "pass", "Email address detected", "Recruiters and ATS parsers can capture your email.")
    else:
        add_check("sections", "critical", "Missing email address", "Include a plain-text email address in the main body (not inside a header/footer image).")

    if has_phone:
        sec_score += 4
    else:
        add_check("sections", "warn", "Phone number not clearly detected", "Add a standard phone number with country/area code.")

    if has_links:
        sec_score += 4
        add_check("sections", "pass", "Portfolio / GitHub / LinkedIn URL found", "Links are extractable in plain text.")
    else:
        add_check("sections", "warn", "No LinkedIn / GitHub URL found", "Include full plain-text URLs to your GitHub or LinkedIn profile.")

    section_defs = [
        ("Experience", r"\b(work\s+experience|professional\s+experience|experience|employment|internships?)\b", 4),
        ("Education", r"\b(education|academic|qualifications?|university|b\.?tech|bachelor|master)\b", 3),
        ("Skills", r"\b(technical\s+skills|core\s+skills|skills|technologies|tech\s+stack)\b", 3),
        ("Projects / Summary", r"\b(projects?|summary|profile|objective|achievements?)\b", 2),
    ]
    missing_secs = []
    for sec_name, pat, pts in section_defs:
        if re.search(pat, txt, re.I):
            sec_score += pts
        else:
            missing_secs.append(sec_name)
    if not missing_secs:
        add_check("sections", "pass", "All standard ATS section headings present", "Detected Experience, Education, Skills, and Projects/Summary.")
    else:
        add_check("sections", "warn", f"Missing standard headings: {', '.join(missing_secs)}", "Use standard labels like 'Experience', 'Education', 'Skills', and 'Projects'.")

    sec_score = max(0, min(25, sec_score))

    # 3. Impact, Action Verbs & Formatting (0-25)
    imp_score = 0
    metrics = re.findall(r"(?:\b\d+(?:\.\d+)?%|\$\s?\d+[\d,.kKmMbB]*|₹\s?\d+[\d,.kKlLcC]*|\b\d+(?:\+(?!\w)|x\b)|\b\d{2,}\s*(?:ms|sec|users|clients|requests|repos|students|modules|projects|schools|colleges|integrations)\b)", txt, re.I)
    metric_cnt = len(metrics)
    if metric_cnt >= 4:
        imp_score += 10
        add_check("impact", "pass", f"Strong quantified impact ({metric_cnt} metrics)", "Numbers, percentages, and scale metrics stand out to both ATS rankings and recruiters.")
    elif metric_cnt >= 1:
        imp_score += 6
        add_check("impact", "warn", f"Limited quantified metrics ({metric_cnt} found)", "Aim for 4+ quantified outcomes (e.g. 'Reduced API latency by 35%', 'Served 2,000+ users').")
    else:
        imp_score += 1
        add_check("impact", "critical", "No quantified metrics detected", "Add measurable results (%, latency, revenue, users, time saved) to your bullets.")

    lower_words = {w.lower() for w in words}
    used_verbs = sorted(lower_words & _ACTION_VERBS)
    if len(used_verbs) >= 6:
        imp_score += 9
        add_check("impact", "pass", f"Strong action verbs ({len(used_verbs)} used)", f"Examples: {', '.join(used_verbs[:6])}.")
    elif len(used_verbs) >= 2:
        imp_score += 5
        add_check("impact", "warn", f"Could use stronger action verbs ({len(used_verbs)} found)", "Start bullet points with strong verbs like Built, Architected, Automated, Optimized, Led.")
    else:
        imp_score += 1
        add_check("impact", "warn", "Very few action verbs detected", "Replace passive phrasing ('Responsible for...') with action verbs ('Built...', 'Deployed...').")

    bullet_lines = [ln for ln in lines if re.match(r"^[•\-*–◦▪]\s+", ln)]
    if len(bullet_lines) >= 4:
        imp_score += 4
        add_check("impact", "pass", f"Clean bulleted structure ({len(bullet_lines)} bullets)", "Bullet points make achievements easy to scan.")
    else:
        imp_score += 1
        add_check("impact", "warn", "Few bullet points detected", "Use concise bullet points instead of dense paragraphs for experience & projects.")

    pronouns = len(re.findall(r"\b(i|my|me|myself)\b", txt))
    if pronouns <= 2:
        imp_score += 2
    else:
        add_check("impact", "warn", f"First-person pronouns used ({pronouns}x)", "Resumes traditionally omit 'I', 'my', and 'me' for crisper ATS readability.")

    imp_score = max(0, min(25, imp_score))

    # 4. Length, Readability & Skills Density (0-25)
    read_score = 0
    if 280 <= word_count <= 900:
        read_score += 13
        add_check("readability", "pass", f"Ideal resume length ({word_count} words)", "Fits cleanly within the standard 1-2 page ATS sweet spot.")
    elif 180 <= word_count < 280:
        read_score += 8
        add_check("readability", "warn", f"Resume is quite short ({word_count} words)", "Consider expanding project details and technical skills (target 350-750 words).")
    elif word_count > 900:
        read_score += 7
        add_check("readability", "warn", f"Resume may be too long ({word_count} words, ~{struct['pages']} pages)", "Trim older/redundant bullets so key keywords stay high-density.")
    else:
        read_score += 3
        add_check("readability", "critical", f"Very little content ({word_count} words)", "Resume lacks enough content for reliable ATS matching.")

    if len(detected_skills) >= 8:
        read_score += 12
        add_check("readability", "pass", f"Rich technical keyword density ({len(detected_skills)} skills)", "ATS keyword filters can easily index your stack.")
    elif len(detected_skills) >= 4:
        read_score += 8
        add_check("readability", "warn", f"Moderate skill count ({len(detected_skills)} skills)", "Explicitly list frameworks, databases, and tools in a dedicated Skills section.")
    else:
        read_score += 3
        add_check("readability", "critical", f"Low recognizable technical skills ({len(detected_skills)})", "Spell out technologies clearly (avoid vague terms or abbreviations only).")

    read_score = max(0, min(25, read_score))

    # 5. Optional Job Description Keyword Match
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

        overall = round(
            (parse_score / 25) * 20
            + (sec_score / 25) * 20
            + (imp_score / 25) * 20
            + (read_score / 25) * 15
            + (jd_pct / 100) * 25
        )
    else:
        overall = parse_score + sec_score + imp_score + read_score

    overall = max(0, min(100, int(overall)))
    grade = "ATS Ready" if overall >= 80 else ("Needs Polish" if overall >= 60 else "High ATS Risk")

    return {
        "overall_score": overall,
        "grade": grade,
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
