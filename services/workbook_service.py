"""
services/workbook_service.py
Manages the Workbook → Sheet hierarchy.

Each uploaded Excel file becomes ONE WORKBOOK stored as its own .xlsx file
in DATA_FOLDER. Workbooks are NEVER merged. Sheets within a workbook are
preserved exactly as uploaded.

v3 additions:
- sub_account column detection (column-based AND section-row-based)
- smarter URL import workbook naming (Content-Disposition, URL path, Google Sheets)

v3.1 additions:
- Multi-domain-column support: a single sheet may have BOTH a "main domains"
    column AND a "subdomain" column (or any combination of domain-like headers).
- For each data row, every detected domain column is checked independently.
    A separate output record is created for each non-empty domain cell.
- New canonical column: domain_type  ("main domain" | "subdomain" | "domain")
    The type is derived from the source column header.
- Duplicate detection is per-domain value (unchanged logic).
- Section-label sub-account propagation updated to use the first domain col
    for the emptiness check (unchanged behaviour for single-col sheets).

v3.2 additions:
- Canonical columns for hosting metadata: hosting_provider and hosting_ptr.
"""
from __future__ import annotations

import io
import json
import os
import re
from urllib import request as urllib_request, error as urllib_error, parse as urllib_parse
from datetime import datetime
from typing import Any, Optional

import openpyxl
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment

from utils.domain_utils import normalize_domain

# ─── Canonical column list ─────────────────────────────────────────────────────
CANONICAL_COLUMNS = [
    "domain", "domain_type", "sub_account", "domain_status", "domain_blacklist",
    "ip", "ip_type", "hosting_provider", "hosting_ptr", "ip_blacklist", "note",
    "spf", "dkim", "dmarc", "dns_record_published",
    "usage", "domain_created", "domain_age_year",
    "domain_age_legitimacy", "domain_age_reason",
    "domain_reputation", "last_scanned", "scan_status",
]

# ─── Domain column header aliases ─────────────────────────────────────────────
# Maps every recognised domain-header text → canonical domain_type label.
# Headers that look "primary" (main, root) map to "main domain".
# Headers that look "secondary" (sub, child) map to "subdomain".
# Generic headers (domain, website, host …) map to "domain".
DOMAIN_HEADER_TYPE_MAP: dict[str, str] = {
    # ── main / primary
    "main domain":   "main domain",
    "main domains":  "main domain",
    "primary domain":"main domain",
    "root domain":   "main domain",
    "base domain":   "main domain",
    # ── sub / child
    "subdomain":     "subdomain",
    "subdomains":    "subdomain",
    "sub domain":    "subdomain",
    "sub domains":   "subdomain",
    "sub-domain":    "subdomain",
    "sub-domains":   "subdomain",
    # ── generic  (normalised to "domain" so the UI shows something clean)
    "domain":        "domain",
    "domains":       "domain",
    "website":       "domain",
    "websites":      "domain",
    "host":          "domain",
    "hostname":      "domain",
    "url":           "domain",
    "urls":          "domain",
}

# ─── Sub-account header aliases ───────────────────────────────────────────────
# These header names are treated as the sub-account column in imports.
SUB_ACCOUNT_HEADER_ALIASES = {
    "sub-account", "sub_account", "sub account",
    "subaccount", "group", "team", "account",
    "campaign", "client", "sub-accounts",
}

# Light in-memory read cache
_SHEET_READ_CACHE: dict[tuple[str, str, int], list[dict]] = {}


def _invalidate_sheet_cache(filepath: str, sheet_name: str | None = None):
    for key in list(_SHEET_READ_CACHE.keys()):
        fp, sh, _mtime = key
        if fp == filepath and (sheet_name is None or sh == sheet_name):
            _SHEET_READ_CACHE.pop(key, None)


def _header_style(cell):
    cell.font = Font(bold=True, color="FFFFFF")
    cell.fill = PatternFill("solid", fgColor="063060")
    cell.alignment = Alignment(horizontal="center")


# ─────────────────────────────────────────────────────────────────────────────
# URL / Google Sheets helpers
# ─────────────────────────────────────────────────────────────────────────────

