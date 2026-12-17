"""Jobhunt: web server, API and background schedule."""
import logging
import os
import threading
from datetime import datetime, timedelta

from dotenv import load_dotenv

load_dotenv()

import html  # noqa: E402
from urllib.parse import parse_qs, quote  # noqa: E402

import anthropic  # noqa: E402
from apscheduler.schedulers.background import BackgroundScheduler  # noqa: E402
from fastapi import FastAPI, HTTPException, Request  # noqa: E402
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from . import apollo, auth, db, discovery, embeddings, export, llm, recruiters, refresh, roles, search, visa  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("jobhunt")
STATIC = os.path.join(os.path.dirname(__file__), "static")
STATUSES = ["Saved", "Applied", "Interviewing", "Offer", "Rejected"]
REC_STATUSES = ["Not contacted", "Emailed", "Replied"]
MODES = ("hybrid", "keyword", "semantic")

app = FastAPI(title="Jobhunt")
scheduler = BackgroundScheduler()
setup_error: str | None = None


@app.on_event("startup")
def startup():
    global setup_error
    try:
        db.init()
        discovery.seed_default_queries()
        if db.ensure_embedding_column(embeddings.model_name(), embeddings.dim()):
            log.info("Embedding model is %s; jobs will be embedded on the next refresh", embeddings.model_name())
    except Exception as e:
        setup_error = str(e)
        log.error("Database setup failed: %s", e)
        return
    hours = float(os.getenv("REFRESH_HOURS", "6"))
    scheduler.add_job(refresh.run, "interval", hours=hours, id="refresh",
                      next_run_time=datetime.now())          # first check right away
    # saved company searches: checked daily, each re-run once every DISCOVERY_DAYS
    scheduler.add_job(discovery.run_saved, "interval", hours=24, id="discover",
                      next_run_time=datetime.now() + timedelta(minutes=10))
    scheduler.start()


@app.on_event("shutdown")
def shutdown():
    if scheduler.running:
        scheduler.shutdown(wait=False)
    db.close()


def require_db():
    if setup_error:
        raise HTTPException(503, f"Database not ready: {setup_error}")


# ---------- pages ----------
app.mount("/static", StaticFiles(directory=STATIC), name="static")


# ---------- sign-in ----------
PUBLIC = {"/login", "/static/styles.css"}


@app.middleware("http")
async def require_login(request: Request, call_next):
    path = request.url.path
    if path in PUBLIC or auth.user_from_cookie(request.cookies.get(auth.COOKIE)):
        response = await call_next(request)
        if path not in PUBLIC:
            response.headers.setdefault("Cache-Control", "no-store")
        return response
    if path.startswith("/api/") or path.startswith("/static/"):
        return JSONResponse({"detail": "Please sign in."}, status_code=401)
    target = path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse("/login" + ("" if target == "/" else f"?next={quote(target)}"), status_code=303)


