"""Pull open roles from public applicant-tracking-system (ATS) job board APIs.

Every fetcher returns a list of dicts with the same keys:
    external_id, title, location, url, description, posted_at, iso_country
"""
import html
import re
from datetime import datetime, timezone

import httpx

HEADERS = {"User-Agent": "jobhunt/1.0 (personal job search tool)"}
TIMEOUT = httpx.Timeout(30.0)


def strip_html(text: str | None) -> str:
    if not text:
        return ""
    text = html.unescape(text)          # Greenhouse sends escaped HTML
    text = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"[ \t]+", " ", html.unescape(text)).strip()


def ms_to_iso(ms) -> str | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="seconds")


def greenhouse(client: httpx.Client, token: str, **_) -> list[dict]:
    r = client.get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs", params={"content": "true"})
    r.raise_for_status()
    out = []
    for j in r.json().get("jobs", []):
        out.append({
            "external_id": str(j["id"]),
            "title": j.get("title", ""),
            "location": (j.get("location") or {}).get("name"),
            "url": j.get("absolute_url"),
            "description": strip_html(j.get("content")),
            "posted_at": j.get("first_published") or j.get("updated_at"),
            "iso_country": None,
        })
    return out


def lever(client: httpx.Client, token: str, region: str | None = None, **_) -> list[dict]:
    host = "api.eu.lever.co" if region == "eu" else "api.lever.co"
    r = client.get(f"https://{host}/v0/postings/{token}", params={"mode": "json"})
    r.raise_for_status()
    out = []
    for j in r.json():
        cats = j.get("categories") or {}
        lists = "\n".join(f"{l.get('text', '')}\n{strip_html(l.get('content'))}" for l in j.get("lists") or [])
        desc = "\n".join(filter(None, [j.get("descriptionPlain"), lists, j.get("additionalPlain")]))
        out.append({
            "external_id": j["id"],
            "title": j.get("text", ""),
            "location": cats.get("location") or ", ".join(cats.get("allLocations") or []),
            "url": j.get("hostedUrl"),
            "description": desc,
            "posted_at": ms_to_iso(j.get("createdAt")),
            "iso_country": j.get("country"),
        })
    return out


def ashby(client: httpx.Client, token: str, **_) -> list[dict]:
    r = client.get(f"https://api.ashbyhq.com/posting-api/job-board/{token}")
    r.raise_for_status()
    out = []
    for j in r.json().get("jobs", []):
        if j.get("isListed") is False:
            continue
        addr = ((j.get("address") or {}).get("postalAddress") or {})
        loc = j.get("location") or ""
        country_txt = addr.get("addressCountry")
        if country_txt and country_txt.lower() not in loc.lower():
            loc = f"{loc}, {country_txt}" if loc else country_txt
        out.append({
            "external_id": j.get("id") or j.get("jobUrl"),
            "title": j.get("title", ""),
            "location": loc,
            "url": j.get("jobUrl") or j.get("applyUrl"),
            "description": j.get("descriptionPlain") or strip_html(j.get("descriptionHtml")),
            "posted_at": j.get("publishedAt"),
            "iso_country": None,
        })
    return out


def smartrecruiters(client: httpx.Client, token: str, known_ids: set[str] = frozenset(), want=None, **_) -> list[dict]:
    base = f"https://api.smartrecruiters.com/v1/companies/{token}/postings"
    out, offset = [], 0
    while True:
        r = client.get(base, params={"limit": 100, "offset": offset})
        r.raise_for_status()
        data = r.json()
        for j in data.get("content", []):
            loc = j.get("location") or {}
            desc = ""
            if want and not want(j.get("name", "")):
                continue                     # a role we don't keep: skip its detail call
            if j["id"] not in known_ids:     # details only for new postings, to stay polite
                try:
                    d = client.get(f"{base}/{j['id']}").json()
                    secs = ((d.get("jobAd") or {}).get("sections") or {})
                    desc = "\n".join(strip_html(s.get("text")) for s in secs.values() if isinstance(s, dict))
                except httpx.HTTPError:
                    pass
            out.append({
                "external_id": j["id"],
                "title": j.get("name", ""),
                "location": ", ".join(filter(None, [loc.get("city"), loc.get("region"),
                                                     "Remote" if loc.get("remote") else None])),
                "url": f"https://jobs.smartrecruiters.com/{token}/{j['id']}",
                "description": desc or None,
                "posted_at": j.get("releasedDate"),
                "iso_country": loc.get("country"),
            })
        offset += 100
        if offset >= data.get("totalFound", 0) or offset >= 1000:
            return out


FETCHERS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby, "smartrecruiters": smartrecruiters}


def client() -> httpx.Client:
    return httpx.Client(headers=HEADERS, timeout=TIMEOUT, follow_redirects=True)