def _convert_google_sheets_url(url: str) -> str:
    """Convert a Google Sheets /edit (or /view) URL to a downloadable .xlsx export URL."""
    if "docs.google.com/spreadsheets/d/" not in url:
        return url
    try:
        parts = url.split("/d/")
        if len(parts) < 2:
            return url
        rest = parts[1]
        sheet_id = rest.split("/")[0].strip()
        if not sheet_id:
            return url
        return f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=xlsx"
    except Exception:
        return url


def _extract_workbook_name_from_url(url: str, response_headers, final_url: str) -> str:
    """
    Determine a human-friendly workbook name for a URL import.

    Priority order:
      1. Content-Disposition header filename
      2. Google Sheets spreadsheet title (from title tag of the original URL) — not attempted
         here since we only get the xlsx blob, but we can derive from /d/{id}
      3. Filename from the final resolved URL path
      4. Filename from the original URL path (before redirects)
      5. Sensible fallback based on source type

    Returns a clean name (no extension, no path characters).
    """
    # ── 1. Content-Disposition ─────────────────────────────────────────────
    content_disp = response_headers.get("Content-Disposition", "")
    if content_disp:
        # Try RFC 5987 extended syntax:  filename*=UTF-8''name.xlsx
        m = re.search(r"filename\*\s*=\s*['\"]?(?:UTF-8'')?([^;\"'\r\n]+)", content_disp, re.IGNORECASE)
        if m:
            name = urllib_parse.unquote(m.group(1).strip())
            name = os.path.splitext(name)[0]
            name = _sanitize_name(name)
            if name and name.lower() not in ("", "export", "import", "download", "file"):
                return name

        # Plain filename= parameter
        m = re.search(r'filename\s*=\s*["\']?([^;"\'\r\n]+)', content_disp, re.IGNORECASE)
        if m:
            name = urllib_parse.unquote(m.group(1).strip().strip('"\''))
            name = os.path.splitext(name)[0]
            name = _sanitize_name(name)
            if name and name.lower() not in ("", "export", "import", "download", "file"):
                return name

    # ── 2. Google Sheets – derive name from spreadsheet URL ───────────────
    # We can't fetch the HTML title without an extra request, but we can use
    # "google_sheet_{short_id}" as a meaningful fallback.
    original_is_gsheets = "docs.google.com/spreadsheets/d/" in url
    if original_is_gsheets:
        # Try to pull the spreadsheet ID for a short human-readable name
        m = re.search(r"/spreadsheets/d/([^/?#]+)", url)
        if m:
            sheet_id = m.group(1)[:12]
            return f"google_sheet_{sheet_id}"

    # ── 3. Filename from final resolved URL ────────────────────────────────
    name = _name_from_url_path(final_url)
    if name:
        return name

    # ── 4. Filename from original URL ──────────────────────────────────────
    name = _name_from_url_path(url)
    if name:
        return name

    # ── 5. Fallback ────────────────────────────────────────────────────────
    return "imported_workbook"


def _name_from_url_path(url: str) -> str:
    """Extract and clean a workbook name from a URL path segment."""
    try:
        parsed = urllib_parse.urlparse(url)
        path = parsed.path.rstrip("/")
        segment = path.split("/")[-1]
        segment = segment.split("?")[0]
        segment = urllib_parse.unquote(segment)
        # Remove extension
        base = os.path.splitext(segment)[0]
        name = _sanitize_name(base)
        if name and name.lower() not in ("", "export", "import", "download", "file",
                                         "d", "e", "spreadsheets", "exported"):
            return name
    except Exception:
        pass
    return ""


def _sanitize_name(name: str) -> str:
    """Make a name safe for display and filesystem use."""
    name = name.strip()
    # Replace unsafe chars
    name = re.sub(r"[^\w\s\-.]", "_", name)
    # Collapse whitespace/underscores
    name = re.sub(r"[\s_]+", "_", name).strip("_")
    return name[:60]


# ─────────────────────────────────────────────────────────────────────────────
# Domain-like value detection
# ─────────────────────────────────────────────────────────────────────────────

def _looks_like_domain(value: Any) -> bool:
    if value is None:
        return False
    text = str(value).strip().lower()
    if not text:
        return False
    for prefix in ("http://", "https://"):
        if text.startswith(prefix):
            text = text[len(prefix):]
    text = text.split("/")[0].strip()
    if " " in text:
        return False
    if "." not in text:
        return False
    if text.startswith(".") or text.endswith("."):
        return False
    return True