def safe_next(target: str | None) -> str:
    """Only paths on this site, so the login can't be used to send someone elsewhere."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    return target


def login_page(message: str = "", kind: str = "error", username: str = "", next_url: str = "/",
               disabled: bool = False, status: int = 200) -> HTMLResponse:
    with open(os.path.join(STATIC, "login.html"), encoding="utf-8") as f:
        page = f.read()
    box = f'<p class="login-{kind}" role="alert">{message}</p>' if message else ""
    page = (page.replace("{{message}}", box).replace("{{next}}", html.escape(next_url))
                .replace("{{username}}", html.escape(username)).replace("{{disabled}}", "disabled" if disabled else "")
                .replace("{{autofocus_user}}", "" if username else "autofocus")
                .replace("{{autofocus_pass}}", "autofocus" if username else ""))
    return HTMLResponse(page, status_code=status, headers={"Cache-Control": "no-store"})


SETUP_MSG = ("Sign-in isn't set up yet. Add <code>APP_USERNAME</code> and <code>APP_PASSWORD</code> "
             "to your <code>.env</code> file, then restart the app.")


@app.get("/login")
def login_form(request: Request, next: str | None = None, signed_out: int = 0):
    if not auth.configured():
        return login_page(SETUP_MSG, disabled=True)
    if auth.user_from_cookie(request.cookies.get(auth.COOKIE)):
        return RedirectResponse(safe_next(next), status_code=303)
    return login_page("You're signed out." if signed_out else "", kind="info", next_url=safe_next(next))


@app.post("/login")
async def login_submit(request: Request):
    form = {k: v[0] for k, v in parse_qs((await request.body()).decode("utf-8", "replace")).items()}
    username, password = form.get("username", "").strip(), form.get("password", "")
    next_url = safe_next(form.get("next"))
    if not auth.configured():
        return login_page(SETUP_MSG, disabled=True, status=503)
    ip = request.client.host if request.client else "?"
    wait = auth.locked_for(ip)
    if wait:
        return login_page(f"Too many wrong attempts. Try again in {max(1, round(wait / 60))} minute(s).",
                          username=username, next_url=next_url, status=429)
    if not auth.check_password(username, password):
        auth.record_failure(ip)
        log.warning("Failed sign-in for %r from %s", username, ip)
        return login_page("That username and password don't match.", username=username,
                          next_url=next_url, status=401)
    auth.clear_failures(ip)
    response = RedirectResponse(next_url, status_code=303)
    response.set_cookie(auth.COOKIE, auth.make_cookie(username), max_age=auth.max_age(), httponly=True,
                        samesite="lax", secure=request.url.scheme == "https", path="/")
    return response


@app.post("/logout")
def logout():
    response = RedirectResponse("/login?signed_out=1", status_code=303)
    response.delete_cookie(auth.COOKIE, path="/")
    return response


@app.get("/api/me")
def me(request: Request):
    return {"username": auth.user_from_cookie(request.cookies.get(auth.COOKIE))}


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC, "index.html"))


# ---------- status ----------
@app.get("/api/meta")
def meta():
    features = {"embedding_model": embeddings.model_name(), "claude": llm.enabled(),
                "recruiter_provider": recruiter_provider(), "apollo": apollo.enabled(),
                "skills_model": llm.SKILLS_MODEL, "match_model": llm.MATCH_MODEL}
    if setup_error:
        return {**refresh.status, "setup_error": setup_error, "countries": [], "active_jobs": 0,
                "embedded": 0, "recruiter_search": bool(recruiter_provider()), "visa_names": visa.VISA_NAMES,
                "categories": roles.CATEGORIES, "levels": roles.LEVELS, "discovering": False, **features}
    with db.connect() as c:
        countries = [r["country"] for r in c.execute(
            "SELECT country FROM jobs WHERE active AND country IS NOT NULL GROUP BY country ORDER BY COUNT(*) DESC")]
        counts = c.execute("""SELECT COUNT(*) AS total, COUNT(embedding) AS embedded
                              FROM jobs WHERE active""").fetchone()
    nxt = scheduler.get_job("refresh") if scheduler.running else None
    return {**refresh.status, "countries": countries, "active_jobs": counts["total"], "embedded": counts["embedded"],
            "categories": roles.CATEGORIES, "levels": roles.LEVELS, "discovering": discovery.status["running"],
            "next_run": nxt.next_run_time.isoformat() if nxt and nxt.next_run_time else None,
            "recruiter_search": bool(recruiter_provider()), "visa_names": visa.VISA_NAMES, **features}


def _refresh_and_discover():
    refresh.run()
    discovery.run_saved()          # company searches that are due (weekly) also run on Refresh


@app.post("/api/refresh")
def run_refresh():
    require_db()
    started = db.now()
    if not refresh.status["running"]:
        threading.Thread(target=_refresh_and_discover, daemon=True).start()
    return {"started": True, "since": started}


# ---------- jobs ----------
JOB_COLS = """j.id, j.company, j.title, j.location, j.country, j.url, j.source, j.posted_at,
              j.first_seen, j.visa, j.visa_reason, j.skills, j.role_category, j.role_level,
              a.id AS app_id, a.status AS app_status, a.applied_on,
              (SELECT COUNT(*) FROM recruiters r WHERE r.company = j.company) AS recruiters"""


def hydrate(hits: list[dict], with_description: bool = False) -> list[dict]:
    """Full job rows for search hits, in hit order, with each hit's scores attached."""
    if not hits:
        return []
    cols = JOB_COLS + (", j.description" if with_description else "")
    with db.connect() as c:
        found = {r["id"]: r for r in c.execute(
            f"SELECT {cols} FROM jobs j LEFT JOIN applications a ON a.job_id = j.id WHERE j.id = ANY(%s)",
            ([h["id"] for h in hits],))}
    out = []
    for h in hits:
        if h["id"] in found:
            row = found[h["id"]]
            row.update({k: (float(v) if k in ("score", "distance") and v is not None else v)
                        for k, v in h.items() if k != "id"})
            out.append(row)
    return out


