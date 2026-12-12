import hashlib
import json
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from backend.models import SentHash, UserProfile

UA = {"User-Agent": "PingHR/2.0 (multi-user job assistant)"}

_RAW_SKILLS = """python java javascript typescript c c++ c# .net golang go rust php ruby kotlin swift scala sql
nosql postgresql mysql mongodb redis oracle sqlite django flask fastapi spring spring-boot laravel express node.js
react angular vue next.js nuxt svelte html css scss sass tailwind bootstrap odoo erp xml xml-rpc rest-api jsonrpc graphql microservices
docker kubernetes aws azure gcp terraform ansible jenkins ci/cd git github gitlab linux bash shell devops
selenium playwright pytest junit testing qa machine learning deep learning computer vision opencv pandas numpy tensorflow pytorch scikit-learn
llm rag langchain openai gemini data engineering etl spark kafka airflow power bi tableau excel android ios flutter react native
mongoose handlebars websocket websockets mediapipe figma lstm solidity hardhat jupyter chrome extension cybersecurity networking agile scrum jira""".split("\n")

_SKILLS_BASE = [s for line in _RAW_SKILLS for s in line.split(" ") if s]
_MULTI_WORD = [
    "rest api", "rest apis", "restful api", "restful apis",
    "machine learning", "deep learning", "computer vision",
    "data engineering", "power bi", "react native", "chrome extension",
    "spring boot",
]
for _m in _MULTI_WORD:
    for _part in _m.split(" "):
        if _part in _SKILLS_BASE:
            _SKILLS_BASE.remove(_part)
    _SKILLS_BASE.append(_m)
SKILLS = sorted(set(_SKILLS_BASE))

_LANG_SKILL_MAP = {
    "JavaScript": ["javascript", "node.js"],
    "TypeScript": ["typescript", "javascript"],
    "Python": ["python"],
    "Java": ["java"],
    "Go": ["golang"],
    "Rust": ["rust"],
    "Ruby": ["ruby"],
    "PHP": ["php"],
    "C#": ["c#", ".net"],
    "C++": ["c++"],
    "C": ["c"],
    "Kotlin": ["kotlin"],
    "Swift": ["swift"],
    "Dart": ["flutter"],
    "HTML": ["html"],
    "CSS": ["css"],
    "SCSS": ["scss"],
    "Handlebars": ["handlebars"],
    "Shell": ["bash", "shell"],
    "Jupyter Notebook": ["jupyter", "python"],
    "Solidity": ["solidity"],
}

_SKILL_DISPLAY = {
    "python": "Python", "django": "Django", "fastapi": "FastAPI", "flask": "Flask",
    "odoo": "Odoo", "erp": "ERP", "xml": "XML", "xml-rpc": "XML-RPC", "jsonrpc": "JSON-RPC",
    "javascript": "JavaScript", "typescript": "TypeScript", "node.js": "Node.js",
    "express": "Express", "react": "React", "react native": "React Native", "angular": "Angular",
    "vue": "Vue", "next.js": "Next.js", "svelte": "Svelte", "postgresql": "PostgreSQL", "mysql": "MySQL",
    "mongodb": "MongoDB", "sql": "SQL", "nosql": "NoSQL", "redis": "Redis", "sqlite": "SQLite",
    "rest api": "REST APIs", "rest apis": "REST APIs", "restful api": "RESTful APIs",
    "restful apis": "RESTful APIs", "rest-api": "REST APIs", "graphql": "GraphQL",
    "tensorflow": "TensorFlow", "pytorch": "PyTorch", "opencv": "OpenCV", "mediapipe": "MediaPipe",
    "scikit-learn": "scikit-learn", "llm": "LLMs", "rag": "RAG", "langchain": "LangChain",
    "openai": "OpenAI", "gemini": "Gemini", "lstm": "LSTM", "machine learning": "Machine Learning",
    "deep learning": "Deep Learning", "computer vision": "Computer Vision", "flutter": "Flutter",
    "android": "Android", "ios": "iOS", "docker": "Docker", "kubernetes": "Kubernetes",
    "aws": "AWS", "azure": "Azure", "gcp": "GCP", "terraform": "Terraform", "git": "Git",
    "github": "GitHub", "html": "HTML", "css": "CSS", "tailwind": "Tailwind", "bootstrap": "Bootstrap",
    "golang": "Go", "rust": "Rust", "java": "Java", "spring": "Spring", "spring boot": "Spring Boot",
    "c#": "C#", ".net": ".NET", "php": "PHP", "laravel": "Laravel", "chrome extension": "Chrome Extensions",
}

_LOW_SIGNAL_SKILLS = {"css", "html", "git", "github", "xml", "bootstrap", "figma", "handlebars"}

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have", "in", "into",
    "is", "it", "its", "of", "on", "or", "our", "that", "the", "their", "this", "to", "using",
    "we", "will", "with", "work", "working", "you", "your", "team", "experience", "skills",
    "developer", "engineer", "software", "solutions", "system", "systems", "development",
    "application", "applications", "build", "building", "design", "strong", "knowledge",
}

_JD_THEMES = [
    ("ERP customization and enterprise integrations", ("odoo", "erp", "qweb", "orm")),
    ("backend APIs and database performance", ("backend", "api", "apis", "rest", "restful", "fastapi", "django", "spring", "express", "microservice", "microservices")),
    ("AI/ML pipelines and intelligent automation", ("ai", "ml", "llm", "llms", "rag", "generative", "machine learning", "deep learning", "tensorflow", "pytorch", "computer vision")),
    ("full-stack web development", ("full stack", "full-stack", "frontend", "react", "next.js", "vue", "angular", "typescript", "javascript", "web")),
    ("cloud infrastructure, DevOps, and CI/CD", ("docker", "kubernetes", "aws", "azure", "gcp", "terraform", "devops", "ci/cd")),
    ("data pipelines and SQL/NoSQL optimization", ("postgresql", "sql", "mongodb", "database", "databases", "etl", "spark", "airflow", "data pipeline", "data pipelines")),
    ("mobile app development", ("flutter", "react native", "android", "ios", "kotlin", "swift")),
]

_HEADER_RE = re.compile(
    r"(?:\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+20\d{2}\b|"
    r"\b20\d{2}\s*[–-]\s*(?:20\d{2}|Present)\b|"
    r"\((?:Major|Mini)\s+Project\)|^(?:CGPA|Percentage):)",
    re.I,
)