# ─────────────────────────────────────────────────────────────────────────────
# Sub-account detection helpers
# ─────────────────────────────────────────────────────────────────────────────

def _is_sub_account_header(text: str) -> bool:
    """Return True if this column header looks like a sub-account column."""
    return text.strip().lower() in SUB_ACCOUNT_HEADER_ALIASES


def _looks_like_section_label(row: list[Any], domain_col: int | None) -> tuple[bool, str]:
    """
    Detect if a row looks like a section/group label row rather than a data row.

    A section label row typically:
      - Has only 1–2 non-empty cells
      - The non-empty cell is NOT a domain-like value
      - The cell may contain keywords like a team/group name
      - The domain column (if known) is empty

    Returns (is_section, label_text).
    """
    non_empty = [(i, v) for i, v in enumerate(row) if v is not None and str(v).strip()]
    if not non_empty:
        return False, ""

    # Must have very few populated cells to be a section row
    if len(non_empty) > 3:
        return False, ""

    # Domain column should be empty (or no domain col known)
    if domain_col is not None:
        domain_val = row[domain_col] if domain_col < len(row) else None
        if domain_val and _looks_like_domain(domain_val):
            return False, ""

    # The main non-empty cell should not look like a domain
    first_val = str(non_empty[0][1]).strip()
    if _looks_like_domain(first_val):
        return False, ""

    # Must be a non-trivial string (not a number, not a header keyword)
    if first_val.lower() in {"domain", "domains", "ip", "status", "note", "group",
                              "sub-account", "sub account", "account", "team", "#"}:
        return False, ""

    # Heuristic: section labels are often 2–60 chars, may contain spaces
    if 2 <= len(first_val) <= 80:
        return True, first_val

    return False, ""


def _detect_sub_account_column(header_row: list[str]) -> int | None:
    """
    Given a normalized header row, return the column index of the sub-account column.
    Returns None if not found.
    """
    for i, h in enumerate(header_row):
        if _is_sub_account_header(h):
            return i
    return None


# ─────────────────────────────────────────────────────────────────────────────
# Header + domain column detection
# ─────────────────────────────────────────────────────────────────────────────

def _domain_type_for_header(header_text: str) -> str | None:
    """
    Return the canonical domain_type label for a header cell, or None if the
    header is NOT a domain-related column.

    Matches against DOMAIN_HEADER_TYPE_MAP (exact, lower-cased, stripped).
    """
    return DOMAIN_HEADER_TYPE_MAP.get(header_text.strip().lower())


def _detect_header_and_domain_columns(
    matrix: list[list[Any]],
) -> tuple[int | None, list[str], list[tuple[int, str]]]:
    """
    Detect the real header row and ALL domain-related columns in that row.

    Returns
    -------
    header_idx : int | None
        Row index (0-based) of the best header row, or None if not found.
    header_row : list[str]
        Normalised header labels for the header row.
    domain_cols : list[tuple[int, str]]
        Ordered list of (column_index, domain_type_label) for every column
        whose header matched a domain alias.  May contain more than one entry
        when a sheet has e.g. both "MAIN DOMAINS" and "Subdomain" columns.
        At least one entry is guaranteed when header_idx is not None.
    """
    best_header_idx  = None
    best_header_row: list[str] = []
    best_domain_cols: list[tuple[int, str]] = []
    best_score       = -1

    scan_limit = min(len(matrix), 10)

    for idx in range(scan_limit):
        row = matrix[idx]
        normalized: list[str] = []

        for i, cell in enumerate(row):
            if cell is None:
                normalized.append(f"col_{i}")
            else:
                normalized.append(str(cell).strip().lower().replace("\n", " "))

        score        = 0
        domain_cols: list[tuple[int, str]] = []

        for col_index, header_name in enumerate(normalized):
            dtype = _domain_type_for_header(header_name)
            if dtype is not None:
                score += 5
                domain_cols.append((col_index, dtype))

            if header_name in {"status", "good", "bad", "note", "hosting ip", "ip"}:
                score += 1
            if _is_sub_account_header(header_name):
                score += 2

        # ── Fallback: no header-name match → probe data rows for domain values ──
        # Only used when zero header aliases matched.  Produces a single generic
        # "domain" typed column (we can't infer main/sub without header context).
        if not domain_cols:
            for col_index in range(len(normalized)):
                domain_like_count = 0
                checked = 0
                for next_row in matrix[idx + 1 : idx + 6]:
                    if col_index < len(next_row):
                        checked += 1
                        if _looks_like_domain(next_row[col_index]):
                            domain_like_count += 1
                if checked > 0 and domain_like_count >= 2:
                    score += 3
                    domain_cols.append((col_index, "domain"))
                    break  # one fallback column is enough

        if score > best_score:
            best_score      = score
            best_header_idx = idx
            best_header_row = normalized
            best_domain_cols = domain_cols

    if best_score < 0 or not best_domain_cols:
        return None, [], []

    return best_header_idx, best_header_row, best_domain_cols


