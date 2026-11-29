---
name: prepare
description: >
  Generate tailored job application kits (gap analysis, CV tailoring points,
  and cover letter) in applications/ for jobs marked Saved in data/tracker.json
  or for a specific job chosen by the user.
---

# JobSearch Prepare (`/job-search:prepare`)

Turn saved job opportunities into concrete, truthful, role-specific application kits without fabricating experience.

Respond in the user's language, and write the generated `cover-letter.md` and `cv-tailoring.md` in the **language of the target job posting** (unless the user explicitly requests another language).

---

## Step 1: Load Workspace State & Select Target Job(s)

Read in the current working directory:
- `data/profile.json` (if missing or `"setup_completed"` is not `true`, stop and ask the user to run `/job-search:setup` first)
- `data/jobs.json`
- `data/tracker.json`

Determine which job(s) to prepare:
1. **Explicit target:** If the user specified a job title, company, job ID, or direct URL, prepare that job (if given a public URL not yet in `jobs.json`, read it legally without bypassing any gates).
2. **Default queue (from dashboard triage):** Find entries in `data/tracker.json` with `"status": "saved"` that do not yet have a `"prepared_dir"`.
   - If more than 3 unprepared saved jobs exist, list them and ask whether to prepare the top 1–3 now or specific ones (avoid burning time generating 20 kits at once without confirmation).
   - If **no** saved jobs exist yet, stop cleanly and guide the user: open `dashboard.bat` / `./dashboard.sh`, mark favorites with **`★ Saved`**, and run `/job-search:prepare` again (or name any listing from `data/jobs.json` to prepare immediately).

Read the user's full CV from `profile.json["candidate"]["cv_path"]` if available and readable. If no CV file is attached, use `profile.json` and explicitly note that linking a CV file via `/job-search:setup` will sharpen tailoring.

---

## Step 2: Generate the Application Kit

For each selected job, create folder:
`applications/<YYYY-MM-DD>-<company-slug>-<role-slug>/`

Write three concise, high-signal files:

### 1. `gap-analysis.md`
- **Role Snapshot:** Title, company, location, link, match score.
- **Verified Strengths:** Exact skills, projects, and achievements from the user's CV that directly answer the job's requirements.
- **Honest Gaps & Risks:** Requirements from the job posting that are missing or weaker in the CV.
- **Interview Prep Angles:** 3–5 concrete questions likely to come up and how to address each gap honestly using adjacent real experience.

### 2. `cv-tailoring.md`
- **Tailored Summary (3–4 lines):** Positioned directly for this role.
- **Prioritized Skills Order:** Which real skills from the user's CV to surface first (and any ATS keywords already truthfully backed by their experience).
- **Experience / Project Bullet Refinements:** Before/after suggestions showing how to frame existing accomplishments to emphasize relevance to this role.
- **Strict Anti-Fabrication Rule:** NEVER invent employers, titles, degrees, certifications, tools the user hasn't used, or fake metrics.

### 3. `cover-letter.md`
- **Main Cover Letter (180–250 words):** Plain, specific, grounded in 2 real achievements connected to the company's actual needs. Avoid cliché AI filler ("I am thrilled to apply...", "passionate self-starter").
- **Short Recruiter / Email Note (3–4 sentences):** Ready to paste into email or portal message boxes.

---

## Step 3: Record Prepared Path in `data/tracker.json`

For each prepared job that has an `id` in `data/jobs.json`, register its folder atomically using `store.py` (do NOT hand-edit `data/tracker.json`):
- Windows: `python scripts\store.py --mark-prepared "<job_id>" --dir "applications/<folder-name>"`
- macOS/Linux: `python3 scripts/store.py --mark-prepared "<job_id>" --dir "applications/<folder-name>"`

This displays the **`✦ Prepared`** badge and kit path inside `dashboard.html`.

---

## Step 4: Present Actionable Handoff

Summarize for each prepared job:
- Clickable links to `gap-analysis.md`, `cv-tailoring.md`, and `cover-letter.md`
- The single strongest selling point and the single biggest gap to be ready for before submitting.
- Remind the user to click **`✓ Applied`** in the dashboard after submitting their application so it is permanently protected in `data/tracker.json`.