_TRIVIAL_REPOS = {"python-basics", "intro-html", "github-slideshow", "learning-git", "hello-world"}


def http_json(url: str, headers: dict | None = None, timeout: int = 25):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def strip_html(s: str) -> str:
    import html
    s = re.sub(r"<(script|style).*?</\1>", " ", s or "", flags=re.S | re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def read_latex_group(src: str, idx: int) -> tuple[str, int] | None:
    """Read a balanced `{...}` group from `src` starting at or after `idx`."""
    n = len(src)
    while idx < n and src[idx] in " \t\r\n":
        idx += 1
    if idx >= n or src[idx] != "{":
        return None
    depth = 1
    start = idx + 1
    i = start
    while i < n and depth > 0:
        ch = src[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return src[start:i], i + 1
        i += 1
    return None


def read_latex_args(src: str, idx: int, count: int) -> tuple[list[str], int] | None:
    """Read `count` consecutive balanced `{...}` arguments starting at `idx`."""
    args: list[str] = []
    cur = idx
    for _ in range(count):
        grp = read_latex_group(src, cur)
        if not grp:
            return None
        args.append(grp[0])
        cur = grp[1]
    return args, cur


def _strip_latex_body(src: str) -> str:
    """Convert Overleaf/LaTeX macro markup inside document body into clean readable text."""
    out: list[str] = []
    i = 0
    n = len(src)
    multi_macros = {
        "href": 2,
        "resumeSubheading": 4,
        "resumeProjectHeading": 2,
        "resumeItem": 1,
        "resumeSubItem": 1,
        "section": 1,
        "subsection": 1,
        "textbf": 1,
        "textit": 1,
        "emph": 1,
        "underline": 1,
        "texttt": 1,
        "textrm": 1,
        "textsf": 1,
        "textsc": 1,
        "mbox": 1,
    }
    skip_one_arg = {
        "vspace", "hspace", "input", "usepackage", "documentclass",
        "begin", "end", "pagestyle", "geometry", "setlength", "addtolength",
    }

    while i < n:
        if src[i] == "\\":
            if i + 1 < n and src[i + 1] in "&%$_#{}~":
                sym = src[i + 1]
                out.append(" " if sym == "~" else sym)
                i += 2
                continue
            if i + 1 < n and src[i + 1] == "\\":
                j = i + 2
                if j < n and src[j] == "[":
                    end_br = src.find("]", j)
                    if end_br != -1 and end_br - j < 20:
                        j = end_br + 1
                out.append("\n")
                i = j
                continue
            m = re.match(r"\\([A-Za-z]+)\*?", src[i:])
            if m:
                cmd = m.group(1)
                after = i + len(m.group(0))
                opt_after = after
                if opt_after < n and src[opt_after] == "[":
                    end_opt = src.find("]", opt_after)
                    if end_opt != -1 and end_opt - opt_after < 60:
                        opt_after = end_opt + 1

                if cmd in multi_macros:
                    parsed = read_latex_args(src, opt_after, multi_macros[cmd])
                    if parsed:
                        raw_args, next_idx = parsed
                        args = [_strip_latex_body(a).strip() for a in raw_args]
                        if cmd == "href":
                            url, lbl = args[0], args[1]
                            if url.lower().startswith("mailto:"):
                                mail = url[7:].strip()
                                out.append(lbl if "@" in lbl else mail)
                            elif ("linkedin.com" in url.lower() or "github.com" in url.lower()) and "." not in lbl:
                                out.append(url)
                            else:
                                out.append(lbl or url)
                        elif cmd == "resumeSubheading":
                            title, dates, org, loc = args
                            left = " — ".join(p for p in (title, org) if p)
                            meta = " | ".join(p for p in (dates, loc) if p)
                            line = " | ".join(p for p in (left, meta) if p)
                            out.append(f"\n{line}\n")
                        elif cmd == "resumeProjectHeading":
                            title_tech, dates = args
                            line = " | ".join(p for p in (title_tech, dates) if p)
                            out.append(f"\n{line}\n")
                        elif cmd in ("resumeItem", "resumeSubItem"):
                            if args[0]:
                                out.append(f"\n• {args[0]}\n")
                        elif cmd == "section":
                            if args[0]:
                                out.append(f"\n\n{args[0].upper()}\n")
                        elif cmd == "subsection":
                            if args[0]:
                                out.append(f"\n{args[0]}\n")
                        else:
                            out.append(args[0])
                        i = next_idx
                        continue

                if cmd in skip_one_arg:
                    grp = read_latex_group(src, opt_after)
                    if grp:
                        i = grp[1]
                        continue
                if cmd == "item":
                    out.append("\n• ")
                    i = opt_after
                    continue
                if cmd in ("textbar", "vert"):
                    out.append(" | ")
                    i = after
                    continue
                i = after
                continue
        ch = src[i]
        if ch in "{}":
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def latex_to_plain_text(tex: str) -> str:
    """Strip Overleaf/LaTeX markup into clean plain text for ATS extraction and matching."""
    raw = (tex or "").replace("\r\n", "\n")
    no_comments = re.sub(r"(?<!\\)%[^\n]*", "", raw)
    m_doc = re.search(r"\\begin\{document\}(.*?)(?:\\end\{document\}|\Z)", no_comments, re.S)
    body = m_doc.group(1) if m_doc else no_comments
    if not m_doc:
        body = "\n".join(
            ln for ln in body.splitlines()
            if not re.match(
                r"^\s*\\(?:documentclass|usepackage|newcommand|renewcommand|pagestyle|setlength|addtolength|geometry|titleformat|pdfgentounicode)\b",
                ln,
            )
        )
    body = body.replace("$|$", " | ").replace("~", " ").replace("---", "–").replace("--", "–")
    plain = _strip_latex_body(body)
    cleaned_lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in plain.splitlines()]
    text = "\n".join(cleaned_lines)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def extract_resume_text(path_or_bytes, filename: str = "") -> str:
    ext = Path(filename or str(path_or_bytes)).suffix.lower()
    if ext in (".txt", ".md"):
        if isinstance(path_or_bytes, (bytes, bytearray)):
            return bytes(path_or_bytes).decode("utf-8", errors="replace")
        return Path(path_or_bytes).read_text(encoding="utf-8", errors="replace")
    if ext == ".tex":
        raw_tex = (
            bytes(path_or_bytes).decode("utf-8", errors="replace")
            if isinstance(path_or_bytes, (bytes, bytearray))
            else Path(path_or_bytes).read_text(encoding="utf-8", errors="replace")
        )
        return latex_to_plain_text(raw_tex)
    if ext == ".pdf":
        from pypdf import PdfReader
        import io
        src = io.BytesIO(path_or_bytes) if isinstance(path_or_bytes, (bytes, bytearray)) else str(path_or_bytes)
        return "\n".join((pg.extract_text() or "") for pg in PdfReader(src).pages)
    if ext == ".docx":
        import docx
        import io
        src = io.BytesIO(path_or_bytes) if isinstance(path_or_bytes, (bytes, bytearray)) else str(path_or_bytes)
        return "\n".join(par.text for par in docx.Document(src).paragraphs)
    raise ValueError("Resume must be .pdf, .docx, .tex, .txt, or .md")


def skill_pattern(skill: str):
    low = (skill or "").strip().lower()
    if low == "c":
        return re.compile(r"(?<![\w+#./])C(?![\w+#.])")
    if low == "go":
        return re.compile(r"(?<![\w+#.])Go(?![\w+#])")
    return re.compile(r"(?<![\w+#.])" + re.escape(skill) + r"(?![\w+#])", re.I)


def find_skills(text: str, extra_skills: list[str] | None = None) -> list[str]:
    vocab = sorted(set(SKILLS) | {s.strip().lower() for s in (extra_skills or []) if s and s.strip()})
    return [s for s in vocab if skill_pattern(s).search(text or "")]


def get_profile_skills(profile: UserProfile) -> list[str]:
    if not profile:
        return []
    resume_skills = _loads_list(getattr(profile, "resume_skills_json", "[]"))
    custom_skills = [s.strip().lower() for s in _loads_list(getattr(profile, "custom_skills_json", "[]")) if s and s.strip()]
    gh = _loads_dict(getattr(profile, "github_cache_json", "{}"))
    gh_skills = [sk for sk in (gh.get("skills") or []) if sk in SKILLS or sk in custom_skills]
    return sorted(set(resume_skills) | set(gh_skills) | set(custom_skills))


def _loads_list(raw: str) -> list:
    try:
        val = json.loads(raw or "[]")
        return val if isinstance(val, list) else []
    except Exception:
        return []


def _loads_dict(raw: str) -> dict:
    try:
        val = json.loads(raw or "{}")
        return val if isinstance(val, dict) else {}
    except Exception:
        return {}


def _parse_github_repos_html(gh_user: str, html_text: str) -> dict:
    import lxml.html as lh

    doc = lh.fromstring(html_text)
    projects = []
    skill_set = set()
    li_nodes = doc.xpath("//div[@id='user-repositories-list']//li") or doc.xpath("//li[.//a[contains(@itemprop,'codeRepository')]]")
    for li in li_nodes:
        links = [a for a in li.xpath(".//a") if "codeRepository" in (a.get("itemprop") or "")]
        if not links:
            continue
        name = (links[0].text_content() or "").strip()
        if not name or name.lower() == gh_user.lower() or name.lower() in _TRIVIAL_REPOS or name.startswith("skills-"):
            continue
        href = (links[0].get("href") or f"/{gh_user}/{name}").strip()
        descs = [p.text_content().strip() for p in li.xpath(".//p") if p.get("itemprop") == "description"]
        desc = descs[0] if descs else ""
        langs = [s.text_content().strip() for s in li.xpath(".//span") if s.get("itemprop") == "programmingLanguage"]
        lang = langs[0] if langs else ""
        topics = [a.text_content().strip() for a in li.xpath(".//a") if "topic-tag" in (a.get("class") or "")]
        stars_txt = "".join(a.text_content().strip() for a in li.xpath(".//a[contains(@href,'/stargazers')]"))
        stars = int(re.sub(r"[^\d]", "", stars_txt) or 0)

        text_blob = f"{name} {desc} {lang} {' '.join(topics)}"
        repo_skills = set(find_skills(text_blob))
        if lang:
            repo_skills.update(_LANG_SKILL_MAP.get(lang, []))
        if not repo_skills and not desc and not lang:
            continue
        projects.append({
            "name": name,
            "url": f"https://github.com{href}" if href.startswith("/") else href,
            "description": desc,
            "skills": sorted(repo_skills),
            "languages": [lang] if lang else [],
            "stars": stars,
        })
        skill_set.update(repo_skills)
        if len(projects) >= 20:
            break

    return {
        "username": gh_user,
        "synced_at": datetime.now().isoformat(timespec="seconds"),
        "skills": sorted(skill_set),
        "projects": projects,
    }


def _sync_github_html(gh_user: str) -> dict:
    url = f"https://github.com/{urllib.parse.quote(gh_user)}?tab=repositories"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; PingHR/2.0)"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw_html = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as he:
        if he.code == 404:
            raise ValueError(f"GitHub user '{gh_user}' not found.")
        raise
    return _parse_github_repos_html(gh_user, raw_html)


