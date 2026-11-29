"""Universal local store engine and micro-server for the job-search agent plugin.

Zero external dependencies (Python 3.10+ standard library only).
Handles atomic JSON persistence, AI-scored job ingestion/upserts, 30-day pruning
with permanent protection for saved/applied entries, dashboard HTML snapshot sync,
CSV export, and the local 127.0.0.1 HTTP server for real-time tracker sync.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import os
import re
import shlex
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime, timedelta
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DEFAULT_PROFILE = DATA_DIR / "profile.json"
DEFAULT_JOBS_JSON = DATA_DIR / "jobs.json"
DEFAULT_TRACKER = DATA_DIR / "tracker.json"
DEFAULT_DASHBOARD = BASE_DIR / "dashboard.html"
DEFAULT_PORT = 8765

VALID_TRACKER_STATUSES = frozenset({"saved", "applied", "skipped"})
PROTECTED_TRACKER_STATUSES = frozenset({"saved", "applied"})
VALID_CONFIDENCE = frozenset({"High", "Medium", "Low", "Archived"})
SNAPSHOT_FIELDS = ("title", "company", "location", "salary", "source", "url")
MAX_API_BODY_BYTES = 65536

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("jobsearch.store")


def now_local_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with tmp_path.open("w", encoding="utf-8", newline="") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def load_profile(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schema_version": 1, "setup_completed": False, "candidate": {}, "search": {"days_back": 30}, "scoring": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def load_jobs_store(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"meta": {"schema_version": 1, "total_jobs": 0, "active_jobs": 0, "archived_jobs": 0, "pruned_jobs": 0, "new_jobs": 0}, "jobs": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        return {"meta": {"schema_version": 1, "total_jobs": 0}, "jobs": []}
    return data


def load_tracker(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schema_version": 1, "updated_at": "", "entries": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("entries"), dict):
        return {"schema_version": 1, "updated_at": "", "entries": {}}
    return {
        "schema_version": int(data.get("schema_version") or 1),
        "updated_at": str(data.get("updated_at") or ""),
        "entries": dict(data["entries"]),
    }


def sanitize_url(url: Any) -> str:
    if not isinstance(url, str):
        return ""
    cleaned = url.strip()
    return cleaned if re.match(r"^https?://", cleaned, re.I) else ""


def sanitize_snapshot(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    clean: dict[str, str] = {}
    for field in SNAPSHOT_FIELDS:
        val = raw.get(field)
        if val is not None:
            txt = str(val).strip()[:300]
            if field == "url":
                txt = sanitize_url(txt)
            if txt:
                clean[field] = txt
    return clean


def update_tracker_entry(
    tracker: dict[str, Any],
    job_id: str,
    status: str | None,
    snapshot: Any,
    now_iso: str,
    prepared_dir: str | None = None,
) -> dict[str, Any]:
    if not isinstance(job_id, str) or not (0 < len(job_id.strip()) <= 200):
        raise ValueError("Invalid job_id")
    jid = job_id.strip()
    norm_status = None if status in (None, "") else str(status).strip()
    if norm_status is not None and norm_status not in VALID_TRACKER_STATUSES:
        raise ValueError(f"Invalid tracker status: {norm_status!r}")

    entries = tracker.setdefault("entries", {})
    if norm_status is None and prepared_dir is None:
        entries.pop(jid, None)
    else:
        entry = dict(entries.get(jid) or {})
        if norm_status is not None:
            entry["status"] = norm_status
            if norm_status == "applied":
                entry["applied_at"] = entry.get("applied_at") or now_iso[:10]
        elif "status" not in entry:
            entry["status"] = "saved"
        entry["updated_at"] = now_iso
        if prepared_dir is not None:
            entry["prepared_dir"] = str(prepared_dir).strip()[:300]
        snap = sanitize_snapshot(snapshot)
        if snap:
            merged_snap = dict(entry.get("snapshot") or {})
            merged_snap.update(snap)
            entry["snapshot"] = merged_snap
        entries[jid] = entry

    tracker["updated_at"] = now_iso
    return tracker


def merge_tracker_entries(tracker: dict[str, Any], incoming: Any, now_iso: str) -> int:
    if not isinstance(incoming, dict):
        raise ValueError("merge must be a JSON object")
    entries = tracker.setdefault("entries", {})
    merged = 0
    for raw_id, raw_val in incoming.items():
        if not isinstance(raw_id, str):
            continue
        jid = raw_id.strip()
        if not jid or len(jid) > 200 or jid in entries:
            continue
        if isinstance(raw_val, dict):
            st = raw_val.get("status")
            snap = raw_val.get("snapshot")
        else:
            st = raw_val
            snap = None
        if st in VALID_TRACKER_STATUSES:
            update_tracker_entry(tracker, jid, st, snap, now_iso)
            merged += 1
    return merged


def prune_stale_skipped_tracker(
    tracker: dict[str, Any],
    active_job_ids: set[str],
    cutoff_start: str,
    now_iso: str,
) -> int:
    entries = tracker.get("entries", {})
    to_remove = [
        jid
        for jid, entry in entries.items()
        if isinstance(entry, dict)
        and entry.get("status") == "skipped"
        and jid not in active_job_ids
        and str(entry.get("updated_at") or "")[:10] < cutoff_start
    ]
    for jid in to_remove:
        entries.pop(jid, None)
    if to_remove:
        tracker["updated_at"] = now_iso
    return len(to_remove)


def dedupe_key(job: dict[str, Any]) -> tuple[str, str]:
    comp = (job.get("company") or "").lower()
    comp = re.sub(r"^(?:pt\.?|cv\.?|inc\.?|llc\.?|ltd\.?)\s+", "", comp)
    comp = re.sub(r"\b(?:tbk|inc|llc|ltd|corp|co)\b", "", comp)
    return re.sub(r"\W+", "", comp), re.sub(r"\W+", "", (job.get("title") or "").lower())


def fallback_score_job(job: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any]:
    """Deterministic fallback scoring used only when an ingested job has no AI-computed match."""
    scoring = profile.get("scoring") or {}
    search_cfg = profile.get("search") or {}
    title = (job.get("title") or "").lower()
    loc = (job.get("location") or "").lower()
    combined = " ".join([
        title,
        " ".join(job.get("skills") or []),
        job.get("summary") or "",
        " ".join(job.get("responsibilities") or []),
        " ".join(job.get("requirements") or []),
    ]).lower()

    score = int(scoring.get("base_score", 45))
    matched_labels: list[str] = []
    reasons: list[str] = []

    for rule in scoring.get("skills") or []:
        pattern = rule.get("pattern")
        label = rule.get("label") or ""
        weight = int(rule.get("weight", 10))
        if pattern and re.search(pattern, combined, re.I):
            score += weight
            if label:
                matched_labels.append(label)

    # Also match plain competencies list if weighted skill rules are empty
    if not (scoring.get("skills") or []):
        for comp in search_cfg.get("skills_and_competencies") or []:
            token = str(comp).strip()
            if token and token.lower() in combined:
                score += 8
                matched_labels.append(token)
                if len(matched_labels) >= 5:
                    break

    if matched_labels:
        reasons.append("Matching skills: " + ", ".join(matched_labels))

    if re.search(r"\b(junior|fresh graduate|entry|intern|trainee|graduate)\b", f"{title} {job.get('experience', '')}".lower()):
        score += int(scoring.get("junior_bonus", 10))
        reasons.append("Entry-level / Junior friendly")

    preferred_locs = (search_cfg.get("locations") or {}).get("preferred") or []
    if any(str(city).lower() in loc for city in preferred_locs if str(city).strip()):
        score += int(scoring.get("preferred_location_bonus", 5))
        reasons.append("Matches preferred location")

    score = max(0, min(score, 99))
    has_rich_desc = bool(job.get("responsibilities") or job.get("requirements"))
    confidence = "High" if (score >= 80 and has_rich_desc and len(matched_labels) >= 2) else ("Medium" if score >= 65 else "Low")
    priority = (
        "1 - Strong Match (High Priority)" if score >= 75
        else ("2 - Good Match" if score >= 60 else "3 - General Match")
    )
    if not reasons:
        reasons.append("Matched target search criteria")
    return {"score": score, "confidence": confidence, "priority": priority, "reasons": reasons}


def normalize_match(raw_match: Any, job: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any]:
    if isinstance(raw_match, dict) and isinstance(raw_match.get("score"), (int, float)):
        score = max(0, min(int(round(raw_match["score"])), 99))
        conf = str(raw_match.get("confidence") or "Medium")
        if conf not in VALID_CONFIDENCE:
            conf = "High" if score >= 80 else ("Medium" if score >= 65 else "Low")
        priority = str(raw_match.get("priority") or (
            "1 - Strong Match (High Priority)" if score >= 75
            else ("2 - Good Match" if score >= 60 else "3 - General Match")
        ))
        reasons = [str(r).strip() for r in (raw_match.get("reasons") or []) if str(r).strip()][:8]
        return {"score": score, "confidence": conf, "priority": priority, "reasons": reasons}
    return fallback_score_job(job, profile)


def normalize_incoming_job(raw: Any, today: str, profile: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    title = str(raw.get("title") or "").strip()
    company = str(raw.get("company") or "").strip()
    url = sanitize_url(raw.get("url"))
    if not title or (not company and not url):
        return None

    source = str(raw.get("source") or "Web").strip()
    raw_id = str(raw.get("id") or "").strip()
    if not raw_id:
        digest = hashlib.sha1(f"{source.lower()}|{company.lower()}|{title.lower()}|{url}".encode("utf-8")).hexdigest()[:12]
        raw_id = f"{re.sub(r'[^a-z0-9]+', '', source.lower()) or 'web'}:{digest}"

    def clean_list(val: Any, limit: int = 12) -> list[str]:
        if not isinstance(val, list):
            return []
        return [str(x).strip() for x in val if str(x).strip()][:limit]

    posted = str(raw.get("posted_date") or today)[:10]
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", posted):
        posted = today

    job: dict[str, Any] = {
        "id": raw_id[:200],
        "source": source,
        "title": title[:240],
        "company": company[:200] or "Not specified",
        "location": str(raw.get("location") or "Not specified").strip()[:160],
        "work_mode": str(raw.get("work_mode") or "Not specified").strip()[:80],
        "job_type": str(raw.get("job_type") or "Full-time").strip()[:80],
        "posted_date": posted,
        "deadline": str(raw.get("deadline") or "Not specified").strip()[:40],
        "salary": str(raw.get("salary") or "Not specified").strip()[:120],
        "experience": str(raw.get("experience") or "Not specified").strip()[:100],
        "skills": clean_list(raw.get("skills"), limit=12),
        "summary": str(raw.get("summary") or "").strip()[:400],
        "responsibilities": clean_list(raw.get("responsibilities"), limit=12),
        "requirements": clean_list(raw.get("requirements"), limit=12),
        "category": str(raw.get("category") or "General").strip()[:100],
        "url": url,
    }
    job["match"] = normalize_match(raw.get("match"), job, profile)
    return job


def upsert_jobs_store(
    existing_store: dict[str, Any] | None,
    incoming_jobs: list[dict[str, Any]],
    profile: dict[str, Any],
    now_iso: str,
    tracker_entries: dict[str, Any] | None = None,
) -> dict[str, Any]:
    today = now_iso[:10]
    days_back = int((profile.get("search") or {}).get("days_back") or 30)
    cutoff_start = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=days_back)).strftime("%Y-%m-%d")

    existing_map: dict[str, dict[str, Any]] = {
        j["id"]: j for j in (existing_store or {}).get("jobs", []) if isinstance(j, dict) and j.get("id")
    }
    t_entries = tracker_entries or {}
    protected_ids = {
        jid
        for jid, entry in t_entries.items()
        if isinstance(entry, dict) and entry.get("status") in PROTECTED_TRACKER_STATUSES
    }

    # Normalize & deduplicate incoming batch while preserving AI-computed match objects
    dedup_fresh: dict[tuple[str, str], dict[str, Any]] = {}
    for raw in incoming_jobs:
        norm = normalize_incoming_job(raw, today, profile)
        if not norm:
            continue
        k = dedupe_key(norm)
        if k not in dedup_fresh:
            dedup_fresh[k] = norm

    fresh_by_id = {j["id"]: j for j in dedup_fresh.values()}
    updated_map: dict[str, dict[str, Any]] = {}
    pruned_count = 0

    for jid, old in existing_map.items():
        if jid in fresh_by_id:
            item = dict(fresh_by_id[jid])
            item["first_seen"] = old.get("first_seen", today)
            item["last_seen"] = today
            item["is_new"] = item["first_seen"] == today
            item["status"] = "active"
            updated_map[jid] = item
        else:
            dl = str(old.get("deadline") or "")
            posted = str(old.get("posted_date") or "")
            is_expired = (
                bool(dl and re.match(r"^\d{4}-\d{2}-\d{2}$", dl) and dl < today)
                or bool(posted and posted < cutoff_start)
            )
            if is_expired:
                if jid in protected_ids:
                    item = dict(old)
                    item["is_new"] = False
                    item["status"] = "archived"
                    updated_map[jid] = item
                else:
                    pruned_count += 1
            else:
                item = dict(old)
                item["is_new"] = False
                item["status"] = old.get("status", "active")
                updated_map[jid] = item

    for jid, fresh in fresh_by_id.items():
        if jid not in updated_map:
            item = dict(fresh)
            item["first_seen"] = today
            item["last_seen"] = today
            item["is_new"] = True
            item["status"] = "active"
            updated_map[jid] = item

    # Recover any protected saved/applied job missing from jobs.json via tracker snapshot
    for jid in protected_ids:
        if jid in updated_map:
            continue
        entry = t_entries.get(jid) or {}
        snap = sanitize_snapshot(entry.get("snapshot"))
        if not snap.get("title"):
            continue
        ts_day = str(entry.get("applied_at") or entry.get("updated_at") or today)[:10]
        updated_map[jid] = {
            "id": jid,
            "source": snap.get("source") or "Tracker",
            "title": snap["title"],
            "company": snap.get("company") or "Not specified",
            "location": snap.get("location") or "Not specified",
            "work_mode": "Not specified",
            "job_type": "Full-time",
            "posted_date": ts_day,
            "deadline": "Not specified",
            "salary": snap.get("salary") or "Not specified",
            "experience": "See tracker history",
            "skills": [],
            "summary": "Recovered from tracker.json history because listing passed the active scan window.",
            "responsibilities": [],
            "requirements": [],
            "category": "Application History",
            "url": snap.get("url") or "",
            "match": {
                "score": 0,
                "confidence": "Archived",
                "priority": "Application History",
                "reasons": ["Protected by tracker.json"],
            },
            "first_seen": ts_day,
            "last_seen": ts_day,
            "is_new": False,
            "status": "archived",
        }

    def sort_key(job: dict[str, Any]) -> tuple[int, int, str]:
        st = job.get("status")
        rank = 2 if st == "active" else (1 if st == "archived" else 0)
        return (rank, int((job.get("match") or {}).get("score", 0)), str(job.get("posted_date", "")))

    jobs_sorted = sorted(updated_map.values(), key=sort_key, reverse=True)
    active_count = sum(1 for j in jobs_sorted if j.get("status") == "active")
    archived_count = sum(1 for j in jobs_sorted if j.get("status") == "archived")
    new_count = sum(1 for j in jobs_sorted if j.get("is_new") and j.get("status") == "active")

    return {
        "meta": {
            "schema_version": 1,
            "last_scan_at": now_iso,
            "window_start": cutoff_start,
            "window_end": today,
            "candidate": str((profile.get("candidate") or {}).get("name") or ""),
            "total_jobs": len(jobs_sorted),
            "active_jobs": active_count,
            "archived_jobs": archived_count,
            "pruned_jobs": pruned_count,
            "new_jobs": new_count,
        },
        "jobs": jobs_sorted,
    }


def sync_dashboard_html(dashboard_path: Path, store: dict[str, Any]) -> None:
    if not dashboard_path.exists():
        logger.warning("Dashboard file not found at %s; skipping HTML sync.", dashboard_path)
        return
    html_text = dashboard_path.read_text(encoding="utf-8")
    payload = (
        json.dumps(store, ensure_ascii=False)
        .replace("</script>", "<\\/script>")
        .replace("</SCRIPT>", "<\\/SCRIPT>")
    )
    pattern = re.compile(r'(<script id="embedded-jobs" type="application/json">)(.*?)(</script>)', re.S)
    if not pattern.search(html_text):
        raise ValueError('Missing <script id="embedded-jobs" type="application/json"> marker in dashboard.html')
    updated = pattern.sub(lambda m: f"{m.group(1)}\n{payload}\n  {m.group(3)}", html_text, count=1)
    atomic_write_text(dashboard_path, updated)
    logger.info("Synced embedded snapshot into %s", dashboard_path)


def export_csv(jobs_store: dict[str, Any], csv_path: Path) -> None:
    fieldnames = [
        "No", "Status", "New", "Title", "Company", "Category", "Priority",
        "Match Score", "Confidence", "Match Reasons", "Location", "Work Mode",
        "Job Type", "Posted Date", "Deadline", "Salary", "Experience",
        "Skills", "Summary", "Source", "URL",
    ]
    with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for idx, j in enumerate(jobs_store.get("jobs", []), 1):
            m = j.get("match") or {}
            writer.writerow({
                "No": idx,
                "Status": j.get("status", "active"),
                "New": "Yes" if j.get("is_new") else "No",
                "Title": j.get("title", ""),
                "Company": j.get("company", ""),
                "Category": j.get("category", ""),
                "Priority": m.get("priority", ""),
                "Match Score": m.get("score", 0),
                "Confidence": m.get("confidence", ""),
                "Match Reasons": "; ".join(m.get("reasons") or []),
                "Location": j.get("location", ""),
                "Work Mode": j.get("work_mode", ""),
                "Job Type": j.get("job_type", ""),
                "Posted Date": j.get("posted_date", ""),
                "Deadline": j.get("deadline", ""),
                "Salary": j.get("salary", ""),
                "Experience": j.get("experience", ""),
                "Skills": ", ".join(j.get("skills") or []),
                "Summary": j.get("summary", ""),
                "Source": j.get("source", ""),
                "URL": j.get("url", ""),
            })
    logger.info("Exported CSV to %s", csv_path)


def ingest_jobs(
    incoming_path: Path,
    profile_path: Path,
    jobs_path: Path,
    tracker_path: Path,
    dashboard_path: Path,
    state_lock: threading.Lock | None = None,
) -> dict[str, Any]:
    raw_payload = json.loads(incoming_path.read_text(encoding="utf-8"))
    if isinstance(raw_payload, list):
        incoming_jobs = raw_payload
    elif isinstance(raw_payload, dict) and isinstance(raw_payload.get("jobs"), list):
        incoming_jobs = raw_payload["jobs"]
    else:
        raise ValueError("Incoming JSON must be a list of jobs or an object with a 'jobs' list")

    now_iso = now_local_iso()

    def commit() -> dict[str, Any]:
        profile = load_profile(profile_path)
        existing_store = load_jobs_store(jobs_path)
        tracker = load_tracker(tracker_path)
        updated_store = upsert_jobs_store(
            existing_store, incoming_jobs, profile, now_iso, tracker.get("entries")
        )
        cutoff_start = updated_store["meta"]["window_start"]
        active_ids = {j["id"] for j in updated_store["jobs"]}
        pruned_skipped = prune_stale_skipped_tracker(tracker, active_ids, cutoff_start, now_iso)
        atomic_write_json(jobs_path, updated_store)
        if pruned_skipped > 0 or not tracker_path.exists():
            atomic_write_json(tracker_path, tracker)
        sync_dashboard_html(dashboard_path, updated_store)
        return updated_store

    if state_lock is not None:
        with state_lock:
            store = commit()
    else:
        store = commit()

    m = store["meta"]
    logger.info(
        "Ingested %d candidate(s) -> total=%d, active=%d, archived=%d, pruned=%d, new=%d",
        len(incoming_jobs),
        m["total_jobs"],
        m["active_jobs"],
        m["archived_jobs"],
        m["pruned_jobs"],
        m["new_jobs"],
    )
    return store


def run_optional_connector(
    profile_path: Path,
    jobs_path: Path,
    tracker_path: Path,
    dashboard_path: Path,
    state_lock: threading.Lock | None = None,
) -> dict[str, Any]:
    profile = load_profile(profile_path)
    cmd_str = str(profile.get("optional_connector_cmd") or "").strip()
    if not cmd_str:
        raise ValueError("No optional_connector_cmd configured in data/profile.json")

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        tmp_out = Path(tf.name)
    try:
        args = shlex.split(cmd_str, posix=(os.name != "nt"))
        args = [
            a.replace("{profile}", str(profile_path)).replace("{out}", str(tmp_out))
            for a in args
        ]
        res = subprocess.run(
            args,
            cwd=str(dashboard_path.parent),
            capture_output=True,
            text=True,
            timeout=180,
            shell=False,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Connector exited with code {res.returncode}: {(res.stderr or res.stdout).strip()[:300]}")
        return ingest_jobs(tmp_out, profile_path, jobs_path, tracker_path, dashboard_path, state_lock=state_lock)
    finally:
        tmp_out.unlink(missing_ok=True)


def create_server(
    profile_path: Path,
    jobs_path: Path,
    tracker_path: Path,
    dashboard_path: Path,
    host: str = "127.0.0.1",
    port: int = DEFAULT_PORT,
) -> tuple[ThreadingHTTPServer, dict[str, Any]]:
    state_lock = threading.Lock()
    if not tracker_path.exists():
        atomic_write_json(tracker_path, load_tracker(tracker_path))

    scan_state: dict[str, Any] = {
        "running": False,
        "started_at": "",
        "finished_at": "",
        "last_error": "",
        "last_meta": {},
    }
    base_dir = str(dashboard_path.parent)

    class JobSearchHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, directory=base_dir, **kwargs)

        def log_message(self, format: str, *args: Any) -> None:
            logger.debug("HTTP %s", format % args)

        def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any]:
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError as exc:
                raise ValueError("Invalid Content-Length") from exc
            if length <= 0 or length > MAX_API_BODY_BYTES:
                raise ValueError("Invalid JSON payload size")
            parsed = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("JSON payload must be a JSON object")
            return parsed

        def end_headers(self) -> None:
            path_only = self.path.split("?", 1)[0].lower()
            if path_only.endswith((".json", ".html")):
                self.send_header("Cache-Control", "no-store")
            super().end_headers()

        def do_GET(self) -> None:
            path_only = self.path.split("?", 1)[0]
            if path_only == "/":
                self.send_response(302)
                self.send_header("Location", f"/{dashboard_path.name}")
                self.end_headers()
                return
            if path_only == "/api/state":
                with state_lock:
                    profile = load_profile(profile_path)
                    jobs_store = load_jobs_store(jobs_path)
                    tracker = load_tracker(tracker_path)
                    scan_copy = dict(scan_state)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "server_mode": True,
                        "has_connector": bool(str(profile.get("optional_connector_cmd") or "").strip()),
                        "jobs_store": jobs_store,
                        "tracker": tracker,
                        "scan": scan_copy,
                    },
                )
                return
            if path_only == "/api/scan/status":
                with state_lock:
                    scan_copy = dict(scan_state)
                self._send_json(200, {"ok": True, "scan": scan_copy})
                return
            super().do_GET()

        def do_POST(self) -> None:
            path_only = self.path.split("?", 1)[0]
            if path_only == "/api/tracker":
                try:
                    body = self._read_json_body()
                    now_iso = now_local_iso()
                    with state_lock:
                        tracker = load_tracker(tracker_path)
                        if "merge" in body:
                            merged = merge_tracker_entries(tracker, body.get("merge"), now_iso)
                            if merged > 0 or not tracker_path.exists():
                                atomic_write_json(tracker_path, tracker)
                            self._send_json(200, {"ok": True, "merged": merged, "tracker": tracker})
                        else:
                            update_tracker_entry(
                                tracker,
                                body.get("job_id", ""),
                                body.get("status"),
                                body.get("snapshot"),
                                now_iso,
                                prepared_dir=body.get("prepared_dir"),
                            )
                            atomic_write_json(tracker_path, tracker)
                            self._send_json(200, {"ok": True, "tracker": tracker})
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                except Exception as exc:
                    logger.exception("POST /api/tracker failed")
                    self._send_json(500, {"ok": False, "error": str(exc)})
                return

            if path_only == "/api/scan":
                profile = load_profile(profile_path)
                if not str(profile.get("optional_connector_cmd") or "").strip():
                    self._send_json(
                        400,
                        {"ok": False, "error": "No optional connector configured. Run /job-search:scan in your AI agent."},
                    )
                    return

                with state_lock:
                    if scan_state["running"]:
                        self._send_json(409, {"ok": False, "error": "Scan is already running", "scan": dict(scan_state)})
                        return
                    scan_state["running"] = True
                    scan_state["started_at"] = now_local_iso()
                    scan_state["last_error"] = ""
                    scan_copy = dict(scan_state)

                def worker() -> None:
                    try:
                        store = run_optional_connector(
                            profile_path, jobs_path, tracker_path, dashboard_path, state_lock=state_lock
                        )
                        with state_lock:
                            scan_state["last_meta"] = store.get("meta", {})
                    except Exception as exc:
                        logger.exception("Connector scan failed")
                        with state_lock:
                            scan_state["last_error"] = str(exc)
                    finally:
                        with state_lock:
                            scan_state["running"] = False
                            scan_state["finished_at"] = now_local_iso()

                threading.Thread(target=worker, daemon=True).start()
                self._send_json(202, {"ok": True, "scan": scan_copy})
                return

            self._send_json(404, {"ok": False, "error": "Endpoint not found"})

    return ThreadingHTTPServer((host, port), JobSearchHandler), scan_state


def serve_dashboard(
    profile_path: Path,
    jobs_path: Path,
    tracker_path: Path,
    dashboard_path: Path,
    port: int = DEFAULT_PORT,
    open_browser: bool = True,
) -> None:
    url = f"http://127.0.0.1:{port}/{dashboard_path.name}"
    try:
        server, _ = create_server(profile_path, jobs_path, tracker_path, dashboard_path, port=port)
    except OSError as exc:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=2) as resp:
                if resp.status == 200:
                    logger.info("JobSearch server is already running at %s", url)
                    if open_browser:
                        webbrowser.open(url)
                    return
        except Exception:
            pass
        raise RuntimeError(f"Failed to bind port {port}: {exc}") from exc

    logger.info("JobSearch server listening at %s (press Ctrl+C to stop)", url)
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("JobSearch server stopped.")
    finally:
        server.server_close()


def run_self_test() -> None:
    sample_profile = {
        "schema_version": 1,
        "setup_completed": True,
        "candidate": {"name": "Alex Candidate"},
        "search": {
            "days_back": 30,
            "skills_and_competencies": ["Financial Modeling", "Excel", "SQL"],
            "locations": {"preferred": ["Remote", "Austin"]},
        },
        "scoring": {"base_score": 45, "skills": [], "junior_bonus": 10, "preferred_location_bonus": 5},
    }

    ai_job = {
        "id": "web:acct-1",
        "source": "Company Career Page",
        "title": "Junior Financial Analyst",
        "company": "Northwind Corp",
        "location": "Austin, TX",
        "work_mode": "Hybrid",
        "posted_date": "2026-11-20",
        "deadline": "2026-12-20",
        "salary": "$70,000 - $80,000",
        "experience": "0-2 years",
        "skills": ["Financial Modeling", "Excel", "SQL"],
        "summary": "Support quarterly forecasting and variance reporting.",
        "responsibilities": ["Build quarterly forecast models"],
        "requirements": ["Bachelor's in Finance or Accounting"],
        "category": "Finance & Accounting",
        "url": "https://careers.northwind.example/jobs/1",
        "match": {
            "score": 94,
            "confidence": "High",
            "priority": "1 - Strong Match (High Priority)",
            "reasons": ["Strong semantic match on financial modeling and entry-level scope"],
        },
    }

    # Verify AI match is preserved verbatim (never overwritten by fallback scoring)
    store1 = upsert_jobs_store(None, [ai_job], sample_profile, "2026-11-24T10:00:00+00:00")
    assert store1["meta"]["active_jobs"] == 1
    assert store1["jobs"][0]["match"]["score"] == 94
    assert store1["jobs"][0]["match"]["reasons"][0].startswith("Strong semantic match")

    # Verify fallback scoring works when match is omitted
    unscored_job = dict(ai_job, id="web:acct-2", title="Junior Finance Associate", company="Contoso", match=None)
    store_fb = upsert_jobs_store(None, [unscored_job], sample_profile, "2026-11-24T10:00:00+00:00")
    assert store_fb["jobs"][0]["match"]["score"] >= 70

    # Verify >30-day pruning + saved/applied archival + snapshot recovery
    old_unmarked = dict(ai_job, id="web:old1", company="Old Co 1", posted_date="2026-10-01")
    old_skipped = dict(ai_job, id="web:old2", company="Old Co 2", posted_date="2026-10-01")
    old_saved = dict(ai_job, id="web:old3", company="Old Co 3", posted_date="2026-10-01")
    old_applied = dict(ai_job, id="web:old4", company="Old Co 4", deadline="2026-11-20")
    t_entries = {
        "web:old2": {"status": "skipped", "updated_at": "2026-10-05T10:00:00+00:00"},
        "web:old3": {"status": "saved", "updated_at": "2026-10-10T10:00:00+00:00"},
        "web:old4": {"status": "applied", "updated_at": "2026-11-10T10:00:00+00:00", "applied_at": "2026-11-10"},
        "web:recovered": {
            "status": "applied",
            "updated_at": "2026-10-12T10:00:00+00:00",
            "applied_at": "2026-10-12",
            "snapshot": {"title": "Operations Specialist", "company": "Fabrikam", "url": "https://fabrikam.example/job/9"},
        },
    }
    store_prune = upsert_jobs_store(
        {"jobs": [old_unmarked, old_skipped, old_saved, old_applied]},
        [],
        sample_profile,
        "2026-11-24T10:00:00+00:00",
        t_entries,
    )
    by_id = {j["id"]: j for j in store_prune["jobs"]}
    assert "web:old1" not in by_id and "web:old2" not in by_id
    assert store_prune["meta"]["pruned_jobs"] == 2
    assert by_id["web:old3"]["status"] == "archived"
    assert by_id["web:old4"]["status"] == "archived"
    assert by_id["web:recovered"]["status"] == "archived" and by_id["web:recovered"]["title"] == "Operations Specialist"

    # Verify --ingest + HTTP micro-server endpoints on ephemeral port
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        d = tmp / "data"
        d.mkdir()
        p_prof = d / "profile.json"
        p_jobs = d / "jobs.json"
        p_track = d / "tracker.json"
        p_dash = tmp / "dashboard.html"
        p_in = tmp / "incoming.json"

        atomic_write_json(p_prof, sample_profile)
        atomic_write_json(p_in, [ai_job])
        p_dash.write_text('<html><script id="embedded-jobs" type="application/json">{}</script></html>', encoding="utf-8")

        ingested = ingest_jobs(p_in, p_prof, p_jobs, p_track, p_dash)
        assert ingested["meta"]["active_jobs"] == 1
        assert "Northwind Corp" in p_dash.read_text(encoding="utf-8")

        srv, _ = create_server(p_prof, p_jobs, p_track, p_dash, port=0)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            st = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=5).read().decode("utf-8"))
            assert st["ok"] is True and st["server_mode"] is True and st["has_connector"] is False

            def post_json(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}{path}",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=5) as r:
                        return r.status, json.loads(r.read().decode("utf-8"))
                except urllib.error.HTTPError as err:
                    return err.code, json.loads(err.read().decode("utf-8"))

            c1, b1 = post_json("/api/tracker", {"job_id": "web:acct-1", "status": "saved", "prepared_dir": "applications/2026-11-24-northwind"})
            assert c1 == 200 and b1["tracker"]["entries"]["web:acct-1"]["prepared_dir"] == "applications/2026-11-24-northwind"

            c_bad, _ = post_json("/api/tracker", {"job_id": "web:acct-1", "status": "bogus"})
            assert c_bad == 400

            c_scan, _ = post_json("/api/scan", {})
            assert c_scan == 400

            sc = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/scan/status", timeout=5).read().decode("utf-8"))
            assert sc["ok"] is True and sc["scan"]["running"] is False
        finally:
            srv.shutdown()
            srv.server_close()

    print("STORE_SELF_TEST_PASSED")


def main() -> None:
    parser = argparse.ArgumentParser(description="JobSearch local store engine and dashboard server")
    parser.add_argument("--profile", type=Path, default=DEFAULT_PROFILE)
    parser.add_argument("--jobs", type=Path, default=DEFAULT_JOBS_JSON)
    parser.add_argument("--tracker", type=Path, default=DEFAULT_TRACKER)
    parser.add_argument("--dashboard", type=Path, default=DEFAULT_DASHBOARD)
    parser.add_argument("--ingest", type=Path, default=None, help="Ingest AI/connector job JSON and sync dashboard")
    parser.add_argument("--mark-prepared", type=str, default=None, help="Record prepared_dir for a job_id in tracker.json")
    parser.add_argument("--dir", dest="prepared_dir", type=str, default=None, help="Relative path used with --mark-prepared")
    parser.add_argument("--sync-only", action="store_true", help="Sync data/jobs.json into dashboard.html embedded snapshot")
    parser.add_argument("--export-csv", type=Path, default=None, help="Export data/jobs.json to CSV")
    parser.add_argument("--serve", action="store_true", help="Start local 127.0.0.1 dashboard server")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--self-test", action="store_true", help="Run built-in unit and HTTP server tests")
    args = parser.parse_args()

    if args.self_test:
        run_self_test()
        return

    if args.mark_prepared:
        if not args.prepared_dir:
            raise SystemExit("--mark-prepared requires --dir <relative-path>")
        tracker = load_tracker(args.tracker)
        jobs_store = load_jobs_store(args.jobs)
        match_job = next((j for j in jobs_store.get("jobs", []) if j.get("id") == args.mark_prepared), None)
        snap = {k: match_job.get(k, "") for k in SNAPSHOT_FIELDS} if match_job else None
        existing_status = (tracker.get("entries", {}).get(args.mark_prepared) or {}).get("status") or "saved"
        update_tracker_entry(tracker, args.mark_prepared, existing_status, snap, now_local_iso(), prepared_dir=args.prepared_dir)
        atomic_write_json(args.tracker, tracker)
        logger.info("Marked %s as prepared (%s)", args.mark_prepared, args.prepared_dir)
        return

    if args.ingest:
        store = ingest_jobs(args.ingest, args.profile, args.jobs, args.tracker, args.dashboard)
        if args.export_csv:
            export_csv(store, args.export_csv)
        return

    if args.serve:
        serve_dashboard(args.profile, args.jobs, args.tracker, args.dashboard, port=args.port, open_browser=not args.no_browser)
        return

    if args.sync_only:
        store = load_jobs_store(args.jobs)
        if not args.tracker.exists():
            atomic_write_json(args.tracker, load_tracker(args.tracker))
        sync_dashboard_html(args.dashboard, store)
        if args.export_csv:
            export_csv(store, args.export_csv)
        return

    parser.print_help()


if __name__ == "__main__":
    main()
