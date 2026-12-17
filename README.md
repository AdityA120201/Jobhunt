# Jobhunt

A personal job-search tool that runs on your computer. It checks company job
boards on a schedule, labels each role's visa sponsorship, tracks your
applications, finds recruiters to email, and exports everything to CSV or Excel.

Search is built on PostgreSQL + pgvector, following freeCodeCamp's
[Build a Job Search Engine with PostgreSQL and pgvector](https://www.freecodecamp.org/news/build-job-search-engine-postgresql-pgvector/):
keyword search, search by meaning, and a hybrid of both. It also matches your resume against open roles.

## Set up the database (free, 3 minutes)

Jobs are stored in Postgres with the pgvector extension. Neon's free plan is enough:

1. Sign up at [neon.tech](https://neon.tech) and create a project (pick the region nearest you).
2. On the project dashboard press **Connect** and copy the connection string.
3. Copy `.env.example` to `.env` and paste it as `DATABASE_URL=...`

Supabase's free plan works too (Project Settings > Database > connection string).
Any Postgres with pgvector works. The app creates its tables and enables the extension itself.

## Start it

You need Python 3.10 or newer.

First choose a login: in `.env`, set `APP_USERNAME` and `APP_PASSWORD`. Every page and
API call needs it; until both are set, the sign-in page tells you to add them.

**Windows:** double-click `run.bat`
**Mac / Linux:** run `./run.sh` in a terminal

The first run installs what it needs, then opens at http://localhost:8010.
It checks every job board right away and again every 6 hours while it's running.
The first check also downloads a small embedding model (about 130 MB) and embeds
every job, which takes a few minutes. After that only new jobs are processed.

## Software roles only

The app focuses on software development. As each job board is read, the job title is
sorted into **Backend**, **Frontend**, **Full stack**, **Software engineer** (general
SDE) or **Consulting** (technical consultant, forward deployed engineer, solutions
engineer/architect), and given a level: **SDE 1 / new grad**, **SDE 2**, **Senior+**,
**Intern** or not stated. Other roles (sales, data science, design, management...)
aren't stored. Set `ROLE_FILTER=all` in `.env` to keep everything.

In the feed, the role chips and the Level menu narrow the list. They're remembered
between visits, and the default is SDE 1–2 plus roles with no level in the title,
which is most of them. The rules live in `app/roles.py`.

## Getting new jobs

Press **Refresh now** at any time; it also runs by itself every 6 hours. It reads
every watched company's board, adds new roles, closes roles that were taken down,
and runs any weekly company searches that are due. While it runs, a banner counts
the new roles found. When it's done, **Show new roles** filters the feed to just those.
The feed loads more roles as you scroll.

## Choose your companies

`companies.yaml` starts with about 50 tech companies whose boards had open software
roles in December 2026 (Stripe, Databricks, OpenAI, Anthropic, Okta, MongoDB, Zscaler,
Palantir, Razorpay, Paytm, Meesho, Sarvam AI and more).

Edit `companies.yaml`. Each company needs its job board system (`ats`) and board
name (`token`), which you can read off its careers page link:

| Careers page link                        | ats             | token     |
|------------------------------------------|-----------------|-----------|
| boards.greenhouse.io/**stripe**          | greenhouse      | stripe    |
| jobs.lever.co/**palantir**               | lever           | palantir  |
| jobs.ashbyhq.com/**notion**              | ashby           | notion    |
| jobs.smartrecruiters.com/**Visa**        | smartrecruiters | Visa      |

Tip: on a company's careers page, click any job and look at the address bar.
If you land on one of the domains above, that's the board.

### Large employers: Amazon and Workday companies

Big employers list thousands of roles, so the app **searches** their sites with role
keywords rather than reading everything:

- **Amazon** (`ats: amazon`) reads amazon.jobs, Amazon's own careers site. `countries:`
  takes ISO-3 codes (the starting list uses `[IND, USA]`), and `search:` lists the keywords.
- **Workday** (`ats: workday`) works for any company whose job links look like
  `https://accenture.wd103.myworkdayjobs.com/AccentureCareers/job/...`. From that link:
  `token: accenture`, `host: accenture.wd103.myworkdayjobs.com`, `site: AccentureCareers`.
  Workday's search lists titles only, so the app opens each new role's page once for
  its description and location. That's at most 150 per refresh; the rest come in on
  later refreshes.

Each search reads up to 300 results (Amazon) or 200 (Workday). Since these sites are
only searched, a role is closed after it hasn't appeared for 3 days, not the moment
it drops out of the results.

- **Apollo** (`ats: apollo`) takes the job postings Apollo.io has collected for a
  company, by its `domain:`. That's how **Microsoft** is covered: its own careers site
  refuses automated requests. Needs `APOLLO_API_KEY` (see **Recruiters** below); without
  one these companies are skipped. Apollo's postings have a title, location, date and a
  link (usually LinkedIn) but no description, so skills and meaning search work from the
  title only and the visa label stays "Unclear". Each page of results costs an Apollo
  credit, so the list is re-read once every `APOLLO_JOBS_HOURS` (24), not every refresh.

iCIMS and custom careers sites aren't supported.

Or let the app find companies for you: see **Find companies automatically** below.

Add `domain:` (for example `stripe.com`) to look up recruiters there, and
`legal_name:` if the company files visas under a different name.
Press **Refresh now** in the app after saving the file.

## How the visa label works

1. The job description is checked first. Phrases like "unable to sponsor" or
   "must have the right to work" mark it **No sponsorship**. Phrases like
   "visa sponsorship available" or "relocation and visa support" mark it
   **Likely sponsors**.
2. If the description says nothing, the employer is checked against the
   official sponsor list for that country, if you've downloaded it into
   `data/sponsors/` (see the README there: US H-1B employers, UK licensed
   sponsors, Canada LMIA employers).
3. Otherwise the role is **Sponsorship unclear**.

Hover over a label in the feed to see which phrase or list decided it. The
label is a strong hint, not a guarantee, so confirm with the recruiter.

## Find companies automatically

On the **Companies** screen, enter a role (and optionally a location) and press
**Find companies**. Candidates come from up to two places:

- **Google search** (needs a free [SerpApi](https://serpapi.com) key as `SERPAPI_API_KEY`).
  This is the article's approach: searches like `site:jobs.lever.co "data engineer" "Bengaluru"`,
  one for each of Greenhouse, Lever, Ashby and SmartRecruiters. Each link in the results
  names a company's job board. One run uses 4 of the 250 free monthly searches; the
  app stops at `SERPAPI_MONTHLY_LIMIT` (200).
- **Claude suggestions** (needs `ANTHROPIC_API_KEY`). Claude names up to 25 companies
  likely to be hiring for the role and guesses their board name. A few cents a run.

Every candidate is checked against its board's public API. It must exist, list open
roles, and (for Claude's guesses) belong to the company Claude named. Companies with
roles matching your search join the watch list automatically, up to
`DISCOVERY_MAX_WATCHED` (25). The rest appear as **Suggested**, and you can switch any
company between Watching, Suggested and Ignored. From then on their roles arrive with
every refresh, for free.

Five weekly searches are set up on first start: software engineer, backend engineer,
frontend engineer, full stack developer and technical consultant. They begin running
once a SerpApi or Claude key is added. Remove any of them on the Companies screen.

Leave **Repeat weekly** ticked and the search re-runs every 7 days (`DISCOVERY_DAYS`)
to pick up new companies. Roles closed for over 30 days are deleted automatically,
except ones you saved or applied to, so the free database doesn't fill up.

Big companies list hundreds of roles each. With 25 companies, expect roughly
5,000 to 15,000 jobs. That fits comfortably in Neon's free 0.5 GB, but the first refresh
after adding several companies takes a while to embed them.

## Search

The search box has three modes:

| Mode | How it works | Good for |
|------|--------------|----------|
| **Smart** (default) | Runs both searches below and merges them with Reciprocal Rank Fusion: each job scores `1/(60 + keyword rank) + 1/(60 + meaning rank)` | Most searches |
| **Keyword** | Postgres full-text search (`websearch_to_tsquery`, `ts_rank_cd`) over a generated `tsvector` of title, skills, company, location and description, with a GIN index | Exact terms: "Kubernetes", "SOC 2" |
| **Meaning** | Each job and your query are turned into vectors (embeddings). pgvector finds the nearest by cosine distance with an HNSW index | Describing a role in your own words: "someone who builds dashboards for finance" |

Meaning search drops results that aren't close enough: anything past a fixed
distance, or more than 25% further than the best hit. That way a query with no
real matches returns nothing, not random roles. Press **Compare search methods**
under the results to see one query through all three side by side.

**Embeddings** run on your computer by default (BAAI/bge-small-en-v1.5), free, with no
account. To use the article's model instead, add a free `JINA_API_KEY` from
[jina.ai](https://jina.ai). The next refresh re-embeds every job.

If you switch models, re-check the distance cutoff: open
`http://localhost:8010/api/debug/distances?q=your+query` for a few queries that should
and shouldn't match, and set `MAX_DISTANCE` between the two groups.

## Claude (optional)

Add `ANTHROPIC_API_KEY` to `.env` and two things switch on:

- **Skill tags.** Claude Haiku 5.5 reads each new job and tags the skills it asks
  for, which feed both keyword and meaning search. A full first refresh of about
  1,500 jobs costs roughly $0.10. Without a key, skills come from a fixed keyword list.
- **Resume match.** On the Resume match screen, paste your resume. The 25 closest
  roles are found by meaning, then Claude Opus 5.5 scores each 0 to 100 and explains
  the fit and the main gap. Each match costs a few cents. Without a key, roles are
  ranked by similarity alone. If Claude's safety checks decline a request, it is
  retried on a fallback model automatically.

## Recruiters

Recruiter lookup uses [Apollo.io](https://www.apollo.io) or [Hunter.io](https://hunter.io).
Set `APOLLO_API_KEY` or `HUNTER_API_KEY` in `.env` and restart. If both are set, Apollo is used.

**Apollo.** Create a key under Settings → Integrations → API. If you make a scoped key,
allow `mixed_people/api_search`, `people/match`, `organizations/enrich` and
`organizations/job_postings`. On the Recruiters screen, pick a company (and optionally
where the recruiters are based, such as `India`) and press **Find recruiters**. That
search is free, but Apollo hides the email and part of the surname. Press **Reveal email
(1 credit)** on the people you actually want to contact; Apollo charges only when it has
an email. Apollo's free plan has few credits, and its API may need a paid plan or an
account made with a work email. If so, the app shows Apollo's message.

**Hunter.** Each search uses one Hunter credit and returns emails right away.

**Draft email** opens your email app with a
short note you can personalise. Keep cold emails one-to-one and easy to
decline; that's polite everywhere and expected under UK and EU privacy law.

## Sign-in

One username and password, from `.env`. After you sign in, a cookie keeps you signed in
for `SESSION_DAYS` (7). It's signed (HMAC-SHA256) so it can't be forged, and scripts on
the page can't read it. **Sign out** is at the top right. After 5 wrong passwords from
one address, sign-in from it pauses for 5 minutes. Changing the password signs out every
browser (unless you set `SESSION_SECRET`).

If you put the app on the internet, serve it over HTTPS (any free host does this) so
the password isn't sent in the clear. The cookie is then marked secure automatically.

## Your data

Everything is stored in your Postgres database. Neon and Supabase keep backups on
their side. Every screen has CSV and Excel export buttons.

## Settings (`.env`)

| Setting             | Default            | What it does                                     |
|---------------------|--------------------|--------------------------------------------------|
| `DATABASE_URL`      | (required)         | Postgres connection string                       |
| `APP_USERNAME`      | (required)         | Sign-in username                                 |
| `APP_PASSWORD`      | (required)         | Sign-in password                                 |
| `SESSION_SECRET`    | (derived from login) | Signs the sign-in cookie                       |
| `SESSION_DAYS`      | 7                  | How long a sign-in lasts                         |
| `ANTHROPIC_API_KEY` | (empty)            | Turns on Claude skill tags and resume match      |
| `SKILLS_MODEL`      | claude-haiku-5-5   | Model for skill tags                             |
| `MATCH_MODEL`       | claude-opus-5-5    | Model for resume match                           |
| `LLM_SKILLS_MAX`    | 2000               | Most jobs sent to Claude for skills per refresh  |
| `JINA_API_KEY`      | (empty)            | Use Jina embeddings instead of the local model   |
| `MAX_DISTANCE`      | 0.35 local, 0.42 Jina | Cutoff for meaning search                     |
| `SERPAPI_API_KEY`   | (empty)            | Google search for company discovery              |
| `SERPAPI_MONTHLY_LIMIT` | 200            | Most SerpApi searches per month                  |
| `DISCOVERY_MAX_WATCHED` | 25             | Most discovered companies watched at once        |
| `DISCOVERY_DAYS`    | 7                  | How often saved company searches re-run          |
| `DISCOVERY_MODEL`   | claude-opus-5-5    | Model for company suggestions                    |
| `ROLE_FILTER`       | software           | `software` keeps only software roles; `all` keeps every role |
| `REFRESH_HOURS`     | 6                  | How often job boards are checked                 |
| `APOLLO_API_KEY`    | (empty)            | Recruiter lookup and jobs for `ats: apollo` companies |
| `APOLLO_JOBS_HOURS` | 24                 | How often Apollo job lists are re-read           |
| `HUNTER_API_KEY`    | (empty)            | Recruiter lookup (used when Apollo isn't set)    |

## Project layout

```
app/main.py         web server, API, sign-in and schedule
app/auth.py         sign-in cookie and password check
app/db.py           Postgres schema (tsvector, pgvector) and connections
app/roles.py        sorts job titles into role and level
app/search.py       keyword, meaning and hybrid (RRF) search
app/discovery.py    finds new companies via Google (SerpApi) and Claude
app/embeddings.py   local or Jina embeddings
app/llm.py          Claude skill tags and resume match
app/fetchers.py     Greenhouse, Lever, Ashby, SmartRecruiters, Workday, amazon.jobs and Apollo readers
app/refresh.py      checks every board, updates the database, tags and embeds new jobs
app/location.py     works out the country from a job's location
app/visa.py         visa sponsorship labelling
app/recruiters.py   Hunter.io recruiter lookup
app/apollo.py       Apollo.io recruiters and job postings
app/export.py       CSV and Excel downloads
app/static/         the five screens
companies.yaml      the companies you watch
data/sponsors/      official sponsor lists (optional)
```

To add another job board system, write a function in `app/fetchers.py` that
returns the same fields as the others and add it to `FETCHERS`.

## How this differs from the article

The article finds job pages with SerpApi Google searches, scrapes them with
Firecrawl, and has an LLM pull out the fields. This app uses the same SerpApi searches
to find companies, not single job pages, then reads each company's public job-board
API. That returns every role as clean data, for free, so Firecrawl isn't needed and
each search keeps paying off on every refresh. Claude still tags the skills. The article runs
keyword and vector search separately; this app also merges them with Reciprocal
Rank Fusion (the article's suggested next step) and adds resume matching.
API endpoints that mirror the article: `GET /api/jobs?q=...&mode=keyword|semantic|hybrid`,
`GET /api/benchmark?q=...`, `GET /api/debug/distances?q=...`, plus `POST /api/match`.