def sync_github_profile(github_user: str) -> dict:
    gh_user = (github_user or "").strip().lstrip("@")
    if not gh_user:
        return {"username": "", "synced_at": "", "skills": [], "projects": []}

    gh_token = os.environ.get("GITHUB_TOKEN", "").strip()
    api_headers = {"Authorization": f"Bearer {gh_token}"} if gh_token else {}
    try:
        repos = http_json(
            f"https://api.github.com/users/{urllib.parse.quote(gh_user)}/repos?per_page=100&sort=updated",
            headers=api_headers,
            timeout=15,
        )
    except urllib.error.HTTPError as he:
        if he.code == 404:
            raise ValueError(f"GitHub user '{gh_user}' not found.")
        # Rate-limited on shared cloud IP (e.g. Render 403): fall back to public GitHub HTML
        return _sync_github_html(gh_user)
    except Exception:
        return _sync_github_html(gh_user)

    non_forks = [r for r in repos if not r.get("fork")]
    forks = [r for r in repos if r.get("fork") and r.get("stargazers_count", 0) >= 0]
    selected = non_forks if len(non_forks) >= 5 else (non_forks + forks[:5])

    projects = []
    skill_set = set()

    def _inspect_repo(r):
        name = r.get("name") or ""
        if name.lower() == gh_user.lower() or name.lower() in _TRIVIAL_REPOS or name.startswith("skills-"):
            return None
        desc = r.get("description") or ""
        primary_lang = r.get("language") or ""
        langs = {primary_lang: 1} if primary_lang else {}
        files = []
        # Only make per-repo API fan-out calls when authenticated with GITHUB_TOKEN
        # so unauthenticated servers never exhaust GitHub's 60 req/hr IP quota.
        if gh_token:
            try:
                langs = http_json(f"https://api.github.com/repos/{urllib.parse.quote(gh_user)}/{urllib.parse.quote(name)}/languages", headers=api_headers, timeout=10)
            except Exception:
                pass
            try:
                items = http_json(f"https://api.github.com/repos/{urllib.parse.quote(gh_user)}/{urllib.parse.quote(name)}/contents", headers=api_headers, timeout=10)
                if isinstance(items, list):
                    files = [c.get("name", "") for c in items]
            except Exception:
                pass
        text_blob = f"{name} {desc} {primary_lang} {' '.join(files)} {' '.join(r.get('topics') or [])}"
        repo_skills = set(find_skills(text_blob))
        for lang in langs:
            repo_skills.update(_LANG_SKILL_MAP.get(lang, []))
        if "package.json" in files:
            repo_skills.add("node.js")
        if "Dockerfile" in files or "docker-compose.yml" in files:
            repo_skills.add("docker")
        if "go.mod" in files:
            repo_skills.add("golang")
        if "Cargo.toml" in files:
            repo_skills.add("rust")
        if "requirements.txt" in files or "pyproject.toml" in files:
            repo_skills.add("python")
        if "manifest.json" in files and "content.js" in files:
            repo_skills.update(["chrome extension", "javascript"])
        if not repo_skills and not desc and not primary_lang:
            return None
        return {
            "name": name,
            "url": r.get("html_url", f"https://github.com/{gh_user}/{name}"),
            "description": desc,
            "skills": sorted(repo_skills),
            "languages": list(langs.keys()),
            "stars": r.get("stargazers_count", 0),
        }

    if gh_token:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for item in pool.map(_inspect_repo, selected[:20]):
                if item:
                    projects.append(item)
                    skill_set.update(item["skills"])
    else:
        for r in selected[:20]:
            item = _inspect_repo(r)
            if item:
                projects.append(item)
                skill_set.update(item["skills"])

    return {
        "username": gh_user,
        "synced_at": datetime.now().isoformat(timespec="seconds"),
        "skills": sorted(skill_set),
        "projects": projects,
    }


