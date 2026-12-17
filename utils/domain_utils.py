"""
utils/domain_utils.py
Pure helper functions for domain normalisation and root-domain extraction.
No side effects, no I/O.
"""
from __future__ import annotations

import re
from typing import Optional
from urllib.parse import urlparse

DOMAIN_RE = re.compile(r"^(?:[a-zA-Z0-9-]+\.)+[A-Za-z]{2,}$")

# Known compound second-level suffixes where the root is effectively 3 labels.
KNOWN_SLD_SUFFIXES = {
    "com.ph", "net.ph", "org.ph", "gov.ph", "edu.ph",
    "co.uk", "org.uk", "ac.uk", "gov.uk",
    "com.au", "net.au", "org.au",
    "co.nz", "org.nz",
    "co.za", "org.za",
}


def normalize_domain(raw) -> Optional[str]:
    """
    Sanitise a raw cell value into a bare, lowercase domain string.
    Returns None if the value cannot be parsed into a valid domain.
    """
    if raw is None:
        return None
    text = str(raw).strip().replace("\n", " ").strip()
    if not text:
        return None
    if text.lower().startswith(("http://", "https://")):
        parsed = urlparse(text)
        text = parsed.netloc or parsed.path
    text = text.strip().lower()
    if "/" in text:
        text = text.split("/")[0]
    if ":" in text:
        text = text.split(":")[0]
    text = text.strip(".")
    if text.startswith("www."):
        text = text[4:]
    if DOMAIN_RE.match(text):
        return text
    return None


def get_root_domain(domain: str) -> str:
    """
    Return the registerable root domain for *domain*.
    Handles known compound suffixes (co.uk, com.ph, etc.).
    """
    parts = domain.split(".")
    if len(parts) <= 2:
        return domain
    last_two = ".".join(parts[-2:])
    last_three = ".".join(parts[-3:])
    if last_two in KNOWN_SLD_SUFFIXES and len(parts) >= 3:
        return last_three
    return ".".join(parts[-2:])