def _split(v: str | None, allowed) -> list[str] | None:
    items = [x for x in (v or "").split(",") if x in allowed]
    return items or None


def query_jobs(country=None, visa_only=False, q=None, days=None, mode="hybrid", limit=500, offset=0,
               categories=None, levels=None, since=None):
    f = {"country": country, "visa_only": visa_only, "days": days,
         "categories": categories, "levels": levels, "since": since}
    if q and q.strip():
        # relevance-ranked: fetch up to the end of the requested page, then slice
        hits = search.run(mode, q.strip(), limit=min(offset + limit, 300), **f)
        return hydrate(hits[offset:offset + limit])
    fsql, args = search._filters(alias="j", **f)
    sql = f"""SELECT {JOB_COLS} FROM jobs j LEFT JOIN applications a ON a.job_id = j.id
              WHERE TRUE {fsql}
              ORDER BY COALESCE(j.posted_at, j.first_seen) DESC, j.id DESC
              LIMIT %(limit)s OFFSET %(offset)s"""
    with db.connect() as c:
        return db.rows(c.execute(sql, {**args, "limit": limit, "offset": offset}))


@app.get("/api/jobs")
def jobs(country: str | None = None, visa_only: bool = False, q: str | None = None, days: int | None = None,
         mode: str = "hybrid", categories: str | None = None, levels: str | None = None,
         since: str | None = None, offset: int = 0, limit: int = 50):
    """One page of the feed. categories/levels are comma-separated (see app/roles.py);
    since is an ISO time: only roles first seen after it."""
    require_db()
    if mode not in MODES:
        raise HTTPException(400, f"mode must be one of {', '.join(MODES)}")
    return query_jobs(country, visa_only, q, days, mode, limit=max(1, min(limit, 100)), offset=max(0, offset),
                      categories=_split(categories, roles.CATEGORIES), levels=_split(levels, roles.LEVELS),
                      since=since)


@app.get("/api/benchmark")
def benchmark(q: str, limit: int = 10):
    """The article's side-by-side comparison: the same query through each search method."""
    require_db()
    out = {}
    for mode in MODES:
        out[mode] = [{"id": r["id"], "title": r["title"], "company": r["company"], "location": r["location"],
                      "score": r.get("score"), "distance": r.get("distance"),
                      "keyword_rank": r.get("keyword_rank"), "semantic_rank": r.get("semantic_rank")}
                     for r in hydrate(search.run(mode, q, limit=limit))]
    return out


@app.get("/api/debug/distances")
def debug_distances(q: str, limit: int = 15):
    """Nearest jobs and raw cosine distances, to calibrate MAX_DISTANCE."""
    require_db()
    return {"max_distance": embeddings.max_distance(), "model": embeddings.model_name(),
            "results": search.debug_distances(q, limit)}


class Match(BaseModel):
    resume: str
    country: str | None = None
    visa_only: bool = False
    days: int | None = None


