"""PostgreSQL + pgvector storage: jobs (with search columns), applications and recruiters.

Works with any Postgres that has the pgvector extension. The free tiers of
Neon (neon.tech) and Supabase both do. Set DATABASE_URL in .env.
"""
import os
from contextlib import contextmanager
from datetime import datetime, timezone

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

_pool: ConnectionPool | None = None

SCHEMA = """
CREATE EXTENSION IF NOT EXISTS vector;

-- array_to_string is not IMMUTABLE, and generated columns only accept immutable functions
CREATE OR REPLACE FUNCTION immutable_array_to_string(arr text[], sep text)
RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT array_to_string(arr, sep) $$;

CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS jobs (
    id BIGSERIAL PRIMARY KEY,
    uid TEXT UNIQUE NOT NULL,          -- ats:token:external id
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT,
    country TEXT,
    url TEXT,
    description TEXT,
    source TEXT,
    posted_at TEXT,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    visa TEXT NOT NULL DEFAULT 'unclear',   -- likely | unclear | no
    visa_reason TEXT,
    skills TEXT[],                          -- NULL until extracted
    skills_source TEXT,                     -- claude | keywords
    -- keyword search: title counts most, then skills, then company/location, then description
    search_vector tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('english', coalesce(title, '')), 'A') ||
        setweight(to_tsvector('english', coalesce(immutable_array_to_string(skills, ' '), '')), 'B') ||
        setweight(to_tsvector('english', coalesce(company, '') || ' ' || coalesce(location, '')), 'C') ||
        setweight(to_tsvector('english', coalesce(description, '')), 'D')
    ) STORED
    -- the embedding column is added by ensure_embedding_column(), sized for the embedding model
);
CREATE TABLE IF NOT EXISTS applications (
    id BIGSERIAL PRIMARY KEY,
    job_id BIGINT UNIQUE REFERENCES jobs(id) ON DELETE SET NULL,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT,
    country TEXT,
    visa TEXT,
    status TEXT NOT NULL DEFAULT 'Saved',
    applied_on TEXT,
    notes TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS recruiters (
    id BIGSERIAL PRIMARY KEY,
    company TEXT NOT NULL,
    name TEXT,
    title TEXT,
    email TEXT UNIQUE,
    verified BOOLEAN NOT NULL DEFAULT FALSE,
    confidence INTEGER,
    linkedin TEXT,
    source TEXT,
    status TEXT NOT NULL DEFAULT 'Not contacted',
    found_at TEXT NOT NULL
);
-- companies found by discovery (companies.yaml stays the hand-written list)
CREATE TABLE IF NOT EXISTS companies (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    ats TEXT NOT NULL,
    token TEXT NOT NULL,
    region TEXT,
    domain TEXT,
    status TEXT NOT NULL DEFAULT 'suggested',   -- watching | suggested | ignored
    source TEXT,                                -- search | claude
    query TEXT,
    total_jobs INTEGER,
    matching_jobs INTEGER,
    found_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS companies_board_idx ON companies (ats, lower(token));
CREATE TABLE IF NOT EXISTS discovery_queries (
    id BIGSERIAL PRIMARY KEY,
    role TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    last_run TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (role, location)
);
CREATE INDEX IF NOT EXISTS jobs_search_vector_idx ON jobs USING GIN (search_vector);
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS role_category TEXT;   -- see app/roles.py
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS role_level TEXT;
CREATE INDEX IF NOT EXISTS jobs_role_idx ON jobs (role_category, role_level);
CREATE INDEX IF NOT EXISTS jobs_first_seen_idx ON jobs (first_seen);
CREATE INDEX IF NOT EXISTS jobs_country_idx ON jobs (country);
CREATE INDEX IF NOT EXISTS jobs_company_idx ON jobs (company);
-- recruiters found through Apollo start without an email (see app/apollo.py)
ALTER TABLE recruiters ADD COLUMN IF NOT EXISTS apollo_id TEXT;
ALTER TABLE recruiters ADD COLUMN IF NOT EXISTS has_email BOOLEAN;
CREATE UNIQUE INDEX IF NOT EXISTS recruiters_apollo_idx ON recruiters (apollo_id);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        url = os.getenv("DATABASE_URL")
        if not url:
            raise RuntimeError("DATABASE_URL is not set. Add your Postgres connection string to .env (see README).")
        _pool = ConnectionPool(
            url, min_size=1, max_size=int(os.getenv("DB_POOL_SIZE", "4")),
            # prepare_threshold=None: no server-side prepared statements, so transaction-mode
            # poolers (Supabase port 6543, Neon "-pooler" hosts) work
            kwargs={"row_factory": dict_row, "prepare_threshold": None},
            check=ConnectionPool.check_connection,   # free-tier servers drop idle connections
            max_idle=240, open=True,
        )
    return _pool


@contextmanager
def connect():
    """A pooled connection; commits when the block ends, rolls back on error."""
    with pool().connection() as conn:
        yield conn


def close():
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def init():
    with connect() as c:
        c.execute(SCHEMA)


def get_setting(c, key: str) -> str | None:
    r = c.execute("SELECT value FROM settings WHERE key=%s", (key,)).fetchone()
    return r["value"] if r else None


def set_setting(c, key: str, value: str):
    c.execute("INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value=excluded.value",
              (key, value))


def ensure_embedding_column(model_name: str, dim: int) -> bool:
    """Create jobs.embedding as vector(dim). If the embedding model changed, drop the old
    vectors so every job is embedded again with the new model. Returns True if reset."""
    with connect() as c:
        current = get_setting(c, "embedding_model")
        has_col = c.execute("""SELECT 1 FROM information_schema.columns
                               WHERE table_name='jobs' AND column_name='embedding'""").fetchone()
        if has_col and current == model_name:
            return False
        c.execute("DROP INDEX IF EXISTS jobs_embedding_idx")
        c.execute("ALTER TABLE jobs DROP COLUMN IF EXISTS embedding")
        c.execute(f"ALTER TABLE jobs ADD COLUMN embedding vector({int(dim)})")
        set_setting(c, "embedding_model", model_name)
        return True


def ensure_vector_index():
    """HNSW index for cosine distance. Built after the first batch of embeddings is
    stored, since an index built on an empty table gives worse recall."""
    with connect() as c:
        c.execute("CREATE INDEX IF NOT EXISTS jobs_embedding_idx ON jobs USING hnsw (embedding vector_cosine_ops)")


def rows(cur) -> list[dict]:
    return list(cur.fetchall())
