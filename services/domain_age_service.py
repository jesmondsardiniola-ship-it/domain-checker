from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse
import requests


DEFAULT_TIMEOUT = 8
HEADERS = {
    "Accept": "application/rdap+json, application/json;q=0.9, */*;q=0.8",
    "User-Agent": "DomainCheckerPro-v3/1.0",
}


def normalize_domain(domain: str) -> str:
    """
    Cleans raw user/sheet input into a bare lowercase domain name.
    Example: 'https://www.Example.com/path' -> 'example.com'
    """
    raw = (domain or "").strip().lower()
    if not raw:
        return ""

    if "://" in raw:
        parsed = urlparse(raw)
        host = parsed.netloc or parsed.path
    else:
        host = raw.split("/", 1)[0]

    # Strip userinfo or port if present
    if "@" in host:
        host = host.rsplit("@", 1)[1]
    if ":" in host and not host.startswith("["):
        host = host.split(":", 1)[0]

    host = host.strip(".")
    if host.startswith("www."):
        host = host[4:]

    return host


def _parse_rdap_date(date_str: str | None) -> datetime | None:
    if not date_str or not isinstance(date_str, str):
        return None
    try:
        cleaned = date_str.strip()
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _extract_event_date(events: list[dict[str, Any]], target_actions: tuple[str, ...]) -> datetime | None:
    for action in target_actions:
        for ev in events:
            if not isinstance(ev, dict):
                continue
            ev_action = str(ev.get("eventAction") or "").strip().lower()
            if ev_action == action:
                dt = _parse_rdap_date(ev.get("eventDate"))
                if dt is not None:
                    return dt
    return None


def classify_age_legitimacy(age_days: int | None, error_state: str | None = None) -> dict[str, str]:
    """
    Returns both a short status label and a plain-language reason for UI/reports.
    """
    if error_state == "invalid_domain":
        return {
            "age_legitimacy": "Invalid Domain",
            "age_reason": "Domain format could not be normalized.",
        }
    if error_state == "lookup_failed":
        return {
            "age_legitimacy": "Lookup Failed",
            "age_reason": "RDAP request timed out or returned an error.",
        }
    if age_days is None:
        return {
            "age_legitimacy": "Unknown (Redacted)",
            "age_reason": "Registration date is not exposed in RDAP.",
        }

    if age_days < 30:
        return {
            "age_legitimacy": "High Risk (<30d)",
            "age_reason": f"Registered {age_days} day(s) ago; high risk for newly spun-up domains.",
        }
    if age_days < 180:
        return {
            "age_legitimacy": "Young (Warm-up)",
            "age_reason": f"Registered {age_days} day(s) ago; suitable only with gradual warm-up.",
        }
    if age_days < 730:
        return {
            "age_legitimacy": "Established",
            "age_reason": f"Registered {age_days} day(s) ago (~{age_days // 30} months).",
        }
    years = round(age_days / 365.25, 1)
    return {
        "age_legitimacy": "Aged / Trusted",
        "age_reason": f"Registered {age_days} day(s) ago (~{years} yrs).",
    }


def fetch_rdap_payload(domain: str, timeout: int = DEFAULT_TIMEOUT) -> tuple[dict[str, Any] | None, str | None]:
    """
    Queries rdap.org for the domain's RDAP JSON record.
    Returns (data_dict, error_code_or_none).
    """
    url = f"https://rdap.org/domain/{domain}"
    try:
        resp = requests.get(url, timeout=timeout, headers=HEADERS)
        if resp.status_code == 404:
            return None, "not_found"
        if resp.status_code != 200:
            return None, "lookup_failed"
        payload = resp.json()
        if not isinstance(payload, dict):
            return None, "lookup_failed"
        return payload, None
    except requests.RequestException:
        return None, "lookup_failed"
    except ValueError:
        return None, "lookup_failed"


def get_domain_age_info(domain: str, timeout: int = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """
    Main entry point for Domain Age Legitimacy check.
    Returns a dictionary ready to merge into scan results or sheet rows.
    """
    cleaned = normalize_domain(domain)
    now = datetime.now(timezone.utc)

    if not cleaned or "." not in cleaned:
        legit = classify_age_legitimacy(None, error_state="invalid_domain")
        return {
            "domain": cleaned or domain,
            "created_date": None,
            "age_days": None,
            "age_formatted": "—",
            "age_legitimacy": legit["age_legitimacy"],
            "age_reason": legit["age_reason"],
            "rdap_source": "rdap.org",
        }

    payload, err = fetch_rdap_payload(cleaned, timeout=timeout)
    if err == "lookup_failed" or payload is None:
        legit = classify_age_legitimacy(None, error_state="lookup_failed")
        return {
            "domain": cleaned,
            "created_date": None,
            "age_days": None,
            "age_formatted": "—",
            "age_legitimacy": legit["age_legitimacy"],
            "age_reason": legit["age_reason"],
            "rdap_source": "rdap.org",
        }

    events = payload.get("events")
    if not isinstance(events, list):
        events = []

    created_dt = _extract_event_date(events, ("registration", "creation"))
    if created_dt is None:
        legit = classify_age_legitimacy(None)
        return {
            "domain": cleaned,
            "created_date": None,
            "age_days": None,
            "age_formatted": "—",
            "age_legitimacy": legit["age_legitimacy"],
            "age_reason": legit["age_reason"],
            "rdap_source": "rdap.org",
        }

    age_days = max(0, (now - created_dt).days)
    years = age_days // 365
    rem_days = age_days % 365
    if years > 0:
        age_formatted = f"{years}y {rem_days}d"
    else:
        age_formatted = f"{age_days}d"

    legit = classify_age_legitimacy(age_days)

    return {
        "domain": cleaned,
        "created_date": created_dt.strftime("%Y-%m-%d"),
        "age_days": age_days,
        "age_formatted": age_formatted,
        "age_legitimacy": legit["age_legitimacy"],
        "age_reason": legit["age_reason"],
        "rdap_source": "rdap.org",
    }


if __name__ == "__main__":
    for test_domain in ["google.com", "github.com", "example.com"]:
        print(test_domain, "->", get_domain_age_info(test_domain))