"""Find recruiters at a company through the Hunter.io domain-search API.

Hunter returns professional email addresses it has found publicly for a
domain, with the person's job title and a deliverability check. Set
HUNTER_API_KEY in .env (the free plan covers a few dozen searches a month).
"""
import os
import re

import httpx

from . import db

RECRUITING = re.compile(r"recruit|talent|hiring|acquisition|sourc|people\s+partner|hr\b|human\s+resources", re.I)


def enabled() -> bool:
    return bool(os.getenv("HUNTER_API_KEY"))


def find(company: str, domain: str) -> int:
    """Look up recruiters for one company. Returns how many new contacts were saved."""
    key = os.getenv("HUNTER_API_KEY")
    if not key:
        raise RuntimeError("Add HUNTER_API_KEY to your .env file to find recruiters.")
    r = httpx.get("https://api.hunter.io/v2/domain-search",
                  params={"domain": domain, "department": "hr", "limit": 10, "api_key": key},
                  timeout=30)
    if r.status_code == 401:
        raise RuntimeError("Hunter rejected the API key. Check HUNTER_API_KEY in .env.")
    if r.status_code == 429:
        raise RuntimeError("Hunter's monthly search limit is used up.")
    r.raise_for_status()
    saved = 0
    with db.connect() as c:
        for e in r.json().get("data", {}).get("emails", []):
            title = e.get("position") or ""
            if title and not RECRUITING.search(title):
                continue
            name = " ".join(filter(None, [e.get("first_name"), e.get("last_name")])) or None
            verified = (e.get("verification") or {}).get("status") == "valid"
            cur = c.execute(
                """INSERT INTO recruiters
                   (company, name, title, email, verified, confidence, linkedin, source, found_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (email) DO NOTHING""",
                (company, name, title or None, e.get("value"), verified, e.get("confidence"),
                 e.get("linkedin"), "Hunter.io", db.now()))
            saved += cur.rowcount
    return saved
