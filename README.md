# Domain Checker Pro v3

Flask-based domain monitoring web app built on the Workbook → Sheet → Domain architecture.
Excel files are used as the primary database. No external DB required.

---

## What's New in v3

### Feature 1 — Sub-account Column
Detects and displays which group/sub-account a domain belongs to.

**Two detection strategies are supported:**

**Strategy A – Column-based detection**
If the source Excel file has a dedicated column with any of these headers:
- `Sub-account`, `Sub account`, `Sub_account`, `Subaccount`
- `Group`, `Team`, `Account`, `Campaign`, `Client`

...the value from that column is mapped directly to the canonical `sub_account` field.

**Strategy B – Section-row propagation**
If the Excel file uses section/group label rows between data rows (a common pattern in manually maintained spreadsheets):

```
ILO APAC B2C & Hype          ← section label row
domain1.com
domain2.com
ILO APAC SG Blast 2          ← next section label
domain3.com
```

The importer detects these rows (few cells filled, no domain value, plausible label text) and propagates the label as the `sub_account` value to all domain rows below it until the next section label.

**Result:** The `sub_account` column is shown in the UI as "Sub-account" with a styled badge.

---

### Feature 2 — Light / Dark Mode Toggle
A theme toggle button (☀️/🌙) appears in the sidebar header.

- Clicking it switches between dark and light themes instantly.
- The preference is stored in `localStorage` under the key `dc_theme`.
- On next page load, the saved theme is applied before any render (no flash).
- All UI areas (sidebar, top bar, table, pills, panels, modals, forms) support both themes.
- The Callbox brand navy (`#063060`) is used as the sidebar background in light mode for a professional, on-brand look.

---

### Feature 3 — Callbox Brand Color System
The full UI color system is derived from the Callbox Brand Guidelines:

| Role               | Dark Mode Value | Light Mode Value |
|--------------------|-----------------|------------------|
| Primary Blue       | `#196ED9`       | `#196ED9`        |
| Navy               | `#063060`       | `#063060`        |
| Teal accent        | `#218FA6`       | `#218FA6`        |
| Good / Green       | `#14B37D`       | `#14B37D`        |
| Warning / Yellow   | `#FFCA09`       | `#FFCA09`        |
| Bad / Orange-Red   | `#F76823`       | `#F76823`        |
| Purple (sub-acct)  | `#8754A1`       | `#8754A1`        |

Typography uses **Inter** and **DM Sans** (Callbox primary fonts), loaded from Google Fonts.
All theme tokens are CSS custom properties (`--bg-base`, `--accent-teal`, etc.) defined on
`[data-theme="dark"]` and `[data-theme="light"]` selectors.

---

### Feature 4 — Smarter URL Import Naming
Previously, importing from a URL always showed the workbook as "Import".

**Now the workbook name is resolved in priority order:**

1. **Content-Disposition header** — if the server returns a `filename=` value, it is used.
   Both the RFC 5987 `filename*=UTF-8''...` and plain `filename="..."` formats are parsed.
2. **Google Sheets derivation** — if the URL is a Google Sheets link, the spreadsheet ID
   is used to form a meaningful name like `google_sheet_1BxiMVs0`.
3. **Final resolved URL path** — the filename segment of the final URL (after redirects)
   is extracted and cleaned.
4. **Original URL path** — fallback to the filename from the original URL.
5. **Sensible fallback** — `imported_workbook` (never the generic "Import").

All extracted names are sanitized (special chars → `_`, max 60 chars, trimmed).

---

## Project Structure

```
domain_checker_v3/
├── app.py                          # Flask entry point
├── requirements.txt
├── data/                           # Excel workbooks + registry.json (auto-created)
├── routes/
│   ├── api_routes.py               # All JSON API endpoints
│   └── page_routes.py              # HTML page routes
├── services/
│   ├── workbook_service.py         # ★ Main service (updated in v3)
│   └── scan_service.py             # DNS/IP scanning (unchanged)
├── utils/
│   ├── domain_utils.py             # Domain normalization
│   └── ip_utils.py                 # IP helpers
├── templates/
│   └── index.html                  # ★ Updated in v3 (sub-account col, theme toggle)
└── static/
    ├── style.css                   # ★ Full Callbox brand CSS + dark/light tokens
    └── app.js                      # ★ Updated in v3 (theme, sub-account render)
```

---

## Deploy via WinSCP → Server (192.168.50.60)

### Step 1 — Upload files with WinSCP
In WinSCP, connect to `root@192.168.50.60` and upload the entire `domain_checker_v3/`
folder into `/dashboard/domain-checker/`.

```
Local:   C:\Users\loreto\Domain Checker\domain_checker_v3\
Remote:  /dashboard/domain-checker/
```

### Step 2 — First-time server setup (run once)
Open a terminal on the server (WinSCP → Commands → Open Terminal) and run:

```bash
cd /dashboard/domain-checker
chmod +x install.sh
./install.sh
```

This creates the venv, installs all dependencies, and registers the app with PM2.

### Step 3 — Access the app
Open your browser and go to:

```
http://192.168.50.60:3055
```

---

### Day-to-day: redeploy after file changes
After uploading updated files via WinSCP, restart the service:

```bash
cd /dashboard/domain-checker
./start.sh
```

Or directly with PM2:

```bash
pm2 restart domain-checker
pm2 logs domain-checker
```

---

### Port
The app runs on **port 3055** (`DC_PORT` env var overrides it if needed).

---

## Local Development

### Requirements
- Python 3.10+
- pip

### Install

```bash
cd domain_checker_v3
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

pip install -r requirements.txt
```

### Run

```bash
python app.py
```

Open `http://localhost:3055` in your browser.

---

## Testing the New Features

### Sub-account — Column layout
Prepare an Excel file with a column header like `Group` or `Sub-account` alongside a `Domain` column.
Import it — the sub-account values will be mapped and displayed.

### Sub-account — Section-row layout
Prepare an Excel file where team names appear as standalone rows above blocks of domains:
```
ILO APAC B2C & Hype
domain1.com
domain2.com
ILO CS NAM
domain3.com
```
Import it — each domain will inherit the sub-account label from its preceding section row.

### Theme toggle
Click the ☀️ button in the top-left sidebar. The UI switches to light mode.
Refresh the page — it stays in light mode (persisted in localStorage).
Click 🌙 to return to dark mode.

### URL import naming
Paste a Google Sheets export URL or a direct `.xlsx` URL.
The workbook name shown in the sidebar should now be derived from the actual file/sheet name,
not the generic "Import".

---

## API Reference (unchanged from v2)

| Method | Endpoint                        | Description                    |
|--------|---------------------------------|--------------------------------|
| GET    | `/api/workbooks`                | List all workbooks             |
| DELETE | `/api/workbooks/<id>`           | Remove a workbook              |
| GET    | `/api/domains`                  | List domains (paginated)       |
| POST   | `/api/domains`                  | Add + scan a domain            |
| POST   | `/api/scan/sheet`               | Scan all in current sheet      |
| POST   | `/api/scan/selected`            | Scan selected domains          |
| GET    | `/api/scan/progress`            | Poll scan progress             |
| GET    | `/api/search?q=`                | Global search across workbooks |
| POST   | `/api/import/upload`            | Upload Excel file              |
| POST   | `/api/import/url`               | Import from URL                |
| GET    | `/api/export/<id>`              | Download workbook as xlsx      |
| GET    | `/api/stats`                    | Domain stats                   |