def extract_experience(job: dict) -> tuple[int, str]:
    title = (job.get("title") or "").lower()
    desc = re.sub(r"^.*?Company Profile\s+", "", job.get("description") or "", flags=re.S).lower()
    text = f"{title} {desc[:1200]}"
    min_yrs = None
    for m in re.finditer(r"\b(\d{1,2})\s*(?:\+|-\s*\d{1,2}|to\s*\d{1,2})?\s*(?:years?|yrs?)\b", text):
        y = int(m.group(1))
        if y <= 20:
            min_yrs = y if min_yrs is None else min(min_yrs, y)
    if re.search(r"\b(fresher|freshers|intern|internship|trainee|entry[- ]level|graduate)\b", title):
        return 0, "Fresher / Intern"
    is_dual_title = bool(re.search(r"\b(software engineer|developer|programmer|engineer)\s*/\s*(?:senior|sr\.?)", title))
    if re.search(r"\b(senior|sr\.?|sênior|lead|principal|architect|staff|manager)\b", title):
        if (is_dual_title and (min_yrs is None or min_yrs <= 3)) or (
            min_yrs is not None and min_yrs <= 3 and not re.search(r"\b(principal|architect|staff|director|manager)\b", title)
        ):
            yrs = min_yrs if min_yrs is not None else 2
            return yrs, f"{yrs}+ yrs (Early/Mid)"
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


_NON_TECH_TITLE_RE = re.compile(
    r"\b(account executive|sales executive|sales representative|sdr|bdr|"
    r"business development|people partner|hr partner|human resources|recruiter|"
    r"talent acquisition|dental|dentist|doctor|physician|nurse|pharmacist|"
    r"accountant|bookkeeper|attorney|counsel|legal|paralegal|copywriter|"
    r"content creator|digital marketing|social media|telecaller|counsellor)\b",
    re.I,
)

_US_ONLY_RE = re.compile(
    r"\b(us[- ]only|u\.s\. only|united states only|us work authorization required|"
    r"authorized to work in the (?:u\.?s\.?|united states)|no visa sponsorship|"
    r"us citizen(?:ship)? required)\b",
    re.I,
)

_NON_ENGLISH_OR_COUNTRY_LOCK_RE = re.compile(
    r"(?:\(\s*(?:m/w/d|w/m/d|m/f/d|f/m/d|h/f|d/f/m|all genders)\s*\)|"
    r"\(\s*(?:brazil|argentina|colombia|mexico|chile|peru|latam|poland|romania|"
    r"spain|portugal|france|italy|germany|austria|switzerland|netherlands)\s*\))",
    re.I,
)

