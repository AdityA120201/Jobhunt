"""Three ways to search jobs, following the freeCodeCamp pgvector article:

keyword   Postgres full-text search: websearch_to_tsquery + ts_rank_cd over a
          generated tsvector column (GIN index). Exact terms, fast, literal.
semantic  pgvector cosine distance between the query embedding and each job's
          embedding (HNSW index). Finds roles that mean the same thing in other
          words. Results past an absolute distance ceiling, or more than 25%
          further than the best hit, are dropped.
hybrid    Reciprocal Rank Fusion of the two lists, the article's suggested next
          step: score = 1/(60 + keyword rank) + 1/(60 + semantic rank).
"""
from datetime import datetime, timedelta, timezone

from . import db, embeddings

RRF_K = 60          # standard RRF constant; dampens the gap between rank 1 and rank 2
CANDIDATES = 50     # how many hits each method contributes to the fusion
RELATIVE = 1.25     # semantic: keep hits within 25% of the best distance


def _filters(country=None, visa_only=False, days=None, categories=None, levels=None, since=None,
             alias="") -> tuple[str, dict]:
    p = f"{alias}." if alias else ""
    sql, args = f" AND {p}active", {}
    if categories:
        sql += f" AND {p}role_category = ANY(%(categories)s)"; args["categories"] = list(categories)
    if levels:
        sql += f" AND {p}role_level = ANY(%(levels)s)"; args["levels"] = list(levels)
    if since:
        sql += f" AND {p}first_seen >= %(seen_since)s"; args["seen_since"] = since
    if country:
        sql += f" AND {p}country = %(country)s"; args["country"] = country
    if visa_only:
        sql += f" AND {p}visa = 'likely'"
    if days:
        args["since"] = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        sql += f" AND COALESCE({p}posted_at, {p}first_seen) >= %(since)s"
    return sql, args


def _vector_session(c):
    # Filtered HNSW scans can stop early and return too few rows; widen the search
    # and (pgvector 0.8+) keep scanning until enough rows pass the filters.
    c.execute("SET LOCAL hnsw.ef_search = 200")
    try:
        with c.transaction():                     # savepoint: older pgvector rejects this setting
            c.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
    except Exception:
        pass


def keyword(q: str, limit: int = 50, **f) -> list[dict]:
    fsql, args = _filters(**f)
    sql = f"""SELECT id, ts_rank_cd(search_vector, query) AS score
              FROM jobs, websearch_to_tsquery('english', %(q)s) AS query
              WHERE search_vector @@ query {fsql}
              ORDER BY score DESC, id DESC LIMIT %(limit)s"""
    with db.connect() as c:
        return db.rows(c.execute(sql, {**args, "q": q, "limit": limit}))


def semantic(q: str, limit: int = 50, max_distance: float | None = None, relative: bool = True, **f) -> list[dict]:
    maxd = embeddings.max_distance() if max_distance is None else max_distance
    vec = embeddings.to_pg(embeddings.embed_query(q))
    fsql, args = _filters(**f)
    sql = f"""SELECT id, embedding <=> %(vec)s::vector AS distance
              FROM jobs WHERE embedding IS NOT NULL {fsql}
              ORDER BY embedding <=> %(vec)s::vector LIMIT %(limit)s"""
    with db.connect() as c:
        _vector_session(c)
        rows = db.rows(c.execute(sql, {**args, "vec": vec, "limit": limit}))
    rows = [r for r in rows if r["distance"] < maxd]
    if relative and rows:
        ceiling = min(rows[0]["distance"] * RELATIVE, maxd)
        rows = [r for r in rows if r["distance"] <= ceiling]
    return rows


def hybrid(q: str, limit: int = 50, **f) -> list[dict]:
    vec = embeddings.to_pg(embeddings.embed_query(q))
    fsql, args = _filters(**f)
    sql = f"""
    WITH kw AS (
        SELECT id, row_number() OVER (ORDER BY score DESC, id DESC) AS r
        FROM (SELECT id, ts_rank_cd(search_vector, query) AS score
              FROM jobs, websearch_to_tsquery('english', %(q)s) AS query
              WHERE search_vector @@ query {fsql}
              ORDER BY score DESC, id DESC LIMIT %(n)s) k
    ),
    sem AS (
        SELECT id, distance, row_number() OVER (ORDER BY distance) AS r
        FROM (SELECT id, embedding <=> %(vec)s::vector AS distance
              FROM jobs WHERE embedding IS NOT NULL {fsql}
              ORDER BY embedding <=> %(vec)s::vector LIMIT %(n)s) s
        WHERE distance < %(maxd)s
    )
    SELECT COALESCE(kw.id, sem.id) AS id,
           COALESCE(1.0 / (%(k)s + kw.r), 0) + COALESCE(1.0 / (%(k)s + sem.r), 0) AS score,
           kw.r AS keyword_rank, sem.r AS semantic_rank, sem.distance
    FROM kw FULL OUTER JOIN sem ON kw.id = sem.id
    ORDER BY score DESC LIMIT %(limit)s"""
    with db.connect() as c:
        _vector_session(c)
        return db.rows(c.execute(sql, {**args, "q": q, "vec": vec, "n": max(CANDIDATES, limit), "k": RRF_K,
                                       "maxd": embeddings.max_distance(), "limit": limit}))


def nearest(vec: list[float], limit: int, **f) -> list[dict]:
    """Closest jobs to an arbitrary vector, no distance ceiling (used for resume matching)."""
    fsql, args = _filters(**f)
    sql = f"""SELECT id, embedding <=> %(vec)s::vector AS distance
              FROM jobs WHERE embedding IS NOT NULL {fsql}
              ORDER BY embedding <=> %(vec)s::vector LIMIT %(limit)s"""
    with db.connect() as c:
        _vector_session(c)
        return db.rows(c.execute(sql, {**args, "vec": embeddings.to_pg(vec), "limit": limit}))


def debug_distances(q: str, limit: int = 15) -> list[dict]:
    """Raw nearest distances with no ceiling, for calibrating MAX_DISTANCE (article's debug endpoint)."""
    vec = embeddings.to_pg(embeddings.embed_query(q))
    with db.connect() as c:
        _vector_session(c)
        return db.rows(c.execute(
            """SELECT title, company, round((embedding <=> %(vec)s::vector)::numeric, 3) AS distance
               FROM jobs WHERE active AND embedding IS NOT NULL
               ORDER BY embedding <=> %(vec)s::vector LIMIT %(limit)s""", {"vec": vec, "limit": limit}))


def run(mode: str, q: str, limit: int = 50, **f) -> list[dict]:
    return {"keyword": keyword, "semantic": semantic, "hybrid": hybrid}[mode](q, limit=limit, **f)