@app.post("/api/match")
def match(body: Match):
    """Resume matching: embed the resume, take the 25 nearest roles, then (with a Claude
    key) have Claude score and explain each fit."""
    require_db()
    text = body.resume.strip()
    if len(text) < 200:
        raise HTTPException(400, "Paste your full resume (at least a few lines).")
    if len(text) > 30000:
        raise HTTPException(400, "That's longer than 30,000 characters. Paste just the resume text.")
    vec = embeddings.embed_passages([text])[0]
    hits = search.nearest(vec, 25, country=body.country, visa_only=body.visa_only, days=body.days)
    jobs_ = hydrate(hits, with_description=True)
    ranked_by, note = "similarity", None
    if jobs_ and llm.enabled():
        try:
            fits = llm.rank_for_resume(text, jobs_)
            for j in jobs_:
                f = fits.get(j["id"])
                j.update(fit=f.score if f else None, why=f.why if f else None, gaps=f.gaps if f else None)
            jobs_.sort(key=lambda j: -(j["fit"] if j["fit"] is not None else -1))
            ranked_by = "claude"
        except anthropic.AuthenticationError:
            note = "Claude rejected ANTHROPIC_API_KEY, so these are ranked by similarity only."
        except (anthropic.APIError, RuntimeError) as e:
            log.warning("Resume ranking failed: %s", e)
            note = "Claude couldn't rank these right now, so they're ranked by similarity only."
    elif not llm.enabled():
        note = "Add ANTHROPIC_API_KEY to .env to have Claude score and explain each match."
    for j in jobs_:
        j.pop("description", None)
    return {"ranked_by": ranked_by, "note": note, "results": jobs_[:15]}


class Track(BaseModel):
    status: str = "Applied"


