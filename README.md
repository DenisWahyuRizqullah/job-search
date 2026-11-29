# `job-search` — Local-First AI Job Search Agent Plugin

A zero-dependency, multi-agent plugin that turns any folder on your machine into a private, closed-loop job search workspace: **CV-first `/setup`**, **semantic AI `/scan`** into a local Swiss-grid dashboard, and **tailored `/prepare` application kits** — for **any field** (tech, finance, design, marketing, operations, healthcare, and more) and **any region**.

```text
  Plugin Repo (read-only, reusable)            Your Personal Workspace (private, local)
  ──────────────────────────────────           ────────────────────────────────────────
  skills/                                      data/
    ├── setup/SKILL.md     ── copies base/ ──▶   ├── profile.json   (your CV & criteria)
    ├── scan/SKILL.md      ── --ingest ──────▶   ├── jobs.json      (active + archived)
    └── prepare/SKILL.md   ── --mark-prepared ─▶ └── tracker.json   (Saved/Applied/Skipped)
  base/                                        scripts/store.py     (stdlib store & server)
    └── clean templates                        dashboard.html       (local Swiss-grid UI)
                                               applications/        (tailored kits)
```

---

## Features

- **Universal & Field-Agnostic:** Dynamic location and category filters in `dashboard.html` adapt automatically to your `jobs.json` — zero hardcoded industries or cities.
- **Closed-Loop Workflow:**
  1. `/job-search:setup` — Bootstraps `base/` into your chosen folder, reads your CV (or runs a quick interview), and writes `data/profile.json`.
  2. `/job-search:scan` — Searches your preferred portals with your AI agent, scores each match semantically, and safely merges listings via `scripts/store.py --ingest`.
  3. **Local Dashboard** (`dashboard.bat` / `./dashboard.sh`) — Browse and triage jobs in **Index Ledger (`A1`)** or **Tabular Matrix (`1C`)** views, with real-time atomic persistence to `data/tracker.json`.
  4. `/job-search:prepare` — Reads your `★ Saved` jobs + CV and generates honest, role-specific `gap-analysis.md`, `cv-tailoring.md`, and `cover-letter.md` kits in `applications/`, updating the dashboard with a **`✦ Prepared`** badge.
- **Safe Data Lifecycle:** Listings older than `days_back` (default 30 days) are auto-pruned **unless** marked `★ Saved` or `✓ Applied`, which are permanently archived and recoverable from `tracker.json` snapshots.
- **Zero External Dependencies:** Requires only **Python 3.10+** (standard library) and a modern browser. No `pip install`, no `npm install`, no cloud database.
- **Privacy by Default:** `base/.gitignore` automatically ignores `data/profile.json`, `data/jobs.json`, `data/tracker.json`, and `applications/`.

---

## Installation

### Option 1 — Antigravity (`agy`)

Install directly from GitHub:

```bash
agy plugin install https://github.com/your-username/job-search-plugin
```

Or clone manually into your Antigravity plugins folder:

```bash
git clone https://github.com/your-username/job-search-plugin.git ~/.gemini/config/plugins/job-search
```

*(Windows PowerShell)*:

```powershell
git clone https://github.com/your-username/job-search-plugin.git "$env:USERPROFILE\.gemini\config\plugins\job-search"
```

### Option 2 — Claude Code

This repository includes `.claude-plugin/plugin.json` alongside `skills/`. Add it as a local plugin directory or marketplace repo:

```bash
git clone https://github.com/your-username/job-search-plugin.git
claude --plugin-dir ./job-search-plugin
```

### Option 3 — Cursor, Codex, Gemini CLI, or Other `SKILL.md` Agents

Clone the repository and point your agent's skill loader to the `skills/` folder (keep the `base/` sibling folder intact so `skills/setup/SKILL.md` can copy it automatically):

```bash
git clone https://github.com/your-username/job-search-plugin.git
```

---

## Quickstart

1. **Create and open your personal workspace folder** (kept separate from the plugin repo):

   ```bash
   mkdir ~/MyJobSearch && cd ~/MyJobSearch
   ```

2. **Initialize your profile:**
   Run **`/job-search:setup`** in your AI agent. Drop your CV path (PDF/DOCX/MD) or answer 3–4 quick questions.

3. **Run your first scan & launch the dashboard:**
   Run **`/job-search:scan`** in your AI agent, then open the local dashboard:
   - **Windows:** double-click `dashboard.bat` (or run `.\dashboard.bat`)
   - **macOS / Linux:** run `./dashboard.sh`

   Open `http://127.0.0.1:8765/dashboard.html` and triage listings with **`★ Save`**, **`✓ Applied`**, or **`× Skip`**.

4. **Generate tailored application kits:**
   Run **`/job-search:prepare`** to generate `gap-analysis.md`, `cv-tailoring.md`, and `cover-letter.md` for your `★ Saved` jobs.

---

## Optional Portal Connectors

By default, `/job-search:scan` is 100% AI-native (the dashboard's top button copies `/job-search:scan` to your clipboard). If you also want one-click script fetching from inside the browser (**`↻ Scan Now`**), see the optional example in [`examples/indonesia-tech-connector/`](examples/indonesia-tech-connector/README.md).

---

## Verification & Tests

Run the built-in zero-dependency test suites from the repository root:

```bash
python base/scripts/store.py --self-test
python examples/indonesia-tech-connector/scan_id_tech.py --self-test
node base/tests/test_dashboard.mjs
```

---

## Contributing & License

Contributions (skill improvements, UI fixes, or regional optional connectors) are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).

Released under the [MIT License](LICENSE).
