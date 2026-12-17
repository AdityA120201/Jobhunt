"""Find new companies to watch, the way the freeCodeCamp article finds job pages.

Two sources of candidate companies:
  search  Google searches restricted to the job-board sites, e.g.
          site:jobs.lever.co "data engineer" "Bengaluru", through SerpApi
          (free plan: 250 searches a month; set SERPAPI_API_KEY). Every result link
          names a board, like jobs.lever.co/<company>/<job id>.
  claude  Claude suggests companies likely to be hiring for the role and guesses
          their board name (set ANTHROPIC_API_KEY). Guesses are only kept if the
          board really exists and belongs to that company.

Every candidate is checked against the board's public API: it must exist and
list open roles. Companies with roles matching the search are added to the watch
list (up to DISCOVERY_MAX_WATCHED), the rest are kept as suggestions. Their jobs
then come in through the normal refresh, for free, from then on.
"""
import logging
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import anthropic
import httpx
from pydantic import BaseModel, Field

from . import db, fetchers, llm

log = logging.getLogger("jobhunt")

status = {"running": False, "stage": "", "last": None, "error": None}
_lock = threading.Lock()

# One Google search per board site, so each site gets its own 10 results.
SITES = {
    "greenhouse": "(site:boards.greenhouse.io OR site:job-boards.greenhouse.io)",
    "lever": "site:jobs.lever.co",
    "ashby": "site:jobs.ashbyhq.com",
    "smartrecruiters": "site:jobs.smartrecruiters.com",
}
NOT_TOKENS = {"embed", "v1", "jobs", "job", "api", "search", "careers", "apply", "share", "en", "en-us"}
BOARD_URL = {"greenhouse": "https://boards.greenhouse.io/{t}", "lever": "https://jobs.lever.co/{t}",
             "ashby": "https://jobs.ashbyhq.com/{t}", "smartrecruiters": "https://jobs.smartrecruiters.com/{t}"}


def serpapi_enabled() -> bool:
    return bool(os.getenv("SERPAPI_API_KEY"))


def monthly_limit() -> int:
    return int(os.getenv("SERPAPI_MONTHLY_LIMIT", "200"))


def max_watched() -> int:
    return int(os.getenv("DISCOVERY_MAX_WATCHED", "25"))


def _usage_key() -> str:
    return "serpapi_used:" + datetime.now(timezone.utc).strftime("%Y-%m")


def searches_used() -> int:
    with db.connect() as c:
        return int(db.get_setting(c, _usage_key()) or 0)


def board_url(ats: str, token: str) -> str:
    return BOARD_URL[ats].format(t=token)


# ---------- parse board links ----------
def parse_board(url: str) -> tuple[str, str, str | None] | None:
    """(ats, token, region) from a job-board link, or None."""
    try:
        u = urlparse(url)
    except ValueError:
        return None
    host, parts = (u.hostname or "").lower(), [p for p in u.path.split("/") if p]
    ats = region = None
    if host in ("boards.greenhouse.io", "job-boards.greenhouse.io"):
        ats = "greenhouse"
        if parts[:1] == ["embed"]:
            parts = parse_qs(u.query).get("for", [])
    elif host in ("jobs.lever.co", "jobs.eu.lever.co"):
        ats, region = "lever", ("eu" if ".eu." in host else None)
    elif host == "jobs.ashbyhq.com":
        ats = "ashby"
    elif host in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com"):
        ats = "smartrecruiters"
    if not ats or not parts:
        return None
    token = parts[0]
    if token.lower() in NOT_TOKENS or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}", token):
        return None
    return ats, token, region


def name_from_title(ats: str, title: str) -> str | None:
    """Company name from a search result title, where the board's format allows."""
    t = re.sub(r"\s+", " ", title or "").strip()
    if ats == "greenhouse" and (m := re.search(r"\bat (.+?)(?: - |$)", t)):
        return m.group(1).strip()
    if ats == "lever" and " - " in t:
        return t.split(" - ")[0].strip()
    if ats == "ashby" and " @ " in t:
        return t.split(" @ ")[-1].strip()
    return None