@app.post("/api/jobs/{job_id}/track")
def track(job_id: int, body: Track):
    if body.status not in ("Saved", "Applied"):
        raise HTTPException(400, "status must be Saved or Applied")
    today = datetime.now().date().isoformat()
    with db.connect() as c:
        j = c.execute("SELECT * FROM jobs WHERE id=%s", (job_id,)).fetchone()
        if not j:
            raise HTTPException(404, "Job not found")
        existing = c.execute("SELECT * FROM applications WHERE job_id=%s", (job_id,)).fetchone()
        if existing:
            if body.status == "Applied" and existing["status"] == "Saved":
                c.execute("UPDATE applications SET status='Applied', applied_on=%s WHERE id=%s", (today, existing["id"]))
            return {"id": existing["id"]}
        r = c.execute(
            """INSERT INTO applications (job_id, company, title, url, country, visa, status, applied_on, created_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (job_id, j["company"], j["title"], j["url"], j["country"], j["visa"], body.status,
             today if body.status == "Applied" else None, db.now())).fetchone()
        return {"id": r["id"]}


# ---------- applications ----------
def list_apps(status=None):
    sql = """SELECT a.*, (SELECT COUNT(*) FROM recruiters r WHERE r.company = a.company) AS recruiters
             FROM applications a"""
    args = []
    if status:
        sql += " WHERE a.status = %s"; args.append(status)
    sql += " ORDER BY COALESCE(a.applied_on, a.created_at) DESC"
    with db.connect() as c:
        return db.rows(c.execute(sql, args))


@app.get("/api/applications")
def applications(status: str | None = None):
    require_db()
    return list_apps(status)


class NewApp(BaseModel):
    company: str
    title: str
    url: str | None = None
    country: str | None = None
    visa: str = "unclear"
    status: str = "Applied"
    applied_on: str | None = None
    notes: str | None = None


@app.post("/api/applications")
def add_app(body: NewApp):
    if body.status not in STATUSES or body.visa not in ("likely", "unclear", "no"):
        raise HTTPException(400, "Invalid status or visa value")
    applied = body.applied_on or (datetime.now().date().isoformat() if body.status != "Saved" else None)
    with db.connect() as c:
        r = c.execute(
            """INSERT INTO applications (company, title, url, country, visa, status, applied_on, notes, created_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (body.company, body.title, body.url, body.country, body.visa, body.status, applied, body.notes,
             db.now())).fetchone()
        return {"id": r["id"]}


class AppUpdate(BaseModel):
    status: str | None = None
    notes: str | None = None
    applied_on: str | None = None


@app.patch("/api/applications/{app_id}")
def update_app(app_id: int, body: AppUpdate):
    with db.connect() as c:
        a = c.execute("SELECT * FROM applications WHERE id=%s", (app_id,)).fetchone()
        if not a:
            raise HTTPException(404, "Application not found")
        status = body.status or a["status"]
        if status not in STATUSES:
            raise HTTPException(400, "Invalid status")
        applied = body.applied_on or a["applied_on"]
        if not applied and status != "Saved":
            applied = datetime.now().date().isoformat()
        notes = a["notes"] if body.notes is None else body.notes
        c.execute("UPDATE applications SET status=%s, applied_on=%s, notes=%s WHERE id=%s",
                  (status, applied, notes, app_id))
    return {"ok": True}


@app.delete("/api/applications/{app_id}")
def delete_app(app_id: int):
    with db.connect() as c:
        c.execute("DELETE FROM applications WHERE id=%s", (app_id,))
    return {"ok": True}


# ---------- recruiters ----------
def list_recs(company=None, status=None):
    sql, args = "SELECT * FROM recruiters WHERE TRUE", []
    if company:
        sql += " AND company=%s"; args.append(company)
    if status:
        sql += " AND status=%s"; args.append(status)
    sql += " ORDER BY company, (email IS NOT NULL) DESC, verified DESC, confidence DESC NULLS LAST, id"
    with db.connect() as c:
        return db.rows(c.execute(sql, args))


@app.get("/api/recruiters")
def get_recruiters(company: str | None = None, status: str | None = None):
    require_db()
    return list_recs(company, status)


@app.get("/api/companies")
def companies():
    return [{"name": c["name"], "domain": c.get("domain")} for c in refresh.load_companies()]


def recruiter_provider() -> str | None:
    """Apollo's people search is free (emails cost a credit each, on request); Hunter is the fallback."""
    return "apollo" if apollo.enabled() else "hunter" if recruiters.enabled() else None


class Find(BaseModel):
    company: str
    location: str | None = None      # Apollo only, e.g. "India" or "Bengaluru"


@app.post("/api/recruiters/find")
def find_recruiters(body: Find):
    require_db()
    info = refresh.company_info(body.company)
    if not info or not info.get("domain"):
        raise HTTPException(400, f"Add a domain for {body.company} in companies.yaml first.")
    provider = recruiter_provider()
    try:
        if provider == "apollo":
            added = apollo.find_recruiters(info["name"], info["domain"], (body.location or "").strip() or None)
        else:
            added = recruiters.find(info["name"], info["domain"])
    except RuntimeError as e:          # ApolloError is a RuntimeError too
        raise HTTPException(400, str(e))
    return {"added": added, "provider": provider}


@app.post("/api/recruiters/{rec_id}/reveal")
def reveal_recruiter(rec_id: int):
    """Spend one Apollo credit to get this recruiter's work email."""
    require_db()
    try:
        return apollo.reveal(rec_id)
    except apollo.ApolloError as e:
        raise HTTPException(400, str(e))


class RecUpdate(BaseModel):
    status: str


@app.patch("/api/recruiters/{rec_id}")
def update_rec(rec_id: int, body: RecUpdate):
    if body.status not in REC_STATUSES:
        raise HTTPException(400, "Invalid status")
    with db.connect() as c:
        c.execute("UPDATE recruiters SET status=%s WHERE id=%s", (body.status, rec_id))
    return {"ok": True}


# ---------- company discovery ----------
@app.get("/api/discovery")
def discovery_state():
    require_db()
    with db.connect() as c:
        companies_ = db.rows(c.execute("""SELECT * FROM companies
            ORDER BY CASE status WHEN 'watching' THEN 0 WHEN 'suggested' THEN 1 ELSE 2 END,
                     matching_jobs DESC NULLS LAST, name"""))
        queries = db.rows(c.execute("SELECT id, role, location, last_run FROM discovery_queries ORDER BY id"))
    for co in companies_:
        co["board_url"] = discovery.board_url(co["ats"], co["token"])
    return {"status": discovery.status, "companies": companies_, "queries": queries,
            "yaml_companies": [c["name"] for c in refresh.load_yaml_companies()],
            "serpapi": {"enabled": discovery.serpapi_enabled(), "used": discovery.searches_used(),
                        "limit": discovery.monthly_limit()},
            "claude": llm.enabled(), "max_watched": discovery.max_watched(),
            "watching": sum(co["status"] == "watching" for co in companies_)}


class Discover(BaseModel):
    role: str
    location: str | None = None
    save: bool = True


@app.post("/api/discovery/run")
def discovery_run(body: Discover):
    require_db()
    if not body.role.strip():
        raise HTTPException(400, "Enter a role to search for.")
    if not (discovery.serpapi_enabled() or llm.enabled()):
        raise HTTPException(400, "Add SERPAPI_API_KEY or ANTHROPIC_API_KEY to your .env file to discover companies.")
    if discovery.status["running"]:
        raise HTTPException(409, "A company search is already running.")
    if body.save:
        with db.connect() as c:
            c.execute("""INSERT INTO discovery_queries (role, location, last_run, created_at) VALUES (%s,%s,%s,%s)
                         ON CONFLICT (role, location) DO UPDATE SET last_run=excluded.last_run""",
                      (body.role.strip(), (body.location or "").strip(), db.now(), db.now()))
    threading.Thread(target=discovery.run, args=(body.role, body.location), daemon=True).start()
    return {"started": True}


class CompanyStatus(BaseModel):
    status: str


@app.patch("/api/discovery/companies/{company_id}")
def discovery_company(company_id: int, body: CompanyStatus):
    if body.status not in ("watching", "suggested", "ignored"):
        raise HTTPException(400, "status must be watching, suggested or ignored")
    with db.connect() as c:
        co = c.execute("SELECT * FROM companies WHERE id=%s", (company_id,)).fetchone()
        if not co:
            raise HTTPException(404, "Company not found")
        c.execute("UPDATE companies SET status=%s WHERE id=%s", (body.status, company_id))
    if co["status"] == "watching" and body.status != "watching":
        refresh.close_company_jobs(co["ats"], co["token"])
    elif body.status == "watching" and co["status"] != "watching" and not refresh.status["running"]:
        threading.Thread(target=refresh.run, daemon=True).start()
    return {"ok": True}


@app.delete("/api/discovery/queries/{query_id}")
def discovery_delete_query(query_id: int):
    with db.connect() as c:
        c.execute("DELETE FROM discovery_queries WHERE id=%s", (query_id,))
    return {"ok": True}


# ---------- export ----------
@app.get("/api/export/{kind}")
def do_export(kind: str, format: str = "csv", country: str | None = None, visa_only: bool = False,
              q: str | None = None, mode: str = "hybrid", days: int | None = None,
              categories: str | None = None, levels: str | None = None):
    require_db()
    if kind == "applications":
        items = list_apps()
    elif kind == "jobs":
        items = query_jobs(country, visa_only, q, days, mode if mode in MODES else "hybrid", limit=100000,
                           categories=_split(categories, roles.CATEGORIES), levels=_split(levels, roles.LEVELS))
    elif kind == "recruiters":
        items = list_recs()
    else:
        raise HTTPException(404, "Unknown export")
    stamp = datetime.now().strftime("%Y-%m-%d")
    if format == "xlsx":
        return Response(export.to_xlsx(kind, items),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="jobhunt-{kind}-{stamp}.xlsx"'})
    return Response(export.to_csv(kind, items), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="jobhunt-{kind}-{stamp}.csv"'})
