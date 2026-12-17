"""
utils/ip_utils.py
IP-type detection using multi-source cross-validation.

Classification values
---------------------
Hosting : IP is owned/operated by a cloud provider, CDN, or datacenter.
          Examples: AWS, Google Cloud, Cloudflare, DigitalOcean, Hetzner.

ISP     : IP belongs to a telecom, cable operator, or broadband ISP that
          provides connectivity to end customers.
          Examples: PLDT, Globe, Comcast, AT&T, Verizon, Converge ICT.

SWIP    : IP block is sub-allocated / reassigned to a named end-customer
          by an ISP (Shared WHOIS Project reassignment).
          Detected when the last-resort fallback finds 'tatsu' on the site.

Unknown : Data is absent, incomplete, or sources disagree.
          Returned when confidence is insufficient for a definitive answer.

Detection strategy (executed in order per IP)
----------------------------------------------
1. Team Cymru ASN DNS lookup  -> Organisation name (authoritative, no HTTP).
2. Reverse-DNS (PTR) lookup   -> hostname pattern matching.
Cross-check: if Source 1 and Source 2 produce conflicting labels -> Unknown.

Multiple-IP rule
----------------
When a domain resolves to multiple A records, each IP is classified
independently. If they all agree -> use that value.
If ANY two IPs produce different labels -> Final = Unknown.

Fallback heuristic (last resort)
---------------------------------
Only reached when DNS sources yield no usable data (no A records or no
Cymru/PTR classification):
Check page source for 'tatsu' (WordPress page builder used on shared hosts).
  Found     -> SWIP
  Not found -> Hosting
This does NOT override verified data or conflicting DNS results.
"""
from __future__ import annotations

import socket
import urllib.request
from typing import Any, Optional

try:
    import dns.resolver
    _DNS_AVAILABLE = True
except ImportError:
    _DNS_AVAILABLE = False


# ── Hosting ASN keywords ──────────────────────────────────────────────────────

HOSTING_ASN_KEYWORDS: list[str] = [
    # Hyperscale cloud
    "amazon", "aws",
    "google",
    "microsoft",
    "oracle cloud", "oracle-cloud",
    "ibm cloud", "ibm-cloud", "softlayer",
    "alibaba", "alicloud",
    "tencent cloud", "tencent-cloud",
    "huawei cloud",
    # Mid-market cloud / VPS
    "digitalocean",
    "linode", "akamai-linode",
    "vultr", "the constant company",    # Vultr's legal entity name in Cymru
    "choopa",                           # Vultr legacy ASN
    "hetzner",
    "ovh",
    "leaseweb",
    "servermania",
    "reliablesite",
    "quadranet",
    "psychz",
    "sharktech",
    "multacom",
    "dacentec",
    "hostwinds",
    "kamatera",
    "contabo",
    # CDN / edge / security
    "cloudflare",
    "fastly",
    "akamai",
    "incapsula", "imperva",
    "sucuri",
    "stackpath", "maxcdn",
    "bunnycdn", "bunny cdn",
    "keycdn",
    "cdn77",
    "edgecast",
    "limelight",
    # Managed / web hosting
    "godaddy",
    "bluehost",
    "hostgator",
    "siteground",
    "dreamhost",
    "wpengine",
    "kinsta",
    "namecheap",
    "hostinger",
    "a2hosting", "a2 hosting",
    "inmotionhosting", "inmotion hosting",
    "liquidweb", "liquid web",
    "rackspace",
    # Data centers / colocation
    "equinix",
    "coresite",
    "cyrusone",
    "ntt communications", "ntt-communications",
    "zayo",
    "cogent",
    "hurricane electric",
    "telia carrier",
    "savvis",
    "internap",
    "singlehop",
    "m247",
    "serverius",
    # Generic datacenter terms (safe in ASN org name context)
    "datacenter", "data center",
    "colocation", "colo ",
    "hosting",
    "cloudhosting", "cloud hosting",
]