REGION_DEFS = {
    "kochi": {"label": "Kochi (Infopark)", "keywords": ["kochi", "infopark", "ernakulam", "kakkanad"], "sources": ["infopark", "company_careers", "linkedin", "jsearch", "jooble"]},
    "trivandrum": {"label": "Trivandrum (Technopark)", "keywords": ["trivandrum", "thiruvananthapuram", "technopark"], "sources": ["technopark", "company_careers", "linkedin", "jsearch", "jooble"]},
    "kozhikode": {"label": "Kozhikode (CyberPark)", "keywords": ["kozhikode", "calicut", "cyberpark"], "sources": ["cyberpark", "company_careers", "linkedin", "jsearch", "jooble"]},
    "bengaluru": {"label": "Bengaluru", "keywords": ["bengaluru", "bangalore"], "sources": ["linkedin", "company_careers", "adzuna", "jsearch", "jooble", "workday", "smartrecruiters", "greenhouse", "lever", "ashby", "arbeitnow", "remotive"], "adzuna_where": "Bengaluru"},
    "chennai": {"label": "Chennai", "keywords": ["chennai"], "sources": ["linkedin", "company_careers", "adzuna", "jsearch", "jooble", "workday", "smartrecruiters", "greenhouse", "arbeitnow", "remotive"], "adzuna_where": "Chennai"},
    "hyderabad": {"label": "Hyderabad", "keywords": ["hyderabad"], "sources": ["linkedin", "company_careers", "adzuna", "jsearch", "jooble", "workday", "smartrecruiters", "greenhouse", "arbeitnow", "remotive"], "adzuna_where": "Hyderabad"},
    "pune_mumbai_ncr": {"label": "Pune / Mumbai / Delhi", "keywords": ["pune", "mumbai", "delhi", "ncr", "noida", "gurgaon", "gurugram"], "sources": ["linkedin", "company_careers", "adzuna", "jsearch", "jooble", "workday", "smartrecruiters", "greenhouse", "arbeitnow", "remotive"]},
    "uae_gulf": {"label": "UAE / Saudi / Gulf", "keywords": ["uae", "dubai", "emirates", "abu dhabi", "sharjah", "saudi", "riyadh", "qatar", "oman"], "sources": ["linkedin", "company_careers", "jsearch", "jooble", "workday", "smartrecruiters", "jobicy", "remotive", "remoteok", "himalayas"]},
    "europe_uk": {"label": "Europe / UK", "keywords": ["switzerland", "germany", "united kingdom", "uk", "london", "netherlands", "belgium", "france", "europe"], "sources": ["linkedin", "arbeitnow", "jsearch", "jooble", "workday", "smartrecruiters", "greenhouse", "lever", "jobicy", "remotive", "weworkremotely", "himalayas"]},
    "north_america": {"label": "USA / Canada", "keywords": ["united states", "usa", "canada", "north america"], "sources": ["linkedin", "jsearch", "jooble", "workday", "smartrecruiters", "greenhouse", "lever", "ashby", "remotive", "remoteok", "jobicy", "weworkremotely", "himalayas", "workingnomads", "hn_hiring"]},
    "apac": {"label": "Singapore / Australia", "keywords": ["singapore", "australia", "apac"], "sources": ["linkedin", "jsearch", "jooble", "workday", "smartrecruiters", "greenhouse", "remotive", "remoteok", "jobicy", "himalayas"]},
    "remote": {"label": "Remote / Worldwide", "keywords": ["remote", "worldwide", "anywhere", "homeoffice", "global", "work from home"], "sources": ["linkedin", "company_careers", "remotive", "remoteok", "arbeitnow", "jobicy", "weworkremotely", "himalayas", "workingnomads", "hn_hiring", "greenhouse", "lever", "ashby", "workday", "smartrecruiters", "jsearch", "jooble"]},
}

_INDIA_REGION_KEYS = {"kochi", "trivandrum", "kozhikode", "bengaluru", "chennai", "hyderabad", "pune_mumbai_ncr"}
_REMOTE_SIGNAL_RE = re.compile(r"\b(remote|worldwide|anywhere|homeoffice|global|work from home|distributed|emea|apac)\b", re.I)
_GLOBAL_REMOTE_RE = re.compile(r"\b(anywhere|worldwide|global|international|india|apac|asia)\b", re.I)
_NA_LOCK_RE = re.compile(
    r"\b(us|usa|u\.s\.|united states|canada|north america|americas|latam|latin america|"
    r"brazil|mexico|colombia|argentina|chile|peru|"
    r"california|new york|san francisco|seattle|austin|boston|chicago|florida|texas|hybrid)\b|"
    r"\b(?:EST|PST|CST|MST|EDT|PDT|CDT|MDT)\b",
    re.I,
)
_EU_LOCK_RE = re.compile(
    r"\b(uk|united kingdom|england|london|ireland|dublin|germany|berlin|munich|"
    r"france|paris|netherlands|amsterdam|utrecht|spain|madrid|barcelona|"
    r"italy|poland|croatia|romania|portugal|switzerland|zurich|zürich|geneva|"
    r"austria|belgium|sweden|norway|denmark|finland|czech|europe|eu only|uk only|"
    r"ghana|nigeria|kenya|south africa|africa|bangladesh|vietnam|thailand|"
    r"philippines|indonesia|malaysia|hong kong|china|japan|korea|taiwan)\b",
    re.I,
)
_APAC_LOCK_RE = re.compile(r"\b(australia only|anz only|japan only|china only|korea only)\b", re.I)
_PORTUGUESE_ONLY_RE = re.compile(r"\b(contratação|vaga|desenvolvedor|estágio|remoto|requisitos técnicos|conhecimentos esperados)\b", re.I)
_TITLE_COUNTRY_LOCK_RE = re.compile(
    r"\(\s*(?:usa|u\.s\.|us|canada|uk|europe|emea|latam|brazil|mexico|argentina|china|vietnam|thailand|philippines|ghana|germany|france|netherlands|poland)\s*\)|"
    r"\b(?:brazil|mexico|latin america only|us only|u\.s\. only|europe timezone|eu timezone)\b",
    re.I,
)


def matches_target_regions(
    location: str,
    description: str = "",
    title: str = "",
    regions: list[str] | None = None,
    source: str = "",
) -> bool:
    """Verify a job actually matches the user's selected target regions (rejecting US/EU-locked roles under 'remote')."""
    sel = {r for r in (regions or []) if r in REGION_DEFS}
    if not sel:
        return True
    src = (source or "").strip().lower()
    if src == "infopark" and "kochi" in sel:
        return True
    if src == "technopark" and "trivandrum" in sel:
        return True
    if src == "cyberpark" and "kozhikode" in sel:
        return True

    loc_low = (location or "").lower()
    for reg in sel:
        if reg == "remote":
            continue
        if any(re.search(r"(?<![a-z])" + re.escape(kw) + r"(?![a-z])", loc_low) for kw in REGION_DEFS[reg]["keywords"]):
            return True

    if sel & _INDIA_REGION_KEYS:
        if re.search(r"\bindia\b", loc_low) and not re.search(r"\bindiana(?:polis)?\b", loc_low):
            return True
    if "uae_gulf" in sel and re.search(r"\b(uae|dubai|emirates|abu dhabi|sharjah|saudi|riyadh|qatar|doha|oman|muscat|bahrain|kuwait|gcc)\b", loc_low):
        return True

    if "remote" not in sel:
        return False

    loc_title = f"{location or ''} {title or ''}"
    if not _REMOTE_SIGNAL_RE.search(loc_title):
        return False

    desc_head = (description or "")[:600]
    if "north_america" not in sel:
        if _US_ONLY_RE.search(f"{loc_title} {(description or '')[:1500]}"):
            return False
        if re.search(r"\b(work[- ]from[- ]office|onsite)\s*(?:in|\()\s*(?:nyc|sf|seattle|austin|boston|chicago|california|texas|new york|us|usa)", f"{loc_title} {desc_head}", re.I):
            return False
    if "remote" in sel and not ("europe_uk" in sel or "north_america" in sel):
        if _TITLE_COUNTRY_LOCK_RE.search(loc_title):
            return False
        if _PORTUGUESE_ONLY_RE.search(f"{title or ''} {desc_head}"):
            return False

    has_global = bool(_GLOBAL_REMOTE_RE.search(loc_low))
    if "north_america" not in sel:
        if not has_global and _NA_LOCK_RE.search(loc_title):
            return False
    if "europe_uk" not in sel and not has_global and _EU_LOCK_RE.search(loc_title):
        return False
    if "apac" not in sel and _APAC_LOCK_RE.search(loc_title):
        return False
    return True


