# Indonesia Public-Portal Connector (Optional Example)

This optional zero-dependency Python script fetches active public listings from **Kalibrr**, **Dealls**, and **Jobstreet Indonesia** using the search criteria stored in your personal `data/profile.json`.

> **Note:** The core plugin (`base/`) is 100% region- and field-agnostic and works without any connector scripts via `/job-search:scan`. Install this connector **only** if you search Indonesian portals and want a fast bulk fetch or the one-click **`↻ Scan Now`** button inside `dashboard.html`.

## How to Enable

1. Copy `scan_id_tech.py` into your personal workspace's `scripts/` folder:

   ```text
   your-job-search-workspace/
   └── scripts/
       ├── store.py
       └── scan_id_tech.py
   ```

2. Open your personal `data/profile.json` and set `optional_connector_cmd`:

   - **Windows:**
     ```json
     "optional_connector_cmd": "python scripts/scan_id_tech.py --profile {profile} --out {out}"
     ```
   - **macOS / Linux:**
     ```json
     "optional_connector_cmd": "python3 scripts/scan_id_tech.py --profile {profile} --out {out}"
     ```

3. Start the dashboard (`dashboard.bat` or `./dashboard.sh`). The top-bar scan button automatically switches from **`↻ Copy /scan`** to **`↻ Scan Now`**.

## Manual CLI Usage

```bash
python scripts/scan_id_tech.py --profile data/profile.json --out .scan_incoming.tmp.json
python scripts/store.py --ingest .scan_incoming.tmp.json
```

## Offline Self-Test

```bash
python scan_id_tech.py --self-test
```