# ---------- candidate sources ----------
def search_candidates(role: str, location: str | None) -> tuple[dict, int]:
    """Google results through SerpApi. Returns ({(ats, token_lower): info}, searches used)."""
    found, used = {}, 0
    for ats, site in SITES.items():
        if searches_used() + 1 > monthly_limit():
            log.info("SerpApi monthly limit (%d) reached; skipping the remaining searches", monthly_limit())
            break
        q = f'{site} "{role}"' + (f' "{location}"' if location else "")
        status["stage"] = f"Searching Google: {ats}"
        r = httpx.get("https://serpapi.com/search", timeout=60,
                      params={"engine": "google", "q": q, "api_key": os.environ["SERPAPI_API_KEY"], "hl": "en"})
        data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        err = data.get("error")
        if err and "hasn't returned any results" in err:
            err = None                     # an empty result is not a failure
        elif r.status_code >= 400 or err:
            raise RuntimeError(f"SerpApi: {err or r.status_code}")
        used += 1
        with db.connect() as c:
            db.set_setting(c, _usage_key(), str(int(db.get_setting(c, _usage_key()) or 0) + 1))
        for res in data.get("organic_results", []):
            b = parse_board(res.get("link", ""))
            if b:
                key = (b[0], b[1].lower())
                found.setdefault(key, {"ats": b[0], "token": b[1], "region": b[2], "source": "search",
                                       "name": name_from_title(b[0], res.get("title", ""))})
    return found, used


class Suggestion(BaseModel):
    name: str
    ats: str = Field(description="greenhouse, lever, ashby or smartrecruiters")
    token: str = Field(description="The board name in the careers URL, e.g. 'stripe' in boards.greenhouse.io/stripe")
    domain: str = Field(description="The company's main website domain, e.g. stripe.com")


class SuggestionList(BaseModel):
    companies: list[Suggestion]


SUGGEST_PROMPT = """I'm looking for a job as: {role}{where}.
Suggest up to 25 companies likely to have open roles like this right now that post their
jobs on Greenhouse (boards.greenhouse.io/<token>), Lever (jobs.lever.co/<token>),
Ashby (jobs.ashbyhq.com/<token>) or SmartRecruiters (jobs.smartrecruiters.com/<token>).
For each, give the platform and your best guess of the board token from the careers URL.
Prefer companies you're fairly sure use one of these platforms. Mix well-known names with
smaller and mid-sized companies. Every suggestion is checked against the real job board,
so a wrong guess is harmless. Skip these companies, which I already know about:
{known}"""


def claude_candidates(role: str, location: str | None, known_names: list[str]) -> dict:
    status["stage"] = "Asking Claude for companies"
    resp = llm.client().beta.messages.parse(
        model=os.getenv("DISCOVERY_MODEL", "claude-opus-5-5"),
        max_tokens=8000,
        output_config={"effort": "low"},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": SUGGEST_PROMPT.format(
            role=role, where=f" in {location}" if location else "",
            known=", ".join(sorted(known_names)[:300]) or "(none)")}],
        output_format=SuggestionList,
    )
    if resp.stop_reason == "refusal" or resp.parsed_output is None:
        return {}
    out = {}
    for s in resp.parsed_output.companies:
        ats = s.ats.strip().lower()
        token = s.token.strip().strip("/").split("/")[-1]
        if ats in SITES and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}", token):
            out.setdefault((ats, token.lower()), {"ats": ats, "token": token, "region": None, "source": "claude",
                                                   "name": s.name.strip(), "domain": s.domain.strip().lower() or None})
    return out