# ── ISP / Telecom ASN keywords ────────────────────────────────────────────────

ISP_ASN_KEYWORDS: list[str] = [
    # US cable / broadband
    "comcast",
    "cox communications",
    "charter communications",
    "cablevision",
    "mediacom",
    "suddenlink",
    "sparklight", "cable one",
    "armstrong cable",
    "buckeye broadband",
    "wow! internet", "wow internet",
    # US DSL / fiber telco
    "at&t",
    "verizon business",
    "cellco",
    "frontier communications",
    "centurylink", "centurytel",
    "windstream",
    "consolidated communications",
    "cincinnati bell",
    "hawaiian telcom",
    "embarq", "qwest", "brightspeed",
    # US mobile
    "t-mobile", "tmobile",
    "sprint",
    "dish wireless",
    # UK / EU ISPs
    "bt group", "british telecom",
    "sky broadband", "sky uk",
    "talktalk",
    "virgin media",
    "plusnet",
    "deutsche telekom", "telekom deutschland",
    "o2 uk", "o2-uk",
    "vodafone",
    "orange", "france telecom",
    "sfr",
    "bouygues telecom",
    "free sas", "iliad",
    "proximus", "belgacom",
    "swisscom", "sunrise",
    "telenor", "tele2",
    "telia company",
    "elisa", "dna oy",
    # Asia-Pacific ISPs
    "telstra",
    "optus",
    "tpg telecom",
    "aussie broadband",
    "singtel",
    "starhub",
    "m1 limited",
    "myrepublic",
    # Philippine ISPs
    "pldt",
    "philippine long distance",          # PLDT full org name
    "ipg-as-ap",                         # PLDT Cymru handle
    "globe telecom",
    "globe telecoms",
    "globe-telecom",
    "globe mobile",
    "smart communications",
    "smart broadband",
    "smartbro",
    "converge ict",
    "converge-as",
    "sky cable", "skycable",
    "bayantel",
    "dito telecommunity",
    "eastern telecoms",
    "radius telecoms",                   # Radius Telecoms, Inc., PH
    "radiustelecoms",
    # India ISPs
    "jio", "airtel", "bsnl", "idea cellular",
    # Canada ISPs
    "telus",
    "bell canada",
    "rogers communications",
    "shaw communications",
    "videotron", "eastlink",
    # Latin America
    "claro", "movistar", "entel", "tigo", "oi internet",
    # Generic ISP indicators
    "cable communications",
    "internet service provider",
    "broadband",
    "dsl",
    "fiber optic",
    "wireless isp",
]


# ── PTR pattern lists ─────────────────────────────────────────────────────────

HOSTING_PTR_PATTERNS: list[str] = [
    "compute.amazonaws.com", "ec2.internal", "compute-1.amazonaws.com",
    "bc.googleusercontent.com", "googleusercontent.com",
    ".cloudapp.azure.com", ".azure.com", ".windows.net", ".msedge.net",
    "cloudflare.com",
    "fastly.net", "fastlylb.net",
    ".digitaloceanspaces.com",
    "vultrusercontent.com", ".vultr.com",
    "hetzner.com", "your-server.de", "static.your-server.de",
    "ovh.net", "ovhcloud.com", "kimsufi.com",
    "leaseweb.net",
    "linodeusercontent.com", "linode.com",
    ".dedicated.",
]