# ── Backward-compat shim ──────────────────────────────────────────────────────
# Some internal callers still use the old single-column signature.
def _detect_header_and_domain_column(
    matrix: list[list[Any]],
) -> tuple[int | None, list[str], int | None]:
    """Legacy single-column wrapper — returns the FIRST detected domain column."""
    hi, hr, dcols = _detect_header_and_domain_columns(matrix)
    dc = dcols[0][0] if dcols else None
    return hi, hr, dc


# ─────────────────────────────────────────────────────────────────────────────
# Registry
# ─────────────────────────────────────────────────────────────────────────────

class WorkbookRegistry:
    """Persists { workbook_id: { name, filename, sheets[] } }."""

    def __init__(self, data_folder: str):
        self.data_folder = data_folder
        self._path = os.path.join(data_folder, "registry.json")
        self._data: dict = {}
        self._load()

    def _load(self):
        if os.path.exists(self._path):
            try:
                with open(self._path, encoding="utf-8") as f:
                    self._data = json.load(f)
            except Exception:
                self._data = {}

    def _save(self):
        with open(self._path, "w", encoding="utf-8") as f:
            json.dump(self._data, f, indent=2)

    def list_workbooks(self) -> list[dict]:
        return [{"id": wid, **meta} for wid, meta in self._data.items()]

    def get(self, workbook_id: str) -> Optional[dict]:
        return self._data.get(workbook_id)

    def register(self, workbook_id: str, name: str, filename: str, sheets: list[str]):
        self._data[workbook_id] = {
            "name": name,
            "filename": filename,
            "sheets": sheets,
            "imported_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
        }
        self._save()

    def update_sheets(self, workbook_id: str, sheets: list[str]):
        if workbook_id in self._data:
            self._data[workbook_id]["sheets"] = sheets
            self._save()

    def delete(self, workbook_id: str):
        if workbook_id in self._data:
            del self._data[workbook_id]
            self._save()


# ─────────────────────────────────────────────────────────────────────────────
# SheetService
# ─────────────────────────────────────────────────────────────────────────────