def score_job(job: dict, skills: list[str], titles: list[str], exclude: list[str], locations: list[str], max_exp: int = 3):
    title = (job.get("title") or "").lower()
    text = f"{job.get('title', '')} {job.get('description', '')}"
    if any(x.lower() in title for x in exclude if x):
        return None, [], ""
    if _NON_TECH_TITLE_RE.search(title):
        return None, [], ""
    if _NON_ENGLISH_OR_COUNTRY_LOCK_RE.search(title):
        return None, [], ""
    loc = (job.get("location") or "").lower()
    if locations and loc and not any(l.lower() in loc for l in locations if l):
        return None, [], ""
    wants_us = any(k in (l or "").lower() for l in (locations or []) for k in ("usa", "united states", "north america"))
    if not wants_us and _US_ONLY_RE.search(text):
        return None, [], ""
    matched = [s for s in skills if skill_pattern(s).search(text)]
    skill_part = min(1.0, len(matched) / max(1, min(len(skills), 8)))
    title_hits = False
    for t in titles:
        tl = (t or "").strip().lower()
        if not tl:
            continue
        if tl in title or (tl == "software engineer" and "software developer" in title) or (tl == "software developer" and "software engineer" in title):
            title_hits = True
            break
    title_part = 1.0 if title_hits else 0.0
    exp_yrs, exp_label = extract_experience(job)
    score = 100 * (0.65 * skill_part + 0.35 * title_part)
    if exp_yrs <= 2:
        score = min(100.0, score + 8.0)
    elif exp_yrs > max_exp:
        score = max(0.0, score - (40.0 if max_exp <= 3 else 25.0))
    return round(score, 1), matched, exp_label


def _jd_clean_text(job: dict) -> str:
    desc = re.sub(r"^.*?Company Profile\s+", "", job.get("description") or "", flags=re.S)
    return f"{job.get('title', '')} {desc}"


def _fmt_skill(sk: str) -> str:
    low = (sk or "").strip().lower()
    return _SKILL_DISPLAY.get(low, sk)


def _prioritize_skills(matched: list[str], job: dict) -> list[str]:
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


def _jd_focus_summary(jd_text: str) -> list[str]:
    low = jd_text.lower()
    themes = []
    for label, keywords in _JD_THEMES:
        hits = sum(1 for kw in keywords if re.search(r"(?<![\w+#.])" + re.escape(kw) + r"(?![\w+#])", low))
        if hits:
            themes.append((hits, label))
    themes.sort(reverse=True)
    return [label for _, label in themes[:2]]


def _extract_resume_bullets(resume_text: str) -> list[str]:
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


def _relevant_resume_bullets(resume_text: str, jd_text: str, matched_skills: list[str], limit: int = 3) -> list[str]:
    bullets = _extract_resume_bullets(resume_text)
    if not bullets:
        return []
    jd_tokens = {w for w in re.findall(r"[a-z0-9+#.]{2,}", jd_text.lower()) if w not in _STOPWORDS}
    scored = []
    for idx, b in enumerate(bullets):
        b_tokens = {w for w in re.findall(r"[a-z0-9+#.]{2,}", b.lower()) if w not in _STOPWORDS}
        skill_hits = sum(3 for s in matched_skills if skill_pattern(s).search(b))
        word_hits = len(b_tokens & jd_tokens)
        score = skill_hits + word_hits
        if score > 0:
            scored.append((score, -idx, b))
    scored.sort(reverse=True)
    return [b for _, _, b in scored[:limit]]


def _relevant_github_projects(github_profile: dict | None, jd_text: str, matched_skills: set[str], limit: int = 2) -> list[dict]:
    projects = [
        p for p in ((github_profile or {}).get("projects") or [])
        if p.get("name", "").lower() not in _TRIVIAL_REPOS
    ]
    if not projects:
        return []
    jd_low = jd_text.lower()
    scored = []
    for idx, proj in enumerate(projects):
        p_skills = proj.get("skills") or []
        hits = sum(3 for s in p_skills if s in matched_skills or skill_pattern(s).search(jd_low))
        if hits > 0:
            scored.append((hits, -idx, proj))
    scored.sort(reverse=True)
    return [p for _, _, p in scored[:limit]]


def _build_fit_reason(themes: list[str], ranked_skills: list[str], exp_label: str, gh_projects: list[dict]) -> str:
    parts = []
    if ranked_skills:
        parts.append(f"Skills: {', '.join(ranked_skills[:5])}")
    if themes:
        parts.append(f"Focus: {themes[0]}")
    if gh_projects:
        parts.append(f"GitHub: {', '.join(p['name'] for p in gh_projects[:2])}")
    if exp_label and exp_label != "Unspecified":
        parts.append(f"Level: {exp_label}")
    return " | ".join(parts)


def _trim_bullet(text: str, limit: int = 170) -> str:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if len(clean) > limit:
        cut = clean[:limit].rsplit(" ", 1)[0].strip()
        clean = cut if len(cut) >= 40 else clean[:limit].strip()
    clean = clean.rstrip(" ,;:-")
    if clean and clean[-1] not in ".!?":
        clean += "."
    return clean


def _availability_note(profile: UserProfile, job: dict) -> tuple[str, str, str]:
    custom = (profile.availability_note or "").strip()
    loc = (profile.location or "").strip()
    if custom:
        if re.match(r"^(available|immediately\b|ready\b|open\b)", custom, re.I):
            custom = f"I am {custom[0].lower()}{custom[1:]}"
        elif custom[0].islower():
            custom = f"{custom[0].upper()}{custom[1:]}"
        if custom[-1] not in ".!?":
            custom += "."
        return "Dear Hiring Team", custom, "Best regards"
    if loc:
        return (
            "Dear Hiring Team",
            f"I am currently based in {loc}, available to join promptly, and open to on-site, hybrid, or remote collaboration.",
            "Best regards",
        )
    return (
        "Dear Hiring Team",
        "I am available to join promptly and open to remote, hybrid, or on-site opportunities.",
        "Best regards",
    )