# ---------- verify against the board APIs ----------
def probe(client: httpx.Client, ats: str, token: str, region: str | None = None) -> dict | None:
    """Light check of a board. Returns name (if the API gives one), job titles/locations and
    some description text, or None if the board doesn't exist or has no open roles."""
    try:
        if ats == "greenhouse":
            r = client.get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs")
            if r.status_code != 200:
                return None
            jobs = r.json().get("jobs", [])
            info = client.get(f"https://boards-api.greenhouse.io/v1/boards/{token}")
            name = info.json().get("name") if info.status_code == 200 else None
            return {"name": name, "jobs": [(j.get("title", ""), (j.get("location") or {}).get("name") or "") for j in jobs],
                    "text": ""}
        if ats == "lever":
            host = "api.eu.lever.co" if region == "eu" else "api.lever.co"
            r = client.get(f"https://{host}/v0/postings/{token}", params={"mode": "json"})
            if r.status_code != 200 or not isinstance(r.json(), list):
                return None
            jobs = r.json()
            return {"name": None, "jobs": [(j.get("text", ""), (j.get("categories") or {}).get("location") or "") for j in jobs],
                    "text": " ".join((j.get("descriptionPlain") or "")[:1500] for j in jobs[:15])}
        if ats == "ashby":
            r = client.get(f"https://api.ashbyhq.com/posting-api/job-board/{token}")
            if r.status_code != 200:
                return None
            jobs = [j for j in r.json().get("jobs", []) if j.get("isListed") is not False]
            return {"name": None, "jobs": [(j.get("title", ""), j.get("location") or "") for j in jobs],
                    "text": " ".join((j.get("descriptionPlain") or "")[:1500] for j in jobs[:15])}
        if ats == "smartrecruiters":
            r = client.get(f"https://api.smartrecruiters.com/v1/companies/{token}/postings", params={"limit": 100})
            if r.status_code != 200:
                return None
            data = r.json()
            content = data.get("content", [])
            name = ((content[0].get("company") or {}).get("name")) if content else None
            jobs = [(j.get("name", ""), ", ".join(filter(None, [(j.get("location") or {}).get("city"),
                                                                 (j.get("location") or {}).get("country")])))
                    for j in content]
            return {"name": name, "jobs": jobs, "text": "", "total": data.get("totalFound", len(jobs))}
    except (httpx.HTTPError, ValueError):
        return None
    return None


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def name_matches(hint: str, board_name: str | None, text: str) -> bool:
    """Does a Claude-guessed board really belong to the suggested company?"""
    h = _norm(re.sub(r"\b(inc|llc|ltd|limited|corp|corporation|technologies|labs?)\b\.?", "", (hint or "").lower()))
    if not h:
        return False
    if board_name:
        b = _norm(board_name)
        return h in b or b in h
    return h in _norm(text)


def matching_count(jobs: list[tuple[str, str]], role: str, location: str | None) -> int:
    words = [w for w in re.findall(r"[a-z0-9+#]+", role.lower()) if len(w) > 2 or w in ("ai", "ml", "qa", "ui", "ux")]
    loc = (location or "").lower().strip()
    n = 0
    for title, where in jobs:
        t, w = title.lower(), (where or "").lower()
        if all(x in t for x in words) and (not loc or loc in w or "remote" in w):
            n += 1
    return n


def verify(client: httpx.Client, cand: dict, role: str, location: str | None) -> dict | None:
    ats, token = cand["ats"], cand["token"]
    tries = [(ats, token)]
    if cand["source"] == "claude":           # guessed boards: try spelling and platform variants
        variants = list(dict.fromkeys([token, token.lower(), re.sub(r"[-_.]", "", token.lower())]))
        tries = [(ats, v) for v in variants] + [(a, variants[0].lower()) for a in SITES if a != ats]
    for a, t in tries:
        p = probe(client, a, t, cand.get("region"))
        if not p or not p["jobs"]:
            continue
        if cand["source"] == "claude" and not name_matches(cand["name"], p["name"], p["text"]):
            continue
        return {**cand, "ats": a, "token": t, "name": p["name"] or cand.get("name") or t.replace("-", " ").title(),
                "total_jobs": p.get("total", len(p["jobs"])), "matching_jobs": matching_count(p["jobs"], role, location)}
    return None


# ---------- run ----------
def known_boards() -> tuple[set, list[str]]:
    """(ats, token) keys and names of companies already in companies.yaml or the database."""
    from .refresh import load_yaml_companies
    keys, names = set(), []
    for co in load_yaml_companies():
        keys.add((co["ats"], str(co["token"]).lower())); names.append(co["name"])
    with db.connect() as c:
        for r in c.execute("SELECT ats, token, name FROM companies"):
            keys.add((r["ats"], r["token"].lower())); names.append(r["name"])
    return keys, names


