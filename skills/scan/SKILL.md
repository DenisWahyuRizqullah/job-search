---
name: scan
description: >
  Search and semantically score active job listings against data/profile.json,
  safely merge results via scripts/store.py --ingest (auto-pruning >30-day
  unmarked listings while protecting saved/applied jobs in data/tracker.json),
  and guide the user to view results in the local dashboard.
---

# JobSearch Scan (`/job-search:scan`)

Discover active, verified job listings matching the user's personalized `data/profile.json`, score each match semantically, and merge them safely into `data/jobs.json` + `dashboard.html`.

Respond in the user's language, while keeping all ingested JSON schema keys and standardized metadata in **English** (`"Not specified"`, `"High"`, `"Medium"`, `"Low"`, `"1 - Strong Match (High Priority)"`, etc.).

---

## Step 1: Mandatory Setup Guard

Read `data/profile.json` in the current working directory.
- If `data/profile.json` does not exist, OR `"setup_completed"` is not `true`, OR `search.target_roles` is empty:
  - **STOP immediately.** Do not run any web search or modify any files.
  - Clearly tell the user that their profile is not configured yet and instruct them to run **`/job-search:setup`** first.

Also inspect `candidate.cv_path` (if set and readable) for richer semantic matching.

---

## Step 2: Discover & Verify Active Listings

1. **Optional Connector (Only If Configured):**
   - If `profile.json["optional_connector_cmd"]` is non-empty and the user wants fast bulk fetching, run it (or run AI discovery alongside it).
2. **AI-Guided Discovery:**
   - Search across `portals.primary` and `portals.additional` (plus direct company career pages / public ATS boards when relevant) targeting `search.target_roles`, `search.backup_roles`, and `search.locations.preferred`.
   - Enforce the user's constraints strictly:
     - Active listings posted within `search.days_back` days (relative to today's date).
     - Within `locations.preferred` (or matching accepted `work_modes` such as `Remote`), rejecting `locations.excluded`.
     - Exclude roles matching `search.exclude_title_keywords` or requiring more than `search.max_experience_years` years of experience.
3. **Strict Anti-Bypass & Verification Rules:**
   - **Never bypass** CAPTCHAs, anti-bot challenges (e.g., Cloudflare Turnstile), or login walls. If a portal blocks direct access, skip it gracefully and move to accessible public pages/search results.
   - **Never fabricate** listings, company names, salaries, posting dates, or URLs. Every ingested job MUST have a verified, direct `https://` URL observed during this session.

---

## Step 3: Semantic Evaluation & JSON Structuring

For every verified job, create a clean object in an English-schema temporary file `.scan_incoming.tmp.json`:

```json
[
  {
    "id": "source:unique-slug-or-id",
    "source": "Portal or Company Name",
    "title": "Exact Job Title",
    "company": "Company Name",
    "location": "City, Region/Country",
    "work_mode": "On-site | Hybrid | Remote | Not specified",
    "job_type": "Full-time | Contract | Internship | Part-time",
    "posted_date": "YYYY-MM-DD",
    "deadline": "YYYY-MM-DD or Not specified",
    "salary": "Salary string or Not specified",
    "experience": "e.g. Fresh Graduate / 0-2 years",
    "skills": ["Skill 1", "Skill 2"],
    "summary": "1-2 concise sentences summarizing the role",
    "responsibilities": ["Clear bullet 1", "Clear bullet 2"],
    "requirements": ["Clear requirement 1", "Clear requirement 2"],
    "category": "Domain-appropriate category (e.g. Finance, Marketing, Software Engineering)",
    "url": "https://direct-verified-job-url",
    "match": {
      "score": 88,
      "confidence": "High | Medium | Low",
      "priority": "1 - Strong Match (High Priority) | 2 - Good Match | 3 - General Match",
      "reasons": [
        "Concrete overlap referencing actual profile/CV experience",
        "Location / experience level alignment"
      ]
    }
  }
]
```

**Scoring Rubric:**
- `High` confidence: full job description observed + >= 2 verified skill/experience overlaps + clear seniority fit.
- `Medium` confidence: partial description or moderate overlap.
- `Low` confidence: sparse listing details or stretch/backup role.
- Keep `responsibilities` and `requirements` crisp (max 12 bullets each) so the dashboard reads cleanly.

---

## Step 4: Safe Ingestion via `scripts/store.py` (Never Overwrite `jobs.json` Directly)

1. Run the workspace store engine to safely upsert, preserve your AI-computed `match` scores, prune unmarked/`skipped` jobs older than `days_back`, archive protected `saved`/`applied` jobs from `data/tracker.json`, and sync `dashboard.html`:
   - Windows: `python scripts\store.py --ingest .scan_incoming.tmp.json`
   - macOS/Linux: `python3 scripts/store.py --ingest .scan_incoming.tmp.json`
2. Delete `.scan_incoming.tmp.json` after ingestion succeeds.
3. **Never touch or overwrite `data/tracker.json` manually** during `/scan`.

---

## Step 5: Report & Dashboard Launch Guidance

1. Report the exact counts printed by `store.py` (`total`, `active`, `new`, `archived`, `pruned`) and list the top 5–10 highest-scoring new listings with clickable links.
2. Guide the user clearly to open the interactive dashboard:
   - **Windows:** double-click `dashboard.bat` (starts local server at `http://127.0.0.1:8765/dashboard.html` with `● Disk Sync`).
   - **macOS / Linux:** run `./dashboard.sh` (or `python3 scripts/store.py --serve`).
3. Remind the user: click **`★ Saved`** on promising listings in the dashboard, then run **`/job-search:prepare`** to generate tailored CV suggestions and cover letters.
