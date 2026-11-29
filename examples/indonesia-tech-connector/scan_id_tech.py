"""Optional Indonesia public-portal connector for the job-search agent plugin.

Zero external dependencies (Python 3.10+ standard library only).
Fetches active listings from public Kalibrr, Dealls, and Jobstreet Indonesia
search endpoints using the search criteria defined in data/profile.json, and
writes normalized candidate jobs to --out so scripts/store.py --ingest (or
store.py's optional_connector_cmd runner) can merge and score them safely.
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import logging
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
}

COMMON_TECH_SKILLS_RE = re.compile(
    r"\b(?:Python|JavaScript|TypeScript|React(?:\.js)?|Next\.js|Node\.js|Vue|Angular|"
    r"Java|Kotlin|Go|Golang|C#|ASP\.NET|\.NET|PHP|Laravel|SQL|MySQL|PostgreSQL|"
    r"Docker|Kubernetes|Linux|Git|AWS|GCP|Azure|Excel|Power BI|Tableau|Figma)\b",
    re.I,
)

WIB = timezone(timedelta(hours=7))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("jobsearch.connector.id")


@dataclass(frozen=True)
class ConnectorContext:
    profile: dict[str, Any]
    cutoff_start: str
    cutoff_end: str
    queries: tuple[str, ...]
    preferred_locations: tuple[str, ...]
    excluded_locations: tuple[str, ...]
    allow_remote: bool
    exclude_title_keywords: tuple[str, ...]
    max_experience_years: int | None
    competencies: tuple[str, ...]


def fetch_json(url: str, timeout: int = 12) -> dict[str, Any]:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "ignore"))


def fetch_text(url: str, timeout: int = 12) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "ignore")


def build_queries(profile: dict[str, Any], max_queries: int = 12) -> tuple[str, ...]:
    search = profile.get("search") or {}
    raw_roles = list(search.get("target_roles") or []) + list(search.get("backup_roles") or [])
    seen_low: set[str] = set()
    queries: list[str] = []
    for role in raw_roles:
        cleaned = str(role).strip()
        if cleaned and cleaned.lower() not in seen_low:
            seen_low.add(cleaned.lower())
            queries.append(cleaned)
        if len(queries) >= max_queries:
            break
    if not queries:
        return ("Software Engineer", "Developer", "Data Analyst")
    return tuple(queries)


def build_context(profile: dict[str, Any], today: str | None = None) -> ConnectorContext:
    now_day = today or datetime.now(WIB).strftime("%Y-%m-%d")
    search = profile.get("search") or {}
    days_back = max(1, int(search.get("days_back") or 30))
    cutoff_start = (datetime.strptime(now_day, "%Y-%m-%d") - timedelta(days=days_back)).strftime("%Y-%m-%d")

    locs = search.get("locations") or {}
    preferred = tuple(str(x).strip().lower() for x in (locs.get("preferred") or []) if str(x).strip())
    excluded = tuple(str(x).strip().lower() for x in (locs.get("excluded") or []) if str(x).strip())
    work_modes = [str(m).strip().lower() for m in (locs.get("work_modes") or ["On-site", "Hybrid", "Remote"])]
    allow_remote = any("remote" in m or "wfh" in m for m in work_modes) or any(
        p in ("remote", "wfh", "anywhere") for p in preferred
    )

    raw_max_exp = search.get("max_experience_years")
    max_exp = int(raw_max_exp) if isinstance(raw_max_exp, (int, float)) and raw_max_exp > 0 else None

    return ConnectorContext(
        profile=profile,
        cutoff_start=cutoff_start,
        cutoff_end=now_day,
        queries=build_queries(profile),
        preferred_locations=preferred,
        excluded_locations=excluded,
        allow_remote=allow_remote,
        exclude_title_keywords=tuple(
            str(k).strip().lower() for k in (search.get("exclude_title_keywords") or []) if str(k).strip()
        ),
        max_experience_years=max_exp,
        competencies=tuple(
            str(s).strip() for s in (search.get("skills_and_competencies") or []) if str(s).strip()
        ),
    )


def clean_html_lines(raw_html: str) -> list[str]:
    if not raw_html:
        return []
    text = re.sub(r"<(br|p|div|li|tr|h[1-6])[^>]*>", "\n", raw_html, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_lib.unescape(text)
    lines: list[str] = []
    for raw_line in text.splitlines():
        cleaned = re.sub(r"[ \t]+", " ", raw_line).strip(" \t•-*·")
        if len(cleaned) > 2:
            lines.append(cleaned)
    return lines


def split_job_sections(
    lines: list[str],
    extra_req_lines: list[str] | None = None,
) -> tuple[str, list[str], list[str]]:
    responsibilities: list[str] = []
    requirements: list[str] = list(extra_req_lines or [])
    mode = "resp"

    req_header = re.compile(
        r"^(?:requirements?|qualifications?|kualifikasi|persyaratan|syarat|who you are|what you bring|kriteria|skill)",
        re.I,
    )
    resp_header = re.compile(
        r"^(?:responsibilities|tanggung jawab|job description|deskripsi pekerjaan|what you(?:'ll| will) do|tugas|peran)",
        re.I,
    )

    for line in lines:
        if len(line) < 60 and req_header.search(line):
            mode = "req"
            continue
        if len(line) < 60 and resp_header.search(line):
            mode = "resp"
            continue
        if mode == "req":
            if line not in requirements:
                requirements.append(line)
        else:
            if line not in responsibilities:
                responsibilities.append(line)

    summary = responsibilities[0] if responsibilities else (requirements[0] if requirements else "")
    return summary[:280], responsibilities[:12], requirements[:12]


def is_in_date_window(date_str: str, ctx: ConnectorContext) -> bool:
    if not date_str:
        return False
    day = date_str[:10]
    return ctx.cutoff_start <= day <= ctx.cutoff_end


def is_location_allowed(loc_str: str, is_remote: bool, ctx: ConnectorContext) -> bool:
    low = (loc_str or "").lower()
    if any(ex in low for ex in ctx.excluded_locations):
        return False
    if is_remote and ctx.allow_remote:
        return True
    non_remote_pref = [p for p in ctx.preferred_locations if p not in ("remote", "wfh", "anywhere")]
    if not non_remote_pref:
        return True
    if any(p in low for p in non_remote_pref):
        return True
    if "indonesia" in non_remote_pref and ("indonesia" in low or not low.strip()):
        return True
    return False


def is_title_allowed(title: str, ctx: ConnectorContext) -> bool:
    low = (title or "").lower().strip()
    if not low:
        return False
    if any(ex in low for ex in ctx.exclude_title_keywords):
        return False
    return True


def parse_experience_limit(text: str, max_years: int | None) -> tuple[bool, str]:
    low = (text or "").lower()
    if max_years is not None and max_years < 9:
        high_pat = re.compile(
            rf"\b(?:min\.?|minimum|minimal|at least|pengalaman)\s*(?:[{max_years + 1}-9]|1[0-9])\s*(?:\+|-\s*\d+)?\s*(?:tahun|thn|years|yrs)\b"
            rf"|\b(?:[{max_years + 1}-9]|1[0-9])\+\s*(?:years|yrs|tahun|thn)\b"
        )
        if high_pat.search(low):
            return False, f"{max_years + 1}+ years"
    if re.search(r"\b(?:fresh graduate|lulusan baru|entry[\s-]*level|0\s*-\s*1|0\s*-\s*2|tanpa pengalaman|intern)\b", low):
        return True, "Fresh Graduate / 0-2 years"
    m = re.search(r"\b(\d+)\s*(?:-|s\.?d\.?|to)?\s*(\d+)?\s*(?:tahun|thn|years|yrs)\b", low)
    if m:
        y1 = int(m.group(1))
        y2 = int(m.group(2)) if m.group(2) else y1
        if max_years is not None and y1 > max_years:
            return False, f"{y1}+ years"
        return True, f"{y1}-{y2} years" if m.group(2) else f"Min. {y1} years"
    return True, "Not specified"


def extract_skills(text: str, competencies: tuple[str, ...], extra: list[str] | None = None) -> list[str]:
    seen: list[str] = []
    seen_low: set[str] = set()

    def add(val: str) -> None:
        cleaned = val.strip()
        if cleaned and cleaned.lower() not in seen_low and len(seen) < 12:
            seen_low.add(cleaned.lower())
            seen.append(cleaned)

    for s in (extra or []):
        add(s)

    low_text = text.lower()
    for comp in competencies:
        if comp.lower() in low_text:
            add(comp)

    for match in COMMON_TECH_SKILLS_RE.findall(text):
        add(match)
    return seen


def categorize_role(title: str, queries: tuple[str, ...]) -> str:
    t = (title or "").lower()
    for q in queries:
        tokens = [w for w in re.split(r"\W+", q.lower()) if len(w) > 2]
        if tokens and all(tok in t for tok in tokens[:2]):
            return q
    if any(k in t for k in ("full stack", "fullstack", "full-stack")):
        return "Full Stack"
    if any(k in t for k in ("frontend", "front end", "front-end")):
        return "Frontend"
    if any(k in t for k in ("backend", "back end", "back-end")):
        return "Backend"
    if any(k in t for k in ("data", "analyst", "analytics", "bi ")):
        return "Data & Analytics"
    if any(k in t for k in ("ai ", "machine learning", "ml ", "computer vision")):
        return "AI & Machine Learning"
    if any(k in t for k in ("qa", "quality assurance", "sdet", "tester")):
        return "QA & Testing"
    if any(k in t for k in ("mobile", "android", "ios", "flutter")):
        return "Mobile"
    if any(k in t for k in ("product", "project", "scrum")):
        return "Product & Project"
    if any(k in t for k in ("marketing", "growth", "seo", "social media")):
        return "Marketing"
    if any(k in t for k in ("finance", "accounting", "tax", "audit")):
        return "Finance & Accounting"
    return "General"


def collect_kalibrr(ctx: ConnectorContext) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for q in ctx.queries:
        for offset in (0, 20):
            url = (
                f"https://www.kalibrr.com/api/job_board/search?limit=20&offset={offset}"
                f"&text={urllib.parse.quote(q)}&country=Indonesia"
            )
            try:
                data = fetch_json(url)
                jobs = data.get("jobs") or []
                if not jobs:
                    break
                for j in jobs:
                    jid = str(j.get("id") or "")
                    uid = f"kalibrr:{jid}"
                    if not jid or uid in seen:
                        continue
                    act = str(j.get("activation_date") or "")[:10]
                    end = str(j.get("application_end_date") or "")[:10]
                    if not is_in_date_window(act, ctx):
                        continue
                    if end and end < ctx.cutoff_end:
                        continue
                    gl = (j.get("google_location") or {}).get("address_components") or {}
                    city = gl.get("city") or ""
                    region = gl.get("region") or ""
                    loc = ", ".join(x for x in (city, region) if x) or gl.get("country") or "Indonesia"
                    is_remote = bool(j.get("is_work_from_home"))
                    if not is_location_allowed(loc, is_remote, ctx):
                        continue
                    title = j.get("name") or ""
                    if not is_title_allowed(title, ctx):
                        continue

                    desc_lines = clean_html_lines(j.get("description") or "")
                    qual_lines = clean_html_lines(j.get("qualifications") or "")
                    full_text = " ".join(desc_lines + qual_lines)
                    ok_exp, exp_str = parse_experience_limit(full_text, ctx.max_experience_years)
                    if not ok_exp:
                        continue

                    summary, resps, reqs = split_job_sections(desc_lines, qual_lines)
                    work_mode = "Remote" if is_remote else ("Hybrid" if j.get("is_hybrid") else "On-site")
                    sal_min, sal_max = j.get("base_salary"), j.get("maximum_salary")
                    cur = j.get("salary_currency") or "IDR"
                    salary = (
                        f"{cur} {sal_min or '?'} - {sal_max or '?'}/{j.get('salary_interval') or 'month'}"
                        if (sal_min or sal_max) else "Not specified"
                    )
                    comp_code = (j.get("company") or {}).get("code") or "company"
                    seen[uid] = {
                        "id": uid,
                        "source": "Kalibrr",
                        "title": title,
                        "company": j.get("company_name") or "",
                        "location": loc,
                        "work_mode": work_mode,
                        "job_type": (j.get("tenure") or "Full-time").replace("_", " ").title(),
                        "posted_date": act,
                        "deadline": end or "Not specified",
                        "salary": salary,
                        "experience": exp_str,
                        "skills": extract_skills(full_text, ctx.competencies),
                        "summary": summary,
                        "responsibilities": resps,
                        "requirements": reqs,
                        "category": categorize_role(title, ctx.queries),
                        "url": f"https://www.kalibrr.com/c/{comp_code}/jobs/{jid}/{j.get('slug') or 'job'}",
                    }
            except Exception as exc:
                logger.warning("Kalibrr query %r failed: %s", q, exc)
    logger.info("Kalibrr kept: %d", len(seen))
    return list(seen.values())


def collect_dealls(ctx: ConnectorContext) -> list[dict[str, Any]]:
    candidates: dict[str, tuple[dict[str, Any], str]] = {}
    for q in ctx.queries:
        for page in (1, 2):
            url = (
                f"https://api.sejutacita.id/v1/explore-job/job?page={page}&limit=20"
                f"&published=true&search={urllib.parse.quote(q)}"
            )
            try:
                data = fetch_json(url)
                docs = (data.get("data") or {}).get("docs") or []
                if not docs:
                    break
                for j in docs:
                    jid = str(j.get("id") or "")
                    uid = f"dealls:{jid}"
                    if not jid or uid in candidates or j.get("status") != "active":
                        continue
                    pub = str(j.get("publishedAt") or "")[:10]
                    if not is_in_date_window(pub, ctx):
                        continue
                    city = (j.get("city") or {}).get("name") or ""
                    country = (j.get("country") or {}).get("name") or "Indonesia"
                    loc = f"{city}, {country}".strip(", ")
                    wp = (j.get("workplaceType") or "").lower()
                    if not is_location_allowed(loc, wp == "remote", ctx):
                        continue
                    title = j.get("role") or ""
                    if not is_title_allowed(title, ctx):
                        continue
                    cslug = (j.get("company") or {}).get("slug") or ""
                    slug = j.get("slug") or ""
                    page_url = f"https://dealls.com/loker/{slug}~{cslug}" if cslug else f"https://dealls.com/loker/{slug}"
                    candidates[uid] = (j, page_url)
            except Exception as exc:
                logger.warning("Dealls query %r failed: %s", q, exc)

    def enrich(item: tuple[dict[str, Any], str]) -> dict[str, Any] | None:
        j, page_url = item
        desc_lines: list[str] = []
        req_lines: list[str] = []
        exp_str = ""
        try:
            html_doc = fetch_text(page_url)
            m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html_doc)
            if m:
                nd = json.loads(m.group(1))
                for qobj in nd.get("props", {}).get("pageProps", {}).get("dehydratedState", {}).get("queries", []):
                    d = (qobj.get("state") or {}).get("data")
                    if isinstance(d, dict) and ("description" in d or "requirements" in d or "responsibilities" in d):
                        for fld in ("description", "responsibilities"):
                            if d.get(fld):
                                desc_lines.extend(clean_html_lines(str(d[fld])))
                        for fld in ("requirements", "qualifications"):
                            if d.get(fld):
                                req_lines.extend(clean_html_lines(str(d[fld])))
                        if d.get("minimumExperience") is not None or d.get("maximumExperience") is not None:
                            mn = int(d.get("minimumExperience") or 0)
                            mx = int(d.get("maximumExperience") or mn)
                            if ctx.max_experience_years is not None and mn > ctx.max_experience_years:
                                return None
                            exp_str = f"{mn}-{mx} years"
                        break
        except Exception:
            pass

        full_text = " ".join(desc_lines + req_lines)
        ok_exp, exp_parsed = parse_experience_limit(full_text, ctx.max_experience_years)
        if not ok_exp:
            return None
        if not exp_str:
            exp_str = exp_parsed

        summary, resps, reqs = split_job_sections(desc_lines, req_lines)
        sr = j.get("salaryRange")
        salary = (
            f"IDR {sr.get('start', '?'):,} - {sr.get('end', '?'):,}"
            if isinstance(sr, dict) and (sr.get("start") or sr.get("end")) else "Not specified"
        )
        wp_map = {"onSite": "On-site", "hybrid": "Hybrid", "remote": "Remote"}
        skill_objs = [s.get("name", "") for s in (j.get("skills") or []) if s.get("name")]
        title = j.get("role") or ""
        return {
            "id": f"dealls:{j['id']}",
            "source": "Dealls",
            "title": title,
            "company": (j.get("company") or {}).get("name") or "",
            "location": (j.get("city") or {}).get("name") or "Indonesia",
            "work_mode": wp_map.get(j.get("workplaceType"), j.get("workplaceType") or "Not specified"),
            "job_type": ", ".join(j.get("employmentTypes") or ["Full-time"]),
            "posted_date": str(j.get("publishedAt") or "")[:10],
            "deadline": "Not specified",
            "salary": salary,
            "experience": exp_str,
            "skills": extract_skills(full_text, ctx.competencies, skill_objs),
            "summary": summary,
            "responsibilities": resps,
            "requirements": reqs,
            "category": categorize_role(title, ctx.queries),
            "url": page_url,
        }

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for res in pool.map(enrich, candidates.values()):
            if res:
                results.append(res)
    logger.info("Dealls kept: %d", len(results))
    return results


def collect_jobstreet(ctx: ConnectorContext) -> list[dict[str, Any]]:
    where_targets = [
        loc.title() for loc in ctx.preferred_locations if loc not in ("remote", "wfh", "anywhere")
    ][:3] or ["Indonesia"]
    candidates: dict[str, tuple[dict[str, Any], str, str]] = {}

    for kw in ctx.queries:
        for where in where_targets:
            for page in (1, 2):
                url = (
                    f"https://id.jobstreet.com/api/jobsearch/v5/search?siteKey=ID-Main&sourcesystem=houston"
                    f"&where={urllib.parse.quote(where)}&keywords={urllib.parse.quote(kw)}"
                    f"&sortMode=ListedDate&page={page}&pageSize=25"
                )
                try:
                    data = fetch_json(url)
                    items = data.get("data") or []
                    if not items:
                        break
                    for j in items:
                        jid = str(j.get("id") or "")
                        uid = f"jobstreet:{jid}"
                        if not jid or uid in candidates:
                            continue
                        listed = str(j.get("listingDate") or "")[:10]
                        if not is_in_date_window(listed, ctx):
                            continue
                        locs = [l.get("label", "") for l in (j.get("locations") or []) if l.get("label")]
                        loc_str = ", ".join(locs) or where
                        wa = (j.get("workArrangements") or {}).get("data") or []
                        wa_labels = ", ".join(
                            w.get("label", {}).get("text", "") for w in wa if isinstance(w, dict)
                        )
                        if not is_location_allowed(loc_str, "remote" in wa_labels.lower(), ctx):
                            continue
                        title = j.get("title") or ""
                        if not is_title_allowed(title, ctx):
                            continue
                        candidates[uid] = (j, loc_str, wa_labels)
                except Exception as exc:
                    logger.warning("Jobstreet query (%s, %s) failed: %s", kw, where, exc)

    def enrich(item: tuple[dict[str, Any], str, str]) -> dict[str, Any] | None:
        j, loc_str, wa_labels = item
        jid = str(j["id"])
        page_url = f"https://id.jobstreet.com/id/job/{jid}"
        lines = clean_html_lines(j.get("teaser") or "")
        deadline = "Not specified"
        is_expired = False

        try:
            html_doc = fetch_text(page_url)
            idx = html_doc.find("window.SEEK_REDUX_DATA")
            if idx != -1:
                start = html_doc.find("{", idx)
                obj, _ = json.JSONDecoder().raw_decode(html_doc[start:])
                job_obj = (obj.get("jobdetails") or {}).get("result", {}).get("job") or {}
                is_expired = bool(job_obj.get("isExpired"))
                if job_obj.get("expiresAt"):
                    dl = str(job_obj["expiresAt"].get("dateTimeUtc") or "")[:10]
                    if dl:
                        deadline = dl
                content_html = job_obj.get("content") or ""
                if content_html:
                    lines = clean_html_lines(content_html)
        except Exception:
            pass

        if is_expired:
            return None
        full_text = " ".join(lines)
        ok_exp, exp_str = parse_experience_limit(full_text, ctx.max_experience_years)
        if not ok_exp:
            return None

        summary, resps, reqs = split_job_sections(lines)
        title = j.get("title") or ""
        return {
            "id": f"jobstreet:{jid}",
            "source": "Jobstreet",
            "title": title,
            "company": j.get("companyName") or (j.get("advertiser") or {}).get("description") or "",
            "location": loc_str,
            "work_mode": wa_labels or "Not specified",
            "job_type": ", ".join(j.get("workTypes") or ["Full-time"]),
            "posted_date": str(j.get("listingDate") or "")[:10],
            "deadline": deadline,
            "salary": j.get("salaryLabel") or "Not specified",
            "experience": exp_str,
            "skills": extract_skills(full_text, ctx.competencies),
            "summary": summary,
            "responsibilities": resps,
            "requirements": reqs,
            "category": categorize_role(title, ctx.queries),
            "url": page_url,
        }

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for res in pool.map(enrich, candidates.values()):
            if res:
                results.append(res)
    logger.info("Jobstreet kept: %d", len(results))
    return results


def run_self_test() -> None:
    profile = {
        "search": {
            "days_back": 30,
            "max_experience_years": 2,
            "target_roles": ["Data Analyst", "Junior Backend Engineer"],
            "backup_roles": ["Business Intelligence"],
            "skills_and_competencies": ["SQL", "Looker", "Python"],
            "locations": {
                "preferred": ["Jakarta", "Bandung", "Remote"],
                "excluded": ["Medan"],
                "work_modes": ["Hybrid", "Remote"],
            },
            "exclude_title_keywords": ["senior", "lead"],
        }
    }
    ctx = build_context(profile, today="2026-11-29")
    assert ctx.queries == ("Data Analyst", "Junior Backend Engineer", "Business Intelligence")
    assert ctx.cutoff_start == "2026-10-30"
    assert is_in_date_window("2026-11-15", ctx) is True
    assert is_in_date_window("2026-10-01", ctx) is False
    assert is_location_allowed("Jakarta Selatan, Indonesia", False, ctx) is True
    assert is_location_allowed("Medan, Indonesia", False, ctx) is False
    assert is_location_allowed("Bali, Indonesia", True, ctx) is True
    assert is_location_allowed("Bali, Indonesia", False, ctx) is False
    assert is_title_allowed("Junior Data Analyst", ctx) is True
    assert is_title_allowed("Senior Data Analyst", ctx) is False
    assert parse_experience_limit("Minimum 5 years of experience", 2)[0] is False
    assert parse_experience_limit("Fresh graduate or 1-2 years experience", 2)[0] is True
    lines = clean_html_lines("<p>Responsibilities</p><ul><li>Build dashboards</li></ul><p>Requirements</p><li>SQL &amp; Looker</li>")
    summary, resps, reqs = split_job_sections(lines)
    assert summary == "Build dashboards" and resps == ["Build dashboards"] and reqs == ["SQL & Looker"]
    skills = extract_skills("We use SQL, Looker, and Python daily.", ctx.competencies)
    assert "SQL" in skills and "Looker" in skills and "Python" in skills
    assert categorize_role("Junior Data Analyst", ctx.queries) == "Data Analyst"
    print("CONNECTOR_SELF_TEST_PASSED")


def main() -> None:
    parser = argparse.ArgumentParser(description="Optional Indonesia public-portal connector (Kalibrr, Dealls, Jobstreet)")
    parser.add_argument("--profile", type=Path, default=Path("data/profile.json"))
    parser.add_argument("--out", type=Path, default=None, help="Output JSON file path for store.py --ingest")
    parser.add_argument("--self-test", action="store_true", help="Run offline unit tests without network calls")
    args = parser.parse_args()

    if args.self_test:
        run_self_test()
        return

    if not args.out:
        raise SystemExit("--out <path> is required unless --self-test is set")

    profile = json.loads(args.profile.read_text(encoding="utf-8"))
    ctx = build_context(profile)

    collected: list[dict[str, Any]] = []
    for fn in (collect_kalibrr, collect_dealls, collect_jobstreet):
        collected.extend(fn(ctx))

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(collected, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    logger.info("Wrote %d candidate job(s) to %s", len(collected), args.out)


if __name__ == "__main__":
    main()