def _build_subject(profile: UserProfile, job: dict, ranked_skills: list[str], gh_projects: list[dict], rng: random.Random, slot=None) -> str:
    name = (profile.full_name or "Applicant").strip()
    title = (job.get("title") or "Software Role").strip()
    company = (job.get("company") or "").strip()
    comp_low = company.lower()
    strong_skills = [
        s for s in ranked_skills
        if s.lower() not in _LOW_SIGNAL_SKILLS and s.lower() != comp_low and len(s) > 1
    ]
    subj_skills = strong_skills or [s for s in ranked_skills if s.lower() != comp_low]
    top2 = " & ".join(subj_skills[:2]) if subj_skills else "Software Engineering"
    top3 = ", ".join(subj_skills[:3]) if subj_skills else "Engineering"
    proj_name = gh_projects[0]["name"].replace("-", " ") if gh_projects else ""

    patterns = [
        f"Application for {title} — {name} ({top2})",
        f"{name} | {title}" + (f" at {company}" if company else ""),
        f"{top2} Candidate for {title} — {name}",
        f"{title} Role" + (f" at {company}" if company else "") + f" — {name}",
        f"{title} Applicant ({top3}) — {name}",
    ]
    if proj_name:
        patterns.append(f"{name} — {title} ({proj_name})")
    if slot is not None:
        return patterns[slot % len(patterns)]
    return rng.choice(patterns)


def _template_letter(profile: UserProfile, job: dict, matched: list[str], github_profile: dict | None, variation_seed=None):
    rng = random.Random(variation_seed if variation_seed is not None else time.time_ns())
    ranked = _prioritize_skills(matched, job)
    user_all_skills = [_fmt_skill(s) for s in get_profile_skills(profile)[:5]]
    skills_str = ", ".join(ranked[:5]) if ranked else (", ".join(user_all_skills) or "software development")
    top_pair = " & ".join(ranked[:2]) if ranked else (user_all_skills[0] if user_all_skills else "Software Engineering")

    jd_text = _jd_clean_text(job)
    themes = _jd_focus_summary(jd_text)
    highlights = _relevant_resume_bullets(profile.resume_text or "", jd_text, [m for m in matched if m], limit=3)
    gh_projects = _relevant_github_projects(github_profile, jd_text, set(m for m in matched if m), limit=2)

    default_greeting, availability_line, default_signoff = _availability_note(profile, job)
    co = job.get("company") or "your team"
    title = job.get("title") or "this role"
    greeting = rng.choice([
        f"{default_greeting} at {co},",
        f"Hi {co} Hiring Team,",
        f"Hello {co} Recruitment Team,",
    ])
    signoff = rng.choice([default_signoff, "Warm regards", "Kind regards", "Sincerely"])

    theme_main = themes[0] if themes else "delivering reliable software systems"
    theme_pair = f"{themes[0]} and {themes[1]}" if len(themes) >= 2 else theme_main

    picked_highlights = highlights[:2]
    proj_lines = []
    for gp in gh_projects:
        desc_part = f": {gp['description']}" if gp.get("description") else f" ({', '.join(gp.get('skills', [])[:3])})"
        proj_lines.append(f"{gp['name']}{desc_part} ({gp['url']})")

    headline = (profile.headline or "Software Engineer").strip()
    summary = (profile.summary or f"I am a {headline} experienced with {skills_str}.").strip()
    lead_proj = proj_lines[0] if proj_lines else f"my recent work with {skills_str}"

    ctas = [
        f"Resume attached — open to a quick 10-minute chat this week?",
        f"My resume is attached; happy to walk through my code and background anytime.",
        f"Resume attached — would love to connect if the {title} role is still open.",
    ]
    cta = rng.choice(ctas)
    archetype = (variation_seed % 4) if isinstance(variation_seed, int) else rng.randrange(4)
    short_highlights = [_trim_bullet(h, 170) for h in picked_highlights[:2] if (h or "").strip()]

    if archetype == 0:
        bullets = [f"- {h}" for h in short_highlights] + ([f"- GitHub: {proj_lines[0]}"] if proj_lines else [])
        bullets_txt = "\n".join(bullets)
        body_core = (
            f"Reaching out about the {title} role at {co}. I build production systems with {skills_str} ({theme_pair}).\n\n"
            + (f"{bullets_txt}\n\n" if bullets_txt else f"{summary[:180]}\n\n")
            + f"{availability_line} {cta}"
        )
    elif archetype == 1:
        p2 = (
            f"Recent work: {short_highlights[0]}."
            if short_highlights else f"Focused recently on {theme_main}."
        ) + (f" Repo: {lead_proj}." if proj_lines else "")
        body_core = (
            f"I'm a {headline} working with {skills_str} and interested in {title} at {co}.\n\n"
            f"{p2.strip()}\n\n{availability_line} {cta}"
        )
    elif archetype == 2:
        numbered = "\n".join(f"{i + 1}. {item}" for i, item in enumerate(short_highlights + ([f"Code: {proj_lines[0]}"] if proj_lines else [])))
        body_core = (
            f"Saw {co} is hiring for {title} — my background in {top_pair} fits {theme_main}:\n\n"
            + (f"{numbered}\n\n" if numbered else f"{summary[:180]}\n\n")
            + f"{availability_line} {cta}"
        )
    else:
        proof = short_highlights[0] if short_highlights else summary[:180]
        proj_ref = f" ({gh_projects[0]['url']})" if gh_projects else ""
        body_core = (
            f"Applying for {title} at {co} — hands-on with {skills_str} for {theme_main}.\n\n"
            f"Highlight: {proof}{proj_ref}\n\n{availability_line} {cta}"
        )

    links_list = _loads_list(profile.links_json)
    links = "\n".join(str(x) for x in links_list if x)
    sig_parts = [signoff + ",", profile.full_name or "Applicant"]
    if profile.phone:
        sig_parts.append(profile.phone)
    if profile.contact_email:
        sig_parts.append(profile.contact_email)
    if links:
        sig_parts.append(links)

    letter = f"{greeting}\n\n{body_core}\n\n" + "\n".join(sig_parts) + "\n"
    slot = variation_seed if isinstance(variation_seed, int) else None
    subject = _build_subject(profile, job, ranked, gh_projects, rng, slot=slot)
    fit_reason = _build_fit_reason(themes, ranked, job.get("exp_label", ""), gh_projects)
    return letter, subject, fit_reason


