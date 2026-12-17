"""
services/scan_service.py
Domain scanning logic: DNS, blacklists, SPF/DKIM/DMARC, WHOIS, RDAP age legitimacy,
and IP-type detection.
Results are cached for CACHE_TTL_SECONDS to avoid hammering external services.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
import socket
import threading
import time
from typing import Any, Optional

import dns.resolver

from services.domain_age_service import get_domain_age_info
from utils.domain_utils import get_root_domain
from utils.ip_utils import detect_domain_hosting_info

try:
    import whois as _whois_lib
except Exception:
    _whois_lib = None  # python-whois is optional

# ── Configuration ─────────────────────────────────────────────────────────────

CACHE_TTL_SECONDS = 3600  # 1 hour – cached scans won't repeat within this window

COMMON_DKIM_SELECTORS = [
    "default", "selector1", "selector2", "google",
    "k1", "dkim", "smtp", "mail",
]

IP_DNSBL_PROVIDERS = ["zen.spamhaus.org", "bl.spamcop.net"]
DOMAIN_DNSBL_PROVIDERS = ["multi.surbl.org"]


# ─────────────────────────────────────────────────────────────────────────────
# Scan result dataclass
# ─────────────────────────────────────────────────────────────

@dataclass
class ScanResult:
    domain: str
    domain_status: str           # Good | Bad | Expired
    domain_blacklist: str
    ip: str
    ip_type: str                 # SWIP | Hosting | ISP | Unknown
    hosting_provider: str
    hosting_ptr: str
    ip_blacklist: str
    note: str
    spf: str
    dkim: str
    dmarc: str
    dns_record_published: str
    usage: str
    domain_created: str
    domain_age_year: str
    domain_age_legitimacy: str
    domain_age_reason: str
    domain_reputation: int
    sheet_name: str
    source_type: str
    last_scanned: str            # ISO timestamp


# ─────────────────────────────────────────────────────────────────────────────
# ScanService
# ─────────────────────────────────────────────────────────────────────────────

class ScanService:
    """Stateless scanner with a thread-safe in-memory cache."""

    def __init__(self):
        self._cache: dict[str, tuple[float, dict]] = {}
        self._cache_lock = threading.Lock()

    def scan_single(self, domain: str, sheet_name: str = "", source_type: str = "domain") -> dict:
        """
        Scan one domain. Returns a flat dict matching ScanResult fields.
        Uses cache: if a scan exists and is younger than CACHE_TTL_SECONDS,
        return a copy of the cached result.
        """
        domain = domain.lower().strip()
        now = time.time()

        with self._cache_lock:
            cached_entry = self._cache.get(domain)
            if cached_entry and (now - cached_entry[0] < CACHE_TTL_SECONDS):
                data = dict(cached_entry[1])
                data["sheet_name"] = sheet_name
                data["source_type"] = source_type
                return data

        result = _scan(domain, sheet_name=sheet_name, source_type=source_type)
        result_dict = asdict(result)

        with self._cache_lock:
            self._cache[domain] = (time.time(), dict(result_dict))

        return result_dict


# ─────────────────────────────────────────────────────────────────────────────
# Core scanning functions (module-level, stateless)
# ─────────────────────────────────────────────────────────────────────────────

def _build_resolver() -> dns.resolver.Resolver:
    try:
        r = dns.resolver.Resolver(configure=True)
    except Exception:
        r = dns.resolver.Resolver(configure=False)
        r.nameservers = ["8.8.8.8", "1.1.1.1"]
    r.timeout = 1.5
    r.lifetime = 2.5
    return r


_RESOLVER = _build_resolver()


def _safe_resolve(name: str, rtype: str):
    try:
        return _RESOLVER.resolve(name, rtype)
    except Exception:
        return None


def _resolve_a(domain: str) -> tuple[Optional[str], bool]:
    ans = _safe_resolve(domain, "A")
    if ans:
        try:
            return ans[0].to_text(), True
        except Exception:
            pass
    ans6 = _safe_resolve(domain, "AAAA")
    if ans6:
        try:
            return ans6[0].to_text(), True
        except Exception:
            pass
    return None, False


def _resolve_mx(domain: str) -> list[str]:
    ans = _safe_resolve(domain, "MX")
    if not ans:
        return []
    hosts = []
    for a in ans:
        try:
            hosts.append(str(a.exchange).rstrip(".").lower())
        except Exception:
            pass
    return hosts


def _resolve_txt(name: str) -> list[str]:
    ans = _safe_resolve(name, "TXT")
    if not ans:
        return []
    records = []
    for r in ans:
        try:
            parts = [s.decode(errors="ignore") for s in getattr(r, "strings", [])]
            records.append("".join(parts) if parts else r.to_text().strip('"'))
        except Exception:
            pass
    return records


def _reverse_ip(ip: str) -> Optional[str]:
    try:
        socket.inet_aton(ip)
        return ".".join(reversed(ip.split(".")))
    except OSError:
        return None


def _check_ip_bl(ip: Optional[str]) -> str:
    if not ip:
        return "Unknown"
    rev = _reverse_ip(ip)
    if not rev:
        return "Unknown"
    listed = [p for p in IP_DNSBL_PROVIDERS if _safe_resolve(f"{rev}.{p}", "A")]
    return f"Listed ({', '.join(listed)})" if listed else "Clean"


def _check_domain_bl(domain: str) -> str:
    listed = [p for p in DOMAIN_DNSBL_PROVIDERS if _safe_resolve(f"{domain}.{p}", "A")]
    return f"Listed ({', '.join(listed)})" if listed else "Clean"


def _detect_usage(mx_hosts: list[str], has_dns: bool) -> str:
    if not mx_hosts:
        return "Client Domain" if has_dns else "Not configured"
    has_gsuite = any("google.com" in mx for mx in mx_hosts)
    has_mailjet = any("mailjet" in mx for mx in mx_hosts)
    has_webmail = any(
        mx.startswith(("mail.", "webmail.")) or ".mail." in mx or "webmail" in mx
        for mx in mx_hosts
    )
    if has_mailjet and has_gsuite:
        return "Mailjet/Gsuite"
    if has_mailjet and has_webmail:
        return "Mailjet/Webmail"
    if has_gsuite:
        return "Gsuite"
    if has_mailjet:
        return "Mailjet"
    if has_webmail:
        return "Webmail"
    return "Client Domain"


def _whois_dates(domain: str) -> tuple[Optional[date], Optional[date]]:
    if _whois_lib is None:
        return None, None
    try:
        w = _whois_lib.whois(domain)
    except Exception:
        return None, None

    def _norm(v):
        if isinstance(v, list) and v:
            v = v[0]
        if isinstance(v, datetime):
            return v.date()
        if isinstance(v, date):
            return v
        return None

    return _norm(getattr(w, "creation_date", None)), _norm(getattr(w, "expiration_date", None))


def _classify_age_days_fallback(age_days: int) -> tuple[str, str]:
    """Fallback age classifier when RDAP fails but WHOIS creation/age data exists."""
    days = max(0, int(age_days))
    years = days / 365.25
    if years >= 5:
        return "Aged / Trusted", f"Domain is ~{years:.1f} years old ({days} days)"
    if years >= 1:
        return "Established", f"Domain is ~{years:.1f} years old ({days} days)"
    if days >= 90:
        return "Recent", f"Domain is {days} days old"
    return "New / Risky", f"Newly registered domain ({days} days old)"


def _check_dkim(root: str, is_sub: bool) -> str:
    for sel in COMMON_DKIM_SELECTORS:
        recs = _resolve_txt(f"{sel}._domainkey.{root}")
        if any("k=rsa" in t.lower() or "v=dkim1" in t.lower() for t in recs):
            return "OK"
    return "N/A" if is_sub else "ERROR"


def _compute_reputation(status, domain_bl, ip_bl, spf, dkim, dmarc, has_dns) -> int:
    if status == "Expired":
        return 0
    score = 5
    if not has_dns:
        score -= 2
    if domain_bl.startswith("Listed"):
        score -= 2
    if ip_bl.startswith("Listed"):
        score -= 2
    if spf not in ("OK", "N/A"):
        score -= 1
    if dmarc not in ("OK", "N/A"):
        score -= 1
    if dkim not in ("OK", "N/A"):
        score -= 1
    return max(0, min(5, score))


def _extract_hosting_fields(info: Any) -> tuple[str, str, str]:
    if not isinstance(info, dict):
        return "Unknown", "—", "—"
    ip_type = str(info.get("ip_type") or "Unknown")
    raw_providers = info.get("providers")
    raw_ptrs = info.get("ptrs")

    providers = (
        [str(p).strip() for p in raw_providers if str(p).strip()]
        if isinstance(raw_providers, list)
        else []
    )
    ptrs = (
        [str(p).strip() for p in raw_ptrs if str(p).strip()]
        if isinstance(raw_ptrs, list)
        else []
    )

    provider_str = ", ".join(providers) if providers else "—"
    ptr_str = ", ".join(ptrs) if ptrs else "—"
    return ip_type, provider_str, ptr_str


def _scan(domain: str, sheet_name: str = "", source_type: str = "domain") -> ScanResult:
    """Perform a DNS/WHOIS/BL/RDAP scan for one domain using parallel sub-checks."""
    root = get_root_domain(domain)
    is_sub = domain != root

    with ThreadPoolExecutor(max_workers=6) as pool:
        fut_a = pool.submit(_resolve_a, domain)
        fut_mx = pool.submit(_resolve_mx, domain)
        fut_txt = pool.submit(_resolve_txt, domain)
        fut_dmarc_txt = pool.submit(_resolve_txt, f"_dmarc.{root}") if not is_sub else None
        fut_dkim = pool.submit(_check_dkim, root, is_sub)
        fut_dom_bl = pool.submit(_check_domain_bl, root)

        ip, has_dns = fut_a.result()
        mx_hosts = fut_mx.result()
        txt_records = fut_txt.result()
        dmarc_recs = fut_dmarc_txt.result() if fut_dmarc_txt else []
        dkim = fut_dkim.result()
        domain_bl = fut_dom_bl.result()

    if mx_hosts:
        has_dns = True

    spf = "OK" if any("v=spf1" in t.lower() for t in txt_records) else ("N/A" if is_sub else "ERROR")
    if is_sub:
        dmarc = "N/A"
    else:
        dmarc = "OK" if any("v=dmarc1" in t.lower() for t in dmarc_recs) else "ERROR"

    with ThreadPoolExecutor(max_workers=4) as pool:
        fut_ip_bl = pool.submit(_check_ip_bl, ip)
        fut_hosting = pool.submit(detect_domain_hosting_info, domain) if has_dns else None
        fut_whois = pool.submit(_whois_dates, root)
        fut_age = pool.submit(get_domain_age_info, root)

        ip_bl = fut_ip_bl.result()
        hosting_info = fut_hosting.result() if fut_hosting else None
        created_dt, expires_dt = fut_whois.result()
        age_info = fut_age.result()

    ip_type, hosting_provider, hosting_ptr = _extract_hosting_fields(hosting_info)

    expired = expires_dt is not None and expires_dt < date.today()

    if expired:
        status = "Expired"
    elif not has_dns or domain_bl.startswith("Listed") or ip_bl.startswith("Listed"):
        status = "Bad"
    else:
        status = "Good"

    notes = []
    if is_sub:
        notes.append("Subdomain")
    if not mx_hosts:
        notes.append("No MX record")
    if spf == "ERROR":
        notes.append("SPF missing")
    if dkim == "ERROR":
        notes.append("DKIM not found")
    if dmarc == "ERROR":
        notes.append("DMARC missing")
    if not has_dns:
        notes.append("No DNS record")
    if domain_bl.startswith("Listed") or ip_bl.startswith("Listed"):
        notes.append("Blacklist hit")
    if expired:
        notes.append("Domain expired")
    if not notes:
        notes.append("Fully configured")

    age_year = "Unknown"
    created_out = "Unknown"

    if age_info.get("created_date"):
        created_out = age_info["created_date"]
    elif created_dt:
        created_out = created_dt.isoformat()

    if age_info.get("age_days") is not None:
        age_year = str(max(0, int(age_info["age_days"]) // 365))
    elif created_dt:
        age_days_whois = max(0, (date.today() - created_dt).days)
        age_year = str(age_days_whois // 365)

    age_legitimacy = age_info.get("age_legitimacy") or "Unknown"
    age_reason = age_info.get("age_reason") or ""

    # WHOIS fallback when RDAP age lookup fails
    if age_legitimacy == "Lookup Failed":
        if created_dt is not None:
            age_days = max(0, (date.today() - created_dt).days)
            legitimacy, reason = _classify_age_days_fallback(age_days)
            age_legitimacy = legitimacy
            age_reason = f"{reason} (via WHOIS created date)"
            if age_year == "Unknown":
                age_year = str(age_days // 365)
        elif age_year.isdigit():
            age_days = max(0, int(age_year)) * 365
            legitimacy, reason = _classify_age_days_fallback(age_days)
            age_legitimacy = legitimacy
            age_reason = f"{reason} (estimated from WHOIS age year)"

    reputation = _compute_reputation(status, domain_bl, ip_bl, spf, dkim, dmarc, has_dns)

    return ScanResult(
        domain=domain,
        domain_status=status,
        domain_blacklist=domain_bl,
        ip=ip or "—",
        ip_type=ip_type,
        hosting_provider=hosting_provider,
        hosting_ptr=hosting_ptr,
        ip_blacklist=ip_bl,
        note=", ".join(notes),
        spf=spf,
        dkim=dkim,
        dmarc=dmarc,
        dns_record_published="Yes" if has_dns else "No",
        usage=_detect_usage(mx_hosts, has_dns),
        domain_created=created_out,
        domain_age_year=age_year,
        domain_age_legitimacy=age_legitimacy,
        domain_age_reason=age_reason,
        domain_reputation=reputation,
        sheet_name=sheet_name,
        source_type=source_type,
        last_scanned=datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
    )