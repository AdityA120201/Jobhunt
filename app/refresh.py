"""Check every company's job board, update the database, then enrich new jobs:
skills (Claude or keyword list) and embeddings (for semantic search)."""
import logging
import os
import threading
from datetime import datetime, timedelta, timezone

import anthropic
import yaml

from . import db, embeddings, fetchers, llm, location, roles, visa

log = logging.getLogger("jobhunt")
status = {"running": False, "stage": "", "last_run": None, "new_jobs": 0, "errors": [], "companies": 0}
_lock = threading.Lock()


def load_yaml_companies(path: str = "companies.yaml") -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return (yaml.safe_load(f) or {}).get("companies", []) or []


def load_companies() -> list[dict]:
    """Everything to watch: companies.yaml plus companies discovery added."""
    out = load_yaml_companies()
    seen = {(c["ats"], str(c["token"]).lower()) for c in out}
    try:
        with db.connect() as c:
            found = db.rows(c.execute("""SELECT name, ats, token, region, domain FROM companies
                                         WHERE status='watching' ORDER BY id"""))
    except Exception:              # database not set up yet
        found = []
    for co in found:
        if (co["ats"], co["token"].lower()) not in seen:
            out.append({k: v for k, v in co.items() if v is not None})
    return out


def company_info(name: str) -> dict | None:
    return next((c for c in load_companies() if c["name"] == name), None)


def run() -> dict:
    if not _lock.acquire(blocking=False):
        return status                     # a refresh is already going
    try:
        status.update(running=True, errors=[], new_jobs=0, stage="Checking job boards")
        companies = load_companies()
        status["companies"] = len(companies)
        visa.load_sponsor_lists()
        classify_existing()
        with fetchers.client() as client:
            for co in companies:
                status["stage"] = f"Checking {co.get('name')}"
                try:
                    status["new_jobs"] += refresh_company(client, co)
                except Exception as e:     # one broken board shouldn't stop the rest
                    log.warning("%s: %s", co.get("name"), e)
                    status["errors"].append(f"{co.get('name')}: {e}")
        enrich()
        status["last_run"] = db.now()
        return status
    finally:
        status.update(running=False, stage="")
        _lock.release()


SEARCHED = {"amazon", "workday", "apollo"}


def refresh_company(client, co: dict) -> int:
    ats, token, name = co["ats"], co["token"], co["name"]
    fetch = fetchers.FETCHERS.get(ats)
    if not fetch:
        raise ValueError(f"unknown ats '{ats}'")
    prefix = f"{ats}:{token}:"
    with db.connect() as c:
        known = {r["uid"][len(prefix):] for r in c.execute("SELECT uid FROM jobs WHERE uid LIKE %s", (prefix + "%",))}
    options = {k: v for k, v in co.items() if k not in ("name", "ats", "token", "legal_name", "country")}
    try:
        postings = fetch(client, token, known_ids=known, want=lambda title: roles.keep(roles.classify(title)[0]),
                         **options)
    except fetchers.Skip as e:             # e.g. Apollo companies read less often to save credits
        log.info("%s: skipped (%s)", name, e)
        return 0
    if not postings:
        log.info("%s: no open roles listed", name)
        return 0
    ts, seen, params = db.now(), [], []
    source = {"smartrecruiters": "SmartRecruiters", "amazon": "amazon.jobs", "apollo": "Apollo"}.get(ats, ats.capitalize())
    for p in postings:
        category, level = roles.classify(p["title"])
        if not roles.keep(category):
            continue                       # not a software role; any stored copy is closed below
        uid = prefix + str(p["external_id"])
        seen.append(uid)
        country = location.country_of(p["location"], p.get("iso_country")) or co.get("country")
        v, reason = visa.classify(p["description"], country, name, co.get("legal_name"))
        params.append((uid, name, p["title"], p["location"], country, p["url"], p["description"], source,
                       p["posted_at"], ts, ts, v, reason, category, level, ts))
    if not params:
        with db.connect() as c:
            c.execute("UPDATE jobs SET active=FALSE WHERE uid LIKE %s AND active", (prefix + "%",))
        log.info("%s: %d roles, none in software development", name, len(postings))
        return 0
    with db.connect() as c:
        cur = c.cursor()
        # A changed title or description clears skills and embedding so they are rebuilt.
        cur.executemany(
            """INSERT INTO jobs (uid, company, title, location, country, url, description, source,
                                 posted_at, first_seen, last_seen, active, visa, visa_reason, role_category, role_level)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,TRUE,%s,%s,%s,%s)
               ON CONFLICT (uid) DO UPDATE SET
                 location=COALESCE(excluded.location, jobs.location), country=COALESCE(excluded.country, jobs.country),
                 url=excluded.url,
                 posted_at=COALESCE(excluded.posted_at, jobs.posted_at),
                 last_seen=excluded.last_seen, active=TRUE,
                 skills=CASE WHEN changed THEN NULL ELSE jobs.skills END,
                 embedding=CASE WHEN changed THEN NULL ELSE jobs.embedding END,
                 title=excluded.title, role_category=excluded.role_category, role_level=excluded.role_level,
                 description=COALESCE(excluded.description, jobs.description),
                 visa=CASE WHEN excluded.description IS NULL THEN jobs.visa ELSE excluded.visa END,
                 visa_reason=CASE WHEN excluded.description IS NULL THEN jobs.visa_reason ELSE excluded.visa_reason END
               RETURNING (first_seen = %s) AS is_new""".replace(
                "changed", "(excluded.title IS DISTINCT FROM jobs.title OR (excluded.description IS NOT NULL"
                           " AND excluded.description IS DISTINCT FROM jobs.description))"),
            params, returning=True)
        new = 0
        while True:
            row = cur.fetchone()
            new += bool(row and row["is_new"])
            if not cur.nextset():
                break
        # roles that disappeared from the board are closed. Searched sites (Amazon, Workday)
        # only show what matched this time's searches, so there a role must be missing 3 days.
        if ats in SEARCHED:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat(timespec="seconds")
            c.execute("UPDATE jobs SET active=FALSE WHERE uid LIKE %s AND active AND last_seen < %s",
                      (prefix + "%", cutoff))
        elif seen:
            c.execute("UPDATE jobs SET active=FALSE WHERE uid LIKE %s AND active AND NOT (uid = ANY(%s))",
                      (prefix + "%", seen))
    log.info("%s: %d roles, %d software, %d new", name, len(postings), len(params), new)
    return new


