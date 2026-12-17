"""Apollo.io: recruiters and job postings (set APOLLO_API_KEY).

Recruiters
  1. People search (mixed_people/api_search) finds recruiters at a company by title.
     It costs 0 credits but returns no email and only part of the last name.
  2. "Reveal email" (people/match) gets one person's work email and LinkedIn for
     1 credit, and only when Apollo has data. So credits go only on people you pick.

Jobs
  Companies with `ats: apollo` in companies.yaml get their job postings from Apollo
  (organizations/{id}/job_postings, 1 credit per page). That covers companies whose
  own careers sites can't be read, such as Microsoft. Postings have a title, location,
  date and link (usually LinkedIn) but no description. To save credits they're
  re-read once every APOLLO_JOBS_HOURS (default 24), not on every refresh.

A scoped API key needs: api/v1/mixed_people/api_search, api/v1/people/match,
api/v1/organizations/enrich and api/v1/organizations/job_postings.
"""
import os
from datetime import datetime, timedelta, timezone

import httpx

from . import db

BASE = "https://api.apollo.io/api/v1"
RECRUITER_TITLES = ["recruiter", "technical recruiter", "talent acquisition", "university recruiter",
                    "campus recruiter", "sourcer", "talent partner"]


class ApolloError(RuntimeError):
    pass


def enabled() -> bool:
    return bool(os.getenv("APOLLO_API_KEY"))


FRIENDLY = {
    "AUTH.AUTHENTICATION.API_KEY_INVALID": "Apollo rejected APOLLO_API_KEY. Check the key in .env.",
    "AUTH.AUTHORIZATION.API_ACCESS_NOT_ENABLED": "Your Apollo plan doesn't include API access.",
    "AUTH.AUTHORIZATION.ENDPOINT_ACCESS_DENIED": "Your Apollo plan doesn't allow {path}.",
    "AUTH.AUTHORIZATION.ENDPOINT_SCOPE_NOT_GRANTED": "Your Apollo API key isn't allowed to call {path}. "
                                                     "Add it to the key's scopes, or use a master key.",
    "USAGE.RATE_LIMIT.API_RATE_LIMIT_EXCEEDED": "Apollo's rate limit was reached. Try again later.",
    "USAGE.RATE_LIMIT.PLATFORM_RATE_LIMIT": "Apollo is busy. Try again in a minute.",
}


def call(method: str, path: str, params=None, json=None) -> dict:
    if not enabled():
        raise ApolloError("Add APOLLO_API_KEY to your .env file to use Apollo.")
    r = httpx.request(method, BASE + path, params=params, json=json, timeout=60,
                      headers={"x-api-key": os.environ["APOLLO_API_KEY"], "Cache-Control": "no-cache",
                               "Content-Type": "application/json", "Accept": "application/json"})
    if r.status_code >= 400:
        try:
            body = r.json()
        except ValueError:
            body = {}
        details = body.get("error_details") or {}
        code = details.get("code", "")
        if code in FRIENDLY:
            raise ApolloError(FRIENDLY[code].format(path=path.lstrip("/")))
        msg = details.get("message") or body.get("error") or body.get("message") or r.text[:200]
        raise ApolloError(f"Apollo error {r.status_code}: {msg}")
    return r.json()


# ---------- recruiters ----------
def find_recruiters(company: str, domain: str, location: str | None = None) -> int:
    """Free people search. Saves recruiters without emails. Returns how many are new."""
    params = [("q_organization_domains_list[]", domain), ("page", 1), ("per_page", 25)]
    params += [("person_titles[]", t) for t in RECRUITER_TITLES]
    if location:
        params.append(("person_locations[]", location))
    data = call("POST", "/mixed_people/api_search", params=params)
    saved = 0
    with db.connect() as c:
        for p in data.get("people", []):
            name = " ".join(filter(None, [p.get("first_name"), p.get("last_name_obfuscated")])) or None
            cur = c.execute(
                """INSERT INTO recruiters (company, name, title, email, verified, apollo_id, has_email,
                                           source, found_at)
                   VALUES (%s,%s,%s,NULL,FALSE,%s,%s,'Apollo',%s) ON CONFLICT DO NOTHING""",
                (company, name, p.get("title"), p.get("id"), bool(p.get("has_email")), db.now()))
            saved += cur.rowcount
    return saved


def reveal(rec_id: int) -> dict:
    """Work email, full name and LinkedIn for one saved recruiter (1 credit if found)."""
    with db.connect() as c:
        rec = c.execute("SELECT * FROM recruiters WHERE id=%s", (rec_id,)).fetchone()
    if not rec or not rec.get("apollo_id"):
        raise ApolloError("This recruiter didn't come from Apollo.")
    person = call("POST", "/people/match", params={"id": rec["apollo_id"]}).get("person") or {}
    email = person.get("email")
    if not email or "email_not_unlocked" in email:
        with db.connect() as c:
            c.execute("UPDATE recruiters SET has_email=FALSE WHERE id=%s", (rec_id,))
        raise ApolloError("Apollo has no email for this person.")
    with db.connect() as c:
        dup = c.execute("SELECT id FROM recruiters WHERE email=%s AND id<>%s", (email, rec_id)).fetchone()
        if dup:                                   # already found through Hunter: keep that row
            c.execute("DELETE FROM recruiters WHERE id=%s", (rec_id,))
            return {"email": email, "merged_into": dup["id"]}
        c.execute("""UPDATE recruiters SET email=%s, verified=%s, name=COALESCE(%s, name),
                                           title=COALESCE(%s, title), linkedin=COALESCE(%s, linkedin)
                     WHERE id=%s""",
                  (email, person.get("email_status") == "verified", person.get("name"),
                   person.get("title"), person.get("linkedin_url"), rec_id))
    return {"email": email}


# ---------- job postings ----------
def org_id(domain: str) -> str:
    """Apollo organization id for a domain; looked up once (1 credit) and remembered."""
    key = f"apollo_org:{domain}"
    with db.connect() as c:
        cached = db.get_setting(c, key)
    if cached:
        return cached
    org = call("GET", "/organizations/enrich", params={"domain": domain}).get("organization") or {}
    if not org.get("id"):
        raise ApolloError(f"Apollo doesn't know a company at {domain}.")
    with db.connect() as c:
        db.set_setting(c, key, org["id"])
    return org["id"]


def due(domain: str) -> bool:
    hours = float(os.getenv("APOLLO_JOBS_HOURS", "24"))
    with db.connect() as c:
        last = db.get_setting(c, f"apollo_jobs_last:{domain}")
    return not last or datetime.fromisoformat(last) < datetime.now(timezone.utc) - timedelta(hours=hours)


def job_postings(domain: str, max_pages: int = 2, per_page: int = 500) -> list[dict]:
    oid = org_id(domain)
    out = []
    for page in range(1, max_pages + 1):
        data = call("GET", f"/organizations/{oid}/job_postings", params={"page": page, "per_page": per_page})
        posts = data.get("organization_job_postings") or []
        out += posts
        if len(posts) < per_page:
            break
    with db.connect() as c:
        db.set_setting(c, f"apollo_jobs_last:{domain}", db.now())
    return out
