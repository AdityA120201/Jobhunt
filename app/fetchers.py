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


# ---------- large employers: searched by role, not read in full ----------
# Their boards list thousands of roles, so they're searched with role keywords
# (`search:` in companies.yaml, or these defaults) and capped per search.
DEFAULT_SEARCH = ["software engineer", "software developer", "backend developer",
                  "frontend developer", "full stack developer", "technical consultant"]


def amazon(client: httpx.Client, token: str, search=None, countries=None, max_per_search: int = 300,
           want=None, **_) -> list[dict]:
    """amazon.jobs, Amazon's own careers site. Its search returns descriptions, so one
    request per 100 roles. countries: ISO-3 codes such as IND or USA (optional)."""
    out, seen = [], set()
    for q in search or ["software development engineer", "frontend engineer", "full stack engineer",
                        "solutions architect"]:
        for country in countries or [None]:
            offset = 0
            while offset < max_per_search:
                params = {"base_query": q, "offset": offset, "result_limit": 100, "sort": "recent"}
                if country:
                    params["country"] = country
                r = client.get("https://www.amazon.jobs/en/search.json", params=params)
                r.raise_for_status()
                data = r.json()
                for j in data.get("jobs", []):
                    jid = str(j.get("id_icims") or j.get("id"))
                    if jid in seen or (want and not want(j.get("title", ""))):
                        continue
                    seen.add(jid)
                    desc = "\n\n".join(filter(None, [strip_html(j.get("description")),
                                                     "Basic qualifications:\n" + strip_html(j.get("basic_qualifications")) if j.get("basic_qualifications") else None,
                                                     "Preferred qualifications:\n" + strip_html(j.get("preferred_qualifications")) if j.get("preferred_qualifications") else None]))
                    try:
                        posted = datetime.strptime(j.get("posted_date", ""), "%B %d, %Y").replace(tzinfo=timezone.utc).isoformat()
                    except ValueError:
                        posted = None
                    out.append({
                        "external_id": jid,
                        "title": j.get("title", ""),
                        "location": j.get("normalized_location") or j.get("location"),
                        "url": "https://www.amazon.jobs" + (j.get("job_path") or ""),
                        "description": desc,
                        "posted_at": posted,
                        "iso_country": j.get("country_code"),
                    })
                offset += 100
                if offset >= data.get("hits", 0):
                    break
    return out


def workday(client: httpx.Client, token: str, host: str = None, site: str = None, search=None,
            max_per_search: int = 200, max_new_details: int = 150, known_ids: set[str] = frozenset(),
            want=None, **_) -> list[dict]:
    """A Workday careers site, e.g. accenture.wd103.myworkdayjobs.com/AccentureCareers
    (token = accenture, host = accenture.wd103.myworkdayjobs.com, site = AccentureCareers).
    The search list has titles only, so each new role's page is read once for its
    description and location; at most max_new_details per refresh, the rest next time."""
    if not host or not site:
        raise ValueError("workday companies need host: and site: in companies.yaml")
    base = f"https://{host}/wday/cxs/{token}/{site}"
    listed, seen = [], set()
    for q in search or DEFAULT_SEARCH:
        offset = 0
        while offset < max_per_search:
            r = client.post(f"{base}/jobs", json={"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": q})
            r.raise_for_status()
            data = r.json()
            posts = data.get("jobPostings", [])
            for j in posts:
                path = j.get("externalPath") or ""
                jid = path.rsplit("/", 1)[-1]
                if not jid or jid in seen or (want and not want(j.get("title", ""))):
                    continue
                seen.add(jid)
                listed.append((jid, path, j))
            offset += 20
            if not posts or offset >= data.get("total", 0):
                break
    out, fetched = [], 0
    for jid, path, j in listed:
        item = {"external_id": jid, "title": j.get("title", ""), "location": None,
                "url": f"https://{host}/en-US/{site}{path}", "description": None, "posted_at": None,
                "iso_country": None}
        if jid not in known_ids:
            if fetched >= max_new_details:
                continue                       # picked up on a later refresh
            fetched += 1
            try:
                info = client.get(base + path).json().get("jobPostingInfo", {})
                country = (info.get("country") or {}).get("descriptor")
                item.update(description=strip_html(info.get("jobDescription")),
                            location=", ".join(filter(None, [info.get("location"), country])),
                            posted_at=info.get("startDate"))
            except (httpx.HTTPError, ValueError):
                continue
        out.append(item)
    return out


class Skip(Exception):
    """Raised by a fetcher that has nothing to do this time (not an error)."""


def apollo(client: httpx.Client, token: str, domain: str = None, countries=None, want=None, **_) -> list[dict]:
    """Job postings Apollo.io has collected for a company (needs APOLLO_API_KEY and domain:).
    Read at most once every APOLLO_JOBS_HOURS because each page costs an Apollo credit.
    Apollo gives no description, so these jobs are matched on title only."""
    from . import apollo as ap
    if not domain:
        raise ValueError("apollo companies need domain: in companies.yaml")
    if not ap.enabled():
        raise Skip("no APOLLO_API_KEY")
    if not ap.due(domain):
        raise Skip("read recently")
    from .location import ISO, country_of
    wanted = {ISO.get(c.lower(), c) for c in countries or []}       # IND, IN or India all mean India
    out = []
    for j in ap.job_postings(domain):
        title = j.get("title") or ""
        if not j.get("id") or (want and not want(title)):
            continue
        loc = ", ".join(filter(None, [j.get("city"), j.get("state"), j.get("country")])) or None
        if wanted and country_of(loc) not in wanted:
            continue
        out.append({"external_id": j["id"], "title": title, "location": loc, "url": j.get("url"),
                    "description": None, "posted_at": j.get("posted_at"), "iso_country": None})
    return out


FETCHERS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby, "smartrecruiters": smartrecruiters,
            "amazon": amazon, "workday": workday, "apollo": apollo}


def client() -> httpx.Client:
    return httpx.Client(headers=HEADERS, timeout=TIMEOUT, follow_redirects=True)