class SheetService:
    """All read/write operations on a specific sheet in a workbook file."""

    def __init__(self, filepath: str, sheet_name: str):
        self.filepath = filepath
        self.sheet_name = sheet_name
        self._ensure()

    def _ensure(self):
        if not os.path.exists(self.filepath):
            wb = Workbook()
            ws = wb.active
            ws.title = self.sheet_name
            _write_headers(ws)
            wb.save(self.filepath)
            try:
                wb.close()
            except Exception:
                pass
        else:
            wb = openpyxl.load_workbook(self.filepath)
            if self.sheet_name not in wb.sheetnames:
                ws = wb.create_sheet(self.sheet_name)
                _write_headers(ws)
                wb.save(self.filepath)
            try:
                wb.close()
            except Exception:
                pass
        _invalidate_sheet_cache(self.filepath, self.sheet_name)

    def _load(self):
        wb = openpyxl.load_workbook(self.filepath)
        ws = wb[self.sheet_name]
        return wb, ws

    def _col_map(self, ws) -> dict[str, int]:
        row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), [])
        return {
            str(c).strip().lower(): i + 1
            for i, c in enumerate(row)
            if c is not None
        }

    def read_rows(self) -> list[dict]:
        try:
            mtime_ns = os.stat(self.filepath).st_mtime_ns
        except Exception:
            mtime_ns = 0
        cache_key = (self.filepath, self.sheet_name, mtime_ns)
        cached = _SHEET_READ_CACHE.get(cache_key)
        if cached is not None:
            return [dict(r) for r in cached]

        wb = openpyxl.load_workbook(self.filepath, read_only=True, data_only=True)
        ws = wb[self.sheet_name]
        col_map = self._col_map(ws)
        rows = []
        for row in ws.iter_rows(min_row=2, values_only=True):
            if all(c is None for c in row):
                continue
            rec = {h: _ser(row[i - 1] if i - 1 < len(row) else None) for h, i in col_map.items()}
            rows.append(rec)
        try:
            wb.close()
        except Exception:
            pass

        _SHEET_READ_CACHE[cache_key] = [dict(r) for r in rows]
        return rows

    def domain_exists(self, domain: str) -> bool:
        domain = domain.lower()
        wb, ws = self._load()
        try:
            cm = self._col_map(ws)
            di = cm.get("domain")
            if not di:
                return False
            for row in ws.iter_rows(min_row=2, values_only=True):
                v = row[di - 1] if di - 1 < len(row) else None
                if v and str(v).strip().lower() == domain:
                    return True
            return False
        finally:
            try:
                wb.close()
            except Exception:
                pass

    def insert_row(self, data: dict):
        wb, ws = self._load()
        try:
            cm = self._col_map(ws)
            cm = _ensure_cols(ws, cm, data.keys())
            _append_row(ws, cm, data)
            wb.save(self.filepath)
        finally:
            try:
                wb.close()
            except Exception:
                pass
        _invalidate_sheet_cache(self.filepath, self.sheet_name)

    def update_row(self, domain: str, data: dict):
        domain = domain.lower().strip()
        wb, ws = self._load()
        try:
            cm = self._col_map(ws)
            cm = _ensure_cols(ws, cm, data.keys())
            di = cm.get("domain")
            if di:
                for row in ws.iter_rows(min_row=2):
                    v = row[di - 1].value
                    if v and str(v).strip().lower() == domain:
                        for k, val in data.items():
                            ci = cm.get(k.lower())
                            if ci:
                                row[ci - 1].value = val
                        wb.save(self.filepath)
                        return
            _append_row(ws, cm, data)
            wb.save(self.filepath)
        finally:
            try:
                wb.close()
            except Exception:
                pass
            _invalidate_sheet_cache(self.filepath, self.sheet_name)

    def upsert_rows(self, rows: list[dict]):
        if not rows:
            return
        wb, ws = self._load()
        try:
            cm = self._col_map(ws)
            all_keys = {k for r in rows for k in r.keys()}
            cm = _ensure_cols(ws, cm, all_keys)

            di = cm.get("domain")
            existing: dict[str, int] = {}
            if di:
                for i, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                    v = row[di - 1] if di - 1 < len(row) else None
                    if v:
                        existing[str(v).strip().lower()] = i

            for data in rows:
                dk = str(data.get("domain", "")).strip().lower()
                if dk and dk in existing:
                    rn = existing[dk]
                    for k, val in data.items():
                        ci = cm.get(k.lower())
                        if ci:
                            ws.cell(row=rn, column=ci).value = val
                else:
                    _append_row(ws, cm, data)
                    if dk:
                        existing[dk] = ws.max_row
            wb.save(self.filepath)
        finally:
            try:
                wb.close()
            except Exception:
                pass
            _invalidate_sheet_cache(self.filepath, self.sheet_name)

    def delete_row(self, domain: str) -> bool:
        target = domain.lower().strip()
        wb, ws = self._load()
        deleted = False
        try:
            cm = self._col_map(ws)
            di = cm.get("domain")
            if di:
                for row_idx in range(ws.max_row, 1, -1):
                    v = ws.cell(row=row_idx, column=di).value
                    if v and str(v).strip().lower() == target:
                        ws.delete_rows(row_idx, 1)
                        deleted = True
            if deleted:
                wb.save(self.filepath)
        finally:
            try:
                wb.close()
            except Exception:
                pass
            if deleted:
                _invalidate_sheet_cache(self.filepath, self.sheet_name)
        return deleted