def classify_existing():
    """Label stored jobs that predate role classification, and close non-software ones."""
    with db.connect() as c:
        todo = db.rows(c.execute("SELECT id, title FROM jobs WHERE role_category IS NULL"))
        if todo:
            c.cursor().executemany("UPDATE jobs SET role_category=%s, role_level=%s WHERE id=%s",
                                   [(*roles.classify(j["title"]), j["id"]) for j in todo])
        if not roles.keep("other"):
            n = c.execute("UPDATE jobs SET active=FALSE WHERE active AND role_category='other'").rowcount
            if n:
                log.info("Closed %d stored roles outside software development", n)


# ---------- enrichment ----------
def enrich():
    purge_closed()
    extract_skills()
    embed_jobs()


def purge_closed(days: int = 30):
    """Delete roles closed for over a month (keeps free-tier databases small).
    Roles you saved or applied to are kept."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    with db.connect() as c:
        n = c.execute("""DELETE FROM jobs j WHERE NOT j.active AND j.last_seen < %s
                         AND NOT EXISTS (SELECT 1 FROM applications a WHERE a.job_id = j.id)""", (cutoff,)).rowcount
    if n:
        log.info("Removed %d roles closed for more than %d days", n, days)


def close_company_jobs(ats: str, token: str):
    """Hide a company's roles when it's no longer watched."""
    with db.connect() as c:
        c.execute("UPDATE jobs SET active=FALSE WHERE uid LIKE %s", (f"{ats}:{token}:%",))


def extract_skills():
    with db.connect() as c:
        todo = db.rows(c.execute(
            "SELECT id, title, description FROM jobs WHERE active AND skills IS NULL ORDER BY id DESC"))
    if not todo:
        return
    use_claude = llm.enabled()
    cap = int(os.getenv("LLM_SKILLS_MAX", "2000"))      # Claude calls per refresh, in jobs
    batch = 10
    done = 0
    for i in range(0, len(todo), batch):
        chunk = todo[i:i + batch]
        status["stage"] = f"Tagging skills {min(i + batch, len(todo))}/{len(todo)}"
        found, source = {}, "keywords"
        if use_claude and done < cap:
            try:
                found, source = llm.extract_skills_claude(chunk), "claude"
                done += len(chunk)
            except anthropic.AuthenticationError:
                log.warning("Claude rejected ANTHROPIC_API_KEY; using the keyword list for skills")
                status["errors"].append("Claude rejected ANTHROPIC_API_KEY. Skills were tagged from a keyword list.")
                use_claude = False
            except anthropic.APIError as e:
                log.warning("Claude skill extraction failed for a batch: %s", e)
        rows = []
        for j in chunk:
            skills, src = found.get(j["id"]), source
            if not skills:
                skills, src = llm.extract_skills_keywords(j["title"], j["description"]), "keywords"
            rows.append((skills, src, j["id"]))
        with db.connect() as c:
            c.cursor().executemany("UPDATE jobs SET skills=%s, skills_source=%s WHERE id=%s", rows)


def embed_jobs():
    with db.connect() as c:
        todo = db.rows(c.execute(
            """SELECT id, title, company, location, skills, description FROM jobs
               WHERE active AND embedding IS NULL ORDER BY id DESC"""))
    if not todo:
        return
    batch = 64
    for i in range(0, len(todo), batch):
        chunk = todo[i:i + batch]
        status["stage"] = f"Embedding {min(i + batch, len(todo))}/{len(todo)} for semantic search"
        try:
            vecs = embeddings.embed_passages([embeddings.job_text(j) for j in chunk])
        except Exception as e:
            log.warning("Embedding failed: %s", e)
            status["errors"].append(f"Embedding failed: {e}")
            return
        with db.connect() as c:
            c.cursor().executemany("UPDATE jobs SET embedding=%s::vector WHERE id=%s",
                                   [(embeddings.to_pg(v), j["id"]) for v, j in zip(vecs, chunk)])
    status["stage"] = "Building vector index"
    db.ensure_vector_index()
