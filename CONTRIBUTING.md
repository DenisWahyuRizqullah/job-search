# Contributing to `job-search-plugin`

Thank you for helping improve `job-search-plugin`!

## Guiding Principles

1. **Keep `base/` universal:** Never hardcode specific industries, countries, cities, or personal data inside `base/` or `skills/`.
2. **Zero runtime dependencies:** `base/scripts/store.py` uses Python 3.10+ standard library only, and `base/dashboard.html` uses vanilla HTML/CSS/JS only.
3. **English JSON schema & UI:** Keep JSON keys, standardized status/confidence labels, and `base/dashboard.html` text in English so connectors and tests stay interoperable. Skills instruct agents to chat in the user's own language automatically.
4. **Strict ToS & anti-bypass ethics:** Optional portal connectors must only access public endpoints or feeds. Never add CAPTCHA bypasses, anti-bot evasion, or credential scraping.
5. **Protect user privacy:** Never commit real CVs, personal profiles, or personal job/tracker dumps.

## Adding an Optional Connector

Place region- or industry-specific fetch scripts under `examples/<region-or-domain>-connector/` with:
- A standalone script accepting `--profile <path> --out <path>` and writing a JSON list of job objects matching the `store.py` schema.
- An offline `--self-test` flag that validates parsing/filtering helpers without network calls.
- A short `README.md` showing the exact `optional_connector_cmd` line to paste into `data/profile.json`.

## Running Checks Before Opening a PR

All checks must pass before submitting changes:

```bash
python base/scripts/store.py --self-test
python examples/indonesia-tech-connector/scan_id_tech.py --self-test
node base/tests/test_dashboard.mjs
```