# ─────────────────────────────────────────────────────────────────────────────
# WorkbookService
# ─────────────────────────────────────────────────────────────────────────────

class WorkbookService:
    def __init__(self, data_folder: str):
        self.data_folder = data_folder
        self.registry = WorkbookRegistry(data_folder)

    def _wb_path(self, workbook_id: str) -> str:
        meta = self.registry.get(workbook_id)
        if not meta:
            raise ValueError(f"Workbook '{workbook_id}' not found")
        return os.path.join(self.data_folder, meta["filename"])

    def sheet(self, workbook_id: str, sheet_name: str) -> SheetService:
        return SheetService(self._wb_path(workbook_id), sheet_name)

    def list_workbooks(self) -> list[dict]:
        return self.registry.list_workbooks()

    def get_workbook(self, workbook_id: str) -> Optional[dict]:
        return self.registry.get(workbook_id)

    # ── Import from bytes ─────────────────────────────────────────────────

    def import_bytes(self, stream: io.BytesIO, original_filename: str,
                     workbook_id: Optional[str] = None) -> dict:
        try:
            wb_src = openpyxl.load_workbook(stream, data_only=True)
        except Exception as exc:
            raise ValueError(f"Cannot parse Excel file: {exc}") from exc

        if not workbook_id:
            import uuid
            workbook_id = str(uuid.uuid4())[:8]

        base = os.path.splitext(original_filename)[0]
        safe = "".join(c if c.isalnum() or c in "._- " else "_" for c in base)[:40]
        filename = f"{workbook_id}_{safe}.xlsx"
        filepath = os.path.join(self.data_folder, filename)

        wb_out = Workbook()
        wb_out.remove(wb_out.active)

        total_rows  = 0
        sheet_names: list[str] = []

        for ws_src in wb_src.worksheets:
            matrix = list(ws_src.iter_rows(values_only=True))
            if not matrix:
                continue

            # ── Detect header row + ALL domain columns ─────────────────────
            # domain_cols is a list of (col_index, domain_type_label) tuples.
            # A sheet with both "MAIN DOMAINS" and "Subdomain" columns will
            # return two entries here.
            header_idx, header_row, domain_cols = _detect_header_and_domain_columns(matrix)

            if header_idx is None or not domain_cols:
                continue  # sheet has no recognisable domain structure

            # ── Detect sub-account column ──────────────────────────────────
            sub_account_col = _detect_sub_account_column(header_row)

            ws_out = wb_out.create_sheet(title=ws_src.title)
            sheet_names.append(ws_src.title)

            # ── Build output column list ───────────────────────────────────
            # Start from the source header, then append any missing canonical
            # columns.  "domain" and "domain_type" are always present because
            # they are first in CANONICAL_COLUMNS.
            all_headers = list(header_row)

            for col in CANONICAL_COLUMNS:
                if col not in all_headers:
                    all_headers.append(col)

            for ci, h in enumerate(all_headers, 1):
                cell = ws_out.cell(row=1, column=ci, value=h)
                _header_style(cell)
            ws_out.freeze_panes = "A2"

            out_col_map = {h: i + 1 for i, h in enumerate(all_headers)}

            # ── Track already-written domains to prevent duplicates ────────
            # Key: domain string (lower).  Value: output row number.
            written_domains: dict[str, int] = {}

            # ── Running sub-account label for section-row detection ────────
            current_section_sub_account: str = ""

            # The "primary" domain column is the first detected one; used only
            # for section-label detection (same logic as before).
            primary_domain_col: int = domain_cols[0][0]

            for data_row in matrix[header_idx + 1:]:
                # Skip fully blank rows
                if all(c is None for c in data_row):
                    continue

                # ── Section-label detection (sub-account propagation) ──────
                # Only active when no dedicated sub-account column exists.
                if sub_account_col is None:
                    is_section, section_label = _looks_like_section_label(
                        list(data_row), primary_domain_col
                    )
                    if is_section:
                        current_section_sub_account = section_label
                        continue

                # ── Determine sub-account value for this row ───────────────
                if sub_account_col is not None:
                    sub_val = _ser(
                        data_row[sub_account_col]
                        if sub_account_col < len(data_row) else None
                    )
                else:
                    sub_val = current_section_sub_account

                # ── Iterate over EVERY detected domain column ──────────────
                # Each non-empty domain cell in this row becomes its own
                # output record with the appropriate domain_type label.
                for dom_col_idx, dom_type in domain_cols:
                    raw_domain = (
                        data_row[dom_col_idx]
                        if dom_col_idx < len(data_row) else None
                    )
                    domain = normalize_domain(raw_domain)

                    if not domain:
                        continue  # this cell is blank / not a valid domain

                    # ── Duplicate handling ─────────────────────────────────
                    domain_key = domain.lower()
                    if domain_key in written_domains:
                        # Domain already written from another column in this
                        # sheet.  Update in place rather than inserting again.
                        rn = written_domains[domain_key]
                        # Overwrite domain_type only if current type is more
                        # specific (prefer "main domain" > "subdomain" > "domain")
                        existing_type_cell = ws_out.cell(
                            row=rn, column=out_col_map.get("domain_type", 1)
                        )
                        type_priority = {"main domain": 2, "subdomain": 1, "domain": 0}
                        existing_prio = type_priority.get(existing_type_cell.value or "", 0)
                        new_prio      = type_priority.get(dom_type, 0)
                        if new_prio > existing_prio:
                            existing_type_cell.value = dom_type
                        continue  # do not create a second row

                    # ── Write a new output row ─────────────────────────────
                    next_row = ws_out.max_row + 1

                    # Copy all source columns verbatim (raw header values)
                    for col_i, col_name in enumerate(header_row):
                        val = data_row[col_i] if col_i < len(data_row) else None
                        ci  = out_col_map.get(col_name)
                        if ci:
                            ws_out.cell(row=next_row, column=ci, value=_ser(val))

                    # Always overwrite domain with the normalised value
                    ws_out.cell(
                        row=next_row,
                        column=out_col_map["domain"],
                        value=domain,
                    )

                    # Write domain_type derived from the source column header
                    if "domain_type" in out_col_map:
                        ws_out.cell(
                            row=next_row,
                            column=out_col_map["domain_type"],
                            value=dom_type,
                        )

                    # Write sub_account
                    if sub_val and "sub_account" in out_col_map:
                        ws_out.cell(
                            row=next_row,
                            column=out_col_map["sub_account"],
                            value=sub_val,
                        )

                    # Default scan_status
                    if "scan_status" in out_col_map:
                        sc = ws_out.cell(row=next_row, column=out_col_map["scan_status"])
                        if not sc.value:
                            sc.value = "Pending"

                    written_domains[domain_key] = next_row
                    total_rows += 1

        if not sheet_names:
            raise ValueError("No valid data found in the uploaded Excel file.")

        wb_out.save(filepath)
        try:
            wb_out.close()
            wb_src.close()
        except Exception:
            pass
        _invalidate_sheet_cache(filepath)

        display_name = os.path.splitext(original_filename)[0]

        self.registry.register(
            workbook_id,
            name=display_name,
            filename=filename,
            sheets=sheet_names,
        )

        return {
            "workbook_id": workbook_id,
            "name": display_name,
            "sheets": sheet_names,
            "total_rows": total_rows,
        }

    # ── Import from URL ───────────────────────────────────────────────────

    def import_from_url(self, url: str) -> dict:
        """
        Download an Excel file from a URL and import it.

        Workbook naming priority:
          1. Content-Disposition header filename
          2. Google Sheets spreadsheet title (derived from URL)
          3. Filename from final resolved URL path
          4. Filename from original URL path
          5. Sensible fallback ('imported_workbook', 'google_sheet_<id>', etc.)
        """
        if not url.startswith(("http://", "https://")):
            raise ValueError("URL must start with http:// or https://")

        final_url = _convert_google_sheets_url(url)
        req = urllib_request.Request(
            final_url,
            headers={"User-Agent": "DomainCheckerBot/3.0"},
        )

        try:
            with urllib_request.urlopen(req, timeout=30) as resp:
                code = resp.getcode()
                if code == 401:
                    raise ValueError(
                        "This URL requires authentication or is not a direct downloadable .xlsx file."
                    )

                raw = resp.read()
                response_headers = resp.headers
                resolved_url = resp.geturl()  # final URL after redirects
                content_type = response_headers.get("Content-Type", "").lower()

        except urllib_error.HTTPError as exc:
            if exc.code == 401:
                raise ValueError(
                    "This URL requires authentication or is not a direct downloadable .xlsx file."
                ) from exc
            raise ValueError(f"Failed to fetch URL (HTTP {exc.code}): {exc.reason}") from exc
        except Exception as exc:
            raise ValueError(f"Failed to fetch URL: {exc}") from exc

        if "text/html" in content_type:
            raise ValueError(
                "The URL returned a web page instead of an Excel file. "
                "If this is Google Sheets, make sure the sheet is shared and accessible."
            )

        # ── Determine workbook display name ────────────────────────────────
        display_name = _extract_workbook_name_from_url(url, response_headers, resolved_url)

        # Use display_name as the filename base (sanitized)
        safe_filename = _sanitize_name(display_name) or "imported_workbook"
        fname = f"{safe_filename}.xlsx"

        return self.import_bytes(io.BytesIO(raw), fname)

    # ── Export / delete / search / stats ─────────────────────────────────

    def export_workbook(self, workbook_id: str) -> str:
        return self._wb_path(workbook_id)

    def delete_workbook(self, workbook_id: str):
        path = self._wb_path(workbook_id)
        if os.path.exists(path):
            os.remove(path)
        _invalidate_sheet_cache(path)
        self.registry.delete(workbook_id)

    def global_search(self, query: str) -> list[dict]:
        query = query.strip().lower()
        if not query:
            return []
        results = []
        for wb_meta in self.registry.list_workbooks():
            wid = wb_meta["id"]
            wb_name = wb_meta["name"]
            for sheet_name in wb_meta.get("sheets", []):
                try:
                    svc = self.sheet(wid, sheet_name)
                    for row in svc.read_rows():
                        searchable = " ".join(str(v) for v in row.values()).lower()
                        if query in searchable:
                            results.append({
                                **row,
                                "_workbook_id": wid,
                                "_workbook_name": wb_name,
                                "_sheet_name": sheet_name,
                            })
                except Exception:
                    pass
        return results

    def get_stats(self, workbook_id: str | None = None,
                  sheet_name: str | None = None) -> dict:
        total = good = bad = expired = pending = 0
        workbooks = self.registry.list_workbooks()
        if workbook_id:
            meta = self.registry.get(workbook_id)
            workbooks = [{"id": workbook_id, **meta}] if meta else []

        for wb_meta in workbooks:
            wid = wb_meta["id"]
            sheets = wb_meta.get("sheets", [])
            if sheet_name:
                sheets = [sheet_name] if sheet_name in sheets else []
            for current_sheet in sheets:
                try:
                    svc = self.sheet(wid, current_sheet)
                    for row in svc.read_rows():
                        total += 1
                        st = str(row.get("domain_status", "")).strip()
                        scan_st = str(row.get("scan_status", "")).strip()
                        if st == "Good":
                            good += 1
                        elif st == "Bad":
                            bad += 1
                        elif st == "Expired":
                            expired += 1
                        elif not st or scan_st in ("", "Pending"):
                            pending += 1
                        else:
                            pending += 1
                except Exception:
                    pass
        return {"total": total, "good": good, "bad": bad,
                "expired": expired, "pending": pending}


# ─────────────────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────────────────

def _write_headers(ws):
    for ci, h in enumerate(CANONICAL_COLUMNS, 1):
        cell = ws.cell(row=1, column=ci, value=h)
        _header_style(cell)
    ws.freeze_panes = "A2"


def _ensure_cols(ws, col_map: dict, new_keys) -> dict:
    for k in new_keys:
        kl = k.lower()
        if kl not in col_map:
            nc = max(col_map.values(), default=0) + 1
            ws.cell(row=1, column=nc, value=kl)
            col_map[kl] = nc
    return col_map


def _append_row(ws, col_map: dict, data: dict):
    nr = ws.max_row + 1
    for k, v in data.items():
        ci = col_map.get(k.lower())
        if ci:
            ws.cell(row=nr, column=ci, value=v)


def _ser(val: Any) -> Any:
    if val is None:
        return ""
    if isinstance(val, datetime):
        return val.isoformat(timespec="seconds")
    return val