ISP_PTR_PATTERNS: list[str] = [
    "comcast.net", "business.comcast", "cable.comcast",
    "cox.net", "cox.com",
    "rr.com",
    "charter.com", "spectrum",
    "verizon.net", "verizon-gni.net", "myvzw.com", "vzwentp",
    "att.net", "sbcglobal.net", "bellsouth.net",
    "frontier.com",
    "centurytel.net", "centurylink.net",
    "windstream.net",
    "tmobile.com", "sprint.com",
    "btinternet.com", "btopenworld.com",
    "sky.com", "talktalk.net", "virginmedia.com",
    "t-ipconnect.de", "telekom.de", "vodafone.de",
    ".pldt.net", ".pldt.",
    ".globe.", ".smart.com.ph",
    "convergeict.com", ".converge",
    ".bayantel", ".skycable.", ".dito.",
    ".singnet.com.sg", ".singtel.", ".starhub.",
    ".telus.net", ".shaw.ca", ".bell.ca", ".rogers.com",
    ".telstra.com", ".optus.net",
    "dsl.", "adsl.", "cable.", "fiber.", "fibre.",
    "residential.", "subscriber.", "customer.",
    "dynamic.", "dhcp.", "pool.",
    "ppp.", "dialup.",
    "mobile.", "gprs.", "lte.", "4g.", "5g.",
]


# ─────────────────────────────────────────────────────────────────────────────
# Public API
# ─────────────────────────────────────────────────────────────────────────────

def detect_ip_type(ip: Optional[str]) -> str:
    """
    Classify a single IP as 'Hosting', 'ISP', 'SWIP', or 'Unknown'.

    Uses Team Cymru ASN DNS + PTR cross-check.
    Returns 'Unknown' if sources conflict or data is insufficient.
    """
    if not ip or ip in ("—", ""):
        return "Unknown"
    label, _, _ = _classify_single_ip_details(ip)
    return label


def detect_domain_hosting_info(domain: str) -> dict[str, Any]:
    """
    Resolve A records and return IP classification plus supporting
    ASN organization and PTR details.
    """
    ips = _resolve_all_a(domain)
    if not ips:
        tatsu = _check_tatsu(domain)
        return {
            "ip_type": tatsu if tatsu is not None else "Unknown",
            "ips": [],
            "providers": [],
            "ptrs": [],
            "conflict": False,
            "source": "tatsu_fallback" if tatsu is not None else "none",
        }

    details = [_classify_single_ip_details(ip) for ip in ips]
    labels = [d[0] for d in details]
    providers: list[str] = []
    ptrs: list[str] = []

    for _, org, ptr in details:
        if org and org not in providers:
            providers.append(org)
        if ptr and ptr not in ptrs:
            ptrs.append(ptr)

    unique = set(labels)
    conflict = len(unique) > 1

    if not conflict and labels[0] != "Unknown":
        return {
            "ip_type": labels[0],
            "ips": ips,
            "providers": providers,
            "ptrs": ptrs,
            "conflict": False,
            "source": "dns",
        }

    # Only run tatsu fallback when no DNS classification succeeded and there is no conflict
    if not conflict and not providers and not ptrs:
        tatsu = _check_tatsu(domain)
        if tatsu is not None:
            return {
                "ip_type": tatsu,
                "ips": ips,
                "providers": providers,
                "ptrs": ptrs,
                "conflict": False,
                "source": "tatsu_fallback",
            }

    return {
        "ip_type": "Unknown",
        "ips": ips,
        "providers": providers,
        "ptrs": ptrs,
        "conflict": conflict,
        "source": "dns_conflict" if conflict else "dns_inconclusive",
    }


def detect_domain_ip_type(domain: str) -> str:
    """
    Resolve all A records for *domain* and classify.

    If multiple IPs resolve to the same type -> return that type.
    If multiple IPs resolve to different types -> return 'Unknown'.
    Falls back to tatsu heuristic only when DNS sources have no usable data.
    """
    return str(detect_domain_hosting_info(domain)["ip_type"])


# ─────────────────────────────────────────────────────────────────────────────
# Internal: single-IP classification
# ─────────────────────────────────────────────────────────────────────────────

