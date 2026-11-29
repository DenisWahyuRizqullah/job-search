---
name: setup
description: >
  Initialize or update a personal JobSearch workspace. Copies the clean base/
  template into the current directory if missing, extracts a draft profile from
  the user's CV (or quick interview for any tech or non-tech field), writes
  data/profile.json, and prepares the workspace for /job-search:scan.
---

# JobSearch Setup (`/job-search:setup`)

Guide the user through fast, CV-first workspace initialization (or targeted profile updates) for **any job field** (technical or non-technical) and **any region**.

Respond in the user's language, while writing all JSON keys, schema fields, and standardized metadata in **English**.

---

## Step 1: Bootstrap the Workspace (`base/`)

Check whether the current working directory already contains:
- `dashboard.html`
- `scripts/store.py`
- `data/profile.json`

If any of these are missing:
1. Locate the plugin root directory as the **grandparent folder of this `SKILL.md` file** (`<plugin_root>/skills/setup/SKILL.md` → `<plugin_root>/base/`).
2. Copy the contents of `<plugin_root>/base/` into the current working directory.
3. **Never overwrite existing personal state:** if `data/tracker.json`, `data/jobs.json`, `data/profile.json`, or `applications/` already exist in the current directory, preserve them untouched.
4. On macOS/Linux, ensure `dashboard.sh` is executable (`chmod +x dashboard.sh`).

---

## Step 2: Detect Fresh Setup vs Profile Update

Read `data/profile.json`.
- If `"setup_completed": true` and `search.target_roles` is non-empty:
  - Summarize the current profile in 4–5 bullet points (candidate, target roles, locations, portals, `days_back`).
  - Ask what specific section the user wants to update instead of repeating the full interview.
- Otherwise, proceed to Step 3.

---

## Step 3: CV-First Onboarding (Target < 90 Seconds)

1. **Ask for CV or Background First:**
   - Invite the user to provide the local file path to their CV/resume (PDF, DOCX, Markdown, or TXT) — or paste a short summary if they don't have a CV file ready.
   - If a file path is provided, read it and extract:
     - `candidate.name`, `candidate.cv_path`, `candidate.education`, `candidate.experience_summary[]`, `candidate.languages[]`
     - `search.skills_and_competencies[]` (adapt naturally to the user's actual field — e.g., Accounting, Nursing, Marketing, Supply Chain, Design, or Software Engineering).
2. **Ask Only 3–4 Focused Confirmation Questions** (batch them cleanly — do not drag out a 15-question interrogation):
   - **Target Roles & Experience Level:** Confirm/adjust `target_roles[]`, optional `backup_roles[]`, `max_experience_years`, and any `exclude_title_keywords[]` (e.g., `"senior"`, `"manager"`).
   - **Locations & Work Mode:** Preferred cities/regions/countries (`locations.preferred[]`), excluded locations (`locations.excluded[]`), and accepted work modes (`On-site`, `Hybrid`, `Remote`).
   - **Job Portals & Window:** Preferred portals (`portals.primary[]`, `portals.additional[]`, e.g., LinkedIn, regional job sites, company ATS pages) and search window (`days_back`, default `30`).
   - *(Optional)* Only mention `optional_connector_cmd` if the user explicitly asks about static portal scrapers.

---

## Step 4: Write `data/profile.json` & Verify

1. Write the confirmed configuration to `data/profile.json` matching the English schema v1, setting `"setup_completed": true`.
   - Keep `scoring.skills` optional (fill simple regex patterns + weights only if helpful, or leave `[]` so `store.py` falls back to `search.skills_and_competencies` and `/job-search:scan` scores semantically).
2. Run a quick integrity check:
   - Windows: `python scripts\store.py --sync-only`
   - macOS/Linux: `python3 scripts/store.py --sync-only`
3. Confirm setup is complete, show the clickable link to `data/profile.json`, and clearly tell the user the next step:
   - Run **`/job-search:scan`** to discover and score active job listings.

---

## Guardrails

- **Never fabricate CV facts** when extracting `candidate` details.
- **Never commit or expose PII:** confirm `.gitignore` is present in the workspace root so personal `data/*.json` and `applications/` stay private.
- **Do not run a live job scan during `/setup`** unless the user explicitly asks to proceed immediately.