def _normalize_letter_formatting(profile: UserProfile, letter: str) -> str:
    txt = (letter or "").replace("\r\n", "\n").strip()
    m_greet = re.match(r"^((?:Dear|Hi|Hello)\s+[^,\n]{2,60},)\s+([^\n].+)$", txt, re.S)
    if m_greet:
        g, rest = m_greet.group(1), m_greet.group(2).strip()
        if rest and rest[0].islower():
            rest = rest[0].upper() + rest[1:]
        txt = f"{g}\n\n{rest}"
    name = (profile.full_name or "").strip()
    email_addr = (profile.contact_email or "").strip()
    if name and name.lower() not in txt[-220:].lower():
        txt += f"\n\nBest regards,\n{name}"
        if email_addr:
            txt += f"\n{email_addr}"
    return txt.strip() + "\n"


def _ai_prompt(profile: UserProfile, job: dict, github_profile: dict | None) -> str:
    gh_summary = "\n".join(
        f"- {p['name']} ({p['url']}): {', '.join(p.get('skills', []))} | {p.get('description', '')}"
        for p in ((github_profile or {}).get("projects") or [])[:10]
    )
    _, avail_note, _ = _availability_note(profile, job)
    return (
        f"You are helping {profile.full_name or 'the candidate'} apply for '{job.get('title', '')}' at {job.get('company', '')} ({job.get('location') or 'Global'}).\n"
        f"Candidate headline: {profile.headline or 'Software Engineer'}\n"
        f"Availability: {avail_note}\n"
        f"STRICT RULES:\n"
        f"1. Keep cover_letter crisp and direct (75-115 words max): 1-sentence hook, 2 short proof bullets or a 2-sentence highlight matching the JD, and a 1-line CTA + sign-off. Avoid generic filler like 'I am writing to express my strong interest'.\n"
        f"2. Format cover_letter with clean double-newline (\\n\\n) paragraph breaks.\n"
        f"3. Cite ONLY real experience, skills, and GitHub repos from RESUME and GITHUB REPOS below. Never invent skills.\n"
        f"Return STRICT JSON with keys: subject (<=70 chars), fit_reason (<=20 words), cover_letter (75-115 words plain text).\n\n"
        f"RESUME:\n{(profile.resume_text or profile.summary or '')[:4500]}\n\n"
        f"GITHUB REPOS:\n{gh_summary[:2500]}\n\n"
        f"JOB:\n{(job.get('description') or '')[:3500]}"
    )


def _call_gemini(profile: UserProfile, api_key: str, job: dict, github_profile: dict | None):
    if not api_key:
        return None
    primary = profile.gemini_model or "gemini-flash-lite-latest"
    models = list(dict.fromkeys([primary, "gemini-flash-lite-latest", "gemini-flash-latest"]))
    body = json.dumps({
        "contents": [{"parts": [{"text": _ai_prompt(profile, job, github_profile)}]}],
        "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 700, "temperature": 0.9},
    }).encode("utf-8")
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(api_key)}"
        req = urllib.request.Request(url, data=body, method="POST", headers={"content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw_txt = json.loads(r.read().decode("utf-8"))["candidates"][0]["content"]["parts"][0]["text"].strip()
                m = re.search(r"\{.*\}", raw_txt, re.S)
                parsed = json.loads(m.group(0) if m else raw_txt)
                letter = (parsed.get("cover_letter") or "").strip()
                if letter:
                    return (
                        _normalize_letter_formatting(profile, letter),
                        (parsed.get("subject") or "").strip(),
                        (parsed.get("fit_reason") or "").strip(),
                    )
        except Exception:
            continue
    return None


def _call_claude(profile: UserProfile, api_key: str, job: dict, github_profile: dict | None):
    if not api_key:
        return None
    body = json.dumps({
        "model": profile.claude_model or "claude-sonnet-5-5",
        "max_tokens": 700,
        "temperature": 0.9,
        "messages": [{"role": "user", "content": _ai_prompt(profile, job, github_profile)}],
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=body,
        method="POST",
        headers={"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            raw_txt = json.loads(r.read().decode("utf-8"))["content"][0]["text"].strip()
            m = re.search(r"\{.*\}", raw_txt, re.S)
            if m:
                parsed = json.loads(m.group(0))
                letter = (parsed.get("cover_letter") or "").strip()
                if letter:
                    return (
                        _normalize_letter_formatting(profile, letter),
                        (parsed.get("subject") or "").strip(),
                        (parsed.get("fit_reason") or "").strip(),
                    )
    except Exception:
        return None
    return None


def generate_cover_letter(
    profile: UserProfile,
    secrets_dict: dict,
    job: dict,
    matched: list[str],
    github_profile: dict | None = None,
    sent_hashes: set[str] | None = None,
    fresh: bool = False,
    variation_seed=None,
    use_ai: bool = True,
) -> tuple[str, str, str]:
    provider = (profile.ai_provider or "auto").lower()
    res = None
    if use_ai and provider in ("gemini", "auto"):
        res = _call_gemini(profile, secrets_dict.get("gemini_api_key", ""), job, github_profile)
    if use_ai and res is None and provider in ("claude", "auto"):
        res = _call_claude(profile, secrets_dict.get("anthropic_api_key", ""), job, github_profile)

    if res is not None:
        letter, subject, fit_reason = res
    else:
        base_seed = variation_seed if variation_seed is not None else time.time_ns()
        letter, subject, fit_reason = _template_letter(profile, job, matched, github_profile, variation_seed=base_seed)
        if fresh and sent_hashes:
            for attempt in range(1, 10):
                h_body = hashlib.sha256(re.sub(r"\s+", " ", letter.strip().lower()).encode("utf-8")).hexdigest()[:20]
                h_subj = hashlib.sha256((subject or "").strip().lower().encode("utf-8")).hexdigest()[:16]
                if h_body not in sent_hashes and h_subj not in sent_hashes:
                    break
                letter, subject, fit_reason = _template_letter(
                    profile, job, matched, github_profile, variation_seed=base_seed + attempt * 7
                )

    if not subject:
        subject = _build_subject(profile, job, _prioritize_skills(matched, job), [], random.Random(time.time_ns()))
    return letter, subject, fit_reason