def _classify_single_ip_details(ip: str) -> tuple[str, str, str]:
    """
    Classify one IP using two sources and cross-validate them.
    Returns (label, cymru_org, ptr_hostname) where label is
    'Hosting' | 'ISP' | 'Unknown'.
    """
    # Source 1: Team Cymru ASN org name
    org = _cymru_org(ip)
    if org:
        if _matches(org, HOSTING_ASN_KEYWORDS):
            s1 = "Hosting"
        elif _matches(org, ISP_ASN_KEYWORDS):
            s1 = "ISP"
        else:
            s1 = "Unknown"
    else:
        s1 = None

    # Source 2: PTR hostname patterns
    ptr = _ptr(ip)
    if ptr:
        if any(p in ptr for p in HOSTING_PTR_PATTERNS):
            s2 = "Hosting"
        elif any(p in ptr for p in ISP_PTR_PATTERNS):
            s2 = "ISP"
        else:
            s2 = None
    else:
        s2 = None

    # Cross-validate
    if s1 is None and s2 is None:
        label = "Unknown"
    elif s1 is None:
        label = s2 or "Unknown"
    elif s2 is None:
        label = s1
    elif s1 == s2:
        label = s1
    else:
        # s1 and s2 disagree -> conflict -> Unknown
        label = "Unknown"

    return label, org, ptr


# ─────────────────────────────────────────────────────────────────────────────
# Internal: DNS helpers
# ─────────────────────────────────────────────────────────────────────────────

def _resolve_all_a(domain: str) -> list[str]:
    """Return all A record IPs for *domain*, or [] on failure."""
    if _DNS_AVAILABLE:
        try:
            recs = dns.resolver.resolve(domain, "A", lifetime=6)
            return [str(r) for r in recs]
        except Exception:
            pass
    try:
        return [socket.gethostbyname(domain)]
    except Exception:
        return []


def _cymru_org(ip: str) -> str:
    """
    Query Team Cymru DNS-based IP->ASN service.
    Returns lowercased org name(s) or '' on failure.
    """
    if not _DNS_AVAILABLE:
        return ""
    try:
        parts = ip.split(".")
        if len(parts) != 4:
            return ""
        query = ".".join(reversed(parts)) + ".origin.asn.cymru.com"
        asns: list[str] = []
        for rdata in dns.resolver.resolve(query, "TXT", lifetime=6):
            txt = rdata.to_text().strip('"')
            fields = [f.strip() for f in txt.split("|")]
            if fields and fields[0]:
                asns.append(fields[0])

        orgs: list[str] = []
        seen: set[str] = set()
        for asn in asns:
            if asn in seen:
                continue
            seen.add(asn)
            try:
                for rdata2 in dns.resolver.resolve(
                    f"AS{asn}.asn.cymru.com", "TXT", lifetime=6
                ):
                    af = [f.strip() for f in rdata2.to_text().strip('"').split("|")]
                    if len(af) > 4 and af[4]:
                        orgs.append(af[4].lower())
            except Exception:
                pass
        return " ".join(orgs)
    except Exception:
        return ""


def _ptr(ip: str) -> str:
    """Return lowercased PTR hostname for *ip*, or '' on failure."""
    try:
        return socket.gethostbyaddr(ip)[0].lower()
    except Exception:
        return ""


def _matches(text: str, keywords: list[str]) -> bool:
    text = text.lower()
    return any(kw in text for kw in keywords)


# ─────────────────────────────────────────────────────────────────────────────
# Internal: tatsu fallback heuristic
# ─────────────────────────────────────────────────────────────────────────────

def _check_tatsu(domain: str) -> Optional[str]:
    """
    Last-resort only: fetch the domain's homepage and search for 'tatsu'
    (a WordPress page builder used on shared/SWIP hosting).
    Returns 'SWIP' if found, 'Hosting' if page loads but tatsu absent,
    None if the page cannot be fetched.
    This does NOT override verified DNS data.
    """
    for scheme in ("https", "http"):
        try:
            url = f"{scheme}://{domain}/"
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; DomainChecker/1.0)"},
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                content = resp.read(102400).decode("utf-8", errors="ignore").lower()
                return "SWIP" if "tatsu" in content else "Hosting"
        except Exception:
            continue
    return None