def discover(role: str, location: str | None = None, auto_add: bool = True) -> dict:
    """Find, verify and store companies for one search. Returns a summary."""
    role, location = role.strip(), (location or "").strip() or None
    known, known_names = known_boards()
    candidates, used, notes = {}, 0, []
    if serpapi_enabled():
        if searches_used() >= monthly_limit():
            notes.append(f"Google search skipped: this month's {monthly_limit()} searches are used up.")
        else:
            try:
                found, used = search_candidates(role, location)
                candidates.update(found)
                if used < len(SITES):
                    notes.append(f"Reached this month's limit of {monthly_limit()} Google searches; "
                                 f"searched {used} of {len(SITES)} job-board sites.")
            except (RuntimeError, httpx.HTTPError) as e:
                notes.append(str(e))
    if llm.enabled():
        try:
            for k, v in claude_candidates(role, location, known_names).items():
                candidates.setdefault(k, v)
        except anthropic.AuthenticationError:
            notes.append("Claude rejected ANTHROPIC_API_KEY, so there are no Claude suggestions. Check the key in .env.")
        except anthropic.APIError as e:
            log.warning("Claude company suggestions failed: %s", e)
            notes.append("Claude couldn't suggest companies this time.")
    if not serpapi_enabled() and not llm.enabled():
        raise RuntimeError("Add SERPAPI_API_KEY or ANTHROPIC_API_KEY to .env to discover companies.")
    new = [c for k, c in candidates.items() if k not in known]
    status["stage"] = f"Checking {len(new)} job boards"
    with fetchers.client() as client, ThreadPoolExecutor(max_workers=6) as pool:
        verified = [v for v in pool.map(lambda c: verify(client, c, role, location), new) if v]
    added = suggested = 0
    query = role + (f" · {location}" if location else "")
    with db.connect() as c:
        watching = c.execute("SELECT COUNT(*) AS n FROM companies WHERE status='watching'").fetchone()["n"]
        for v in sorted(verified, key=lambda v: -v["matching_jobs"]):
            if (v["ats"], v["token"].lower()) in known:      # a guessed variant can land on a known board
                continue
            known.add((v["ats"], v["token"].lower()))
            st = "suggested"
            if auto_add and v["matching_jobs"] > 0 and watching < max_watched():
                st, watching = "watching", watching + 1
            added += st == "watching"; suggested += st == "suggested"
            c.execute("""INSERT INTO companies (name, ats, token, region, domain, status, source, query,
                                                total_jobs, matching_jobs, found_at)
                         VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                      (v["name"], v["ats"], v["token"], v.get("region"), v.get("domain"), st, v["source"], query,
                       v["total_jobs"], v["matching_jobs"], db.now()))
    log.info("Discovery '%s': %d candidates, %d new, %d verified, %d watching, %d suggested",
             query, len(candidates), len(new), len(verified), added, suggested)
    return {"query": query, "searches_used": used, "candidates": len(candidates), "new": len(new),
            "verified": len(verified), "added": added, "suggested": suggested, "notes": notes}


def run(role: str, location: str | None = None, auto_add: bool = True) -> dict:
    """Run one discovery in the foreground thread that calls it, then refresh if companies were added."""
    from . import refresh
    if not _lock.acquire(blocking=False):
        return status
    try:
        status.update(running=True, error=None, stage="Starting")
        try:
            result = discover(role, location, auto_add)
            status["last"] = result
        except Exception as e:
            log.warning("Discovery failed: %s", e)
            status["error"] = str(e)
            return status
    finally:
        status.update(running=False, stage="")
        _lock.release()
    if result["added"]:
        refresh.run()          # bring in the new companies' jobs right away
    return status


DEFAULT_QUERIES = ["software engineer", "backend engineer", "frontend engineer",
                   "full stack developer", "technical consultant"]


def seed_default_queries():
    """First start only: save weekly searches for the default software roles.
    They run once SERPAPI_API_KEY or ANTHROPIC_API_KEY is set. Deleting them sticks."""
    with db.connect() as c:
        if db.get_setting(c, "default_queries_seeded"):
            return
        for role in DEFAULT_QUERIES:
            c.execute("""INSERT INTO discovery_queries (role, location, created_at) VALUES (%s, '', %s)
                         ON CONFLICT DO NOTHING""", (role, db.now()))
        db.set_setting(c, "default_queries_seeded", "1")


def run_saved():
    """Scheduler: re-run saved searches that haven't run in DISCOVERY_DAYS days."""
    if not (serpapi_enabled() or llm.enabled()):
        return
    days = float(os.getenv("DISCOVERY_DAYS", "7"))
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with db.connect() as c:
        due = db.rows(c.execute("""SELECT id, role, location FROM discovery_queries
                                   WHERE last_run IS NULL OR last_run < %s ORDER BY id""", (cutoff,)))
    for q in due:
        run(q["role"], q["location"])
        with db.connect() as c:
            c.execute("UPDATE discovery_queries SET last_run=%s WHERE id=%s", (db.now(), q["id"]))
