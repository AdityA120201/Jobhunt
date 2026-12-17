"""Claude features, all optional (they switch on when ANTHROPIC_API_KEY is set):

1. Skill extraction at ingest: tags each job with the skills it asks for. This is the
   article's "LLM extracts title, company, location and skills" step; the job boards
   already give us title, company and location, so only skills are needed.
   Uses SKILLS_MODEL (default claude-haiku-5-5, cheap enough for thousands of jobs).
2. Resume matching: re-ranks the closest jobs to a resume and explains each fit.
   Uses MATCH_MODEL (default claude-opus-5-5).

Without a key, skills come from a keyword list and resume matches are ranked by
vector similarity alone.
"""
import logging
import os
import re

import anthropic
from pydantic import BaseModel, Field

log = logging.getLogger("jobhunt")

SKILLS_MODEL = os.getenv("SKILLS_MODEL", "claude-haiku-5-5")
MATCH_MODEL = os.getenv("MATCH_MODEL", "claude-opus-5-5")

_client: anthropic.Anthropic | None = None


def enabled() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY"))


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
    return _client


# ---------- skills ----------
class JobSkills(BaseModel):
    id: int
    skills: list[str] = Field(description="3 to 12 concrete skills, tools or qualifications the role asks for")


class SkillBatch(BaseModel):
    jobs: list[JobSkills]


SKILLS_PROMPT = """For each job posting below, list the concrete skills it asks for: programming
languages, frameworks, tools, platforms, methods, domain expertise and certifications.
Use short canonical names ("Python", "Kubernetes", "Financial modelling", "SQL").
Leave out soft skills like "communication" or "team player". Return 3 to 12 skills per job,
most important first, and return every job id you were given.

"""


def extract_skills_claude(jobs: list[dict]) -> dict[int, list[str]]:
    """jobs: dicts with id, title, description. Returns {id: skills}."""
    body = "\n\n".join(
        f"<job id=\"{j['id']}\">\n<title>{j['title']}</title>\n<description>{(j.get('description') or '')[:2500]}</description>\n</job>"
        for j in jobs)
    resp = client().messages.parse(
        model=SKILLS_MODEL,
        max_tokens=8000,
        output_config={"effort": "low"},
        messages=[{"role": "user", "content": SKILLS_PROMPT + body}],
        output_format=SkillBatch,
    )
    if resp.stop_reason == "refusal" or resp.parsed_output is None:
        return {}
    return {js.id: clean_skills(js.skills) for js in resp.parsed_output.jobs}


def clean_skills(skills: list[str]) -> list[str]:
    seen, out = set(), []
    for s in skills:
        s = s.strip()[:60]
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
    return out[:12]


# Fallback when there's no Claude key: match a fixed list of common skills.
KEYWORD_SKILLS = [
    "Python", "Java", "JavaScript", "TypeScript", "Golang", "Rust", "C++", "C#", "Ruby", "PHP", "Scala",
    "Kotlin", "Swift", "SQL", "PostgreSQL", "MySQL", "MongoDB", "Redis", "Cassandra", "DynamoDB",
    "Elasticsearch", "Kafka", "Spark", "Hadoop", "Airflow", "dbt", "Snowflake", "BigQuery", "Redshift",
    "Databricks", "Pandas", "NumPy", "PyTorch", "TensorFlow", "scikit-learn", "Machine learning",
    "Deep learning", "NLP", "Computer vision", "LLM", "Generative AI", "Statistics", "A/B testing",
    "React", "Next.js", "Vue", "Angular", "Node.js", "Django", "Flask", "FastAPI", "Spring", "Rails",
    ".NET", "GraphQL", "REST", "gRPC", "Microservices", "AWS", "GCP", "Azure", "Kubernetes", "Docker",
    "Terraform", "Ansible", "CI/CD", "Jenkins", "GitHub Actions", "Linux", "Bash", "Network engineering",
    "Security", "Cryptography", "iOS", "Android", "React Native", "Flutter", "HTML", "CSS", "Figma",
    "UX research", "Product management", "Agile", "Scrum", "Jira", "Tableau", "Power BI", "Looker",
    "Excel", "Salesforce", "SAP", "Financial modelling", "Accounting", "GAAP", "Compliance", "Risk",
    "Data engineering", "Data analysis", "Data science", "ETL", "Distributed systems", "System design",
    "Observability", "Prometheus", "Grafana", "Embedded systems", "FPGA", "Verilog", "Robotics", "SEO",
]
_KW_RE = [(s, re.compile(r"(?<![\w+#.])" + re.escape(s) + r"(?![\w+#])", re.I if len(s) > 3 else 0))
          for s in KEYWORD_SKILLS]


def extract_skills_keywords(title: str, description: str | None) -> list[str]:
    text = f"{title}\n{description or ''}"
    hits = [(m.start(), s) for s, r in _KW_RE if (m := r.search(text))]
    return [s for _, s in sorted(hits)][:12]


# ---------- resume matching ----------
class Fit(BaseModel):
    id: int
    score: int = Field(description="0-100: how well the candidate fits this role")
    why: str = Field(description="One or two sentences on the strongest reasons they fit")
    gaps: str = Field(description="The main requirement they seem to be missing, or empty if none")


class FitList(BaseModel):
    matches: list[Fit]


MATCH_PROMPT = """You are helping a job seeker decide which roles to apply for.
Here is their resume, then a set of open roles. Score how well they fit each role
from 0 to 100, judging seniority, core skills and domain. Be honest: a role that
needs skills they don't show should score low. Return every role id you were given.
Write "why" and "gaps" to the candidate, in plain English, with no more than two
sentences each.

<resume>
{resume}
</resume>

<roles>
{roles}
</roles>"""


def rank_for_resume(resume: str, jobs: list[dict]) -> dict[int, Fit]:
    roles = "\n\n".join(
        f"<role id=\"{j['id']}\">\n<title>{j['title']}</title>\n<company>{j['company']}</company>\n"
        f"<location>{j.get('location') or ''}</location>\n<skills>{', '.join(j.get('skills') or [])}</skills>\n"
        f"<description>{(j.get('description') or '')[:1500]}</description>\n</role>"
        for j in jobs)
    resp = client().beta.messages.parse(
        model=MATCH_MODEL,
        max_tokens=16000,
        output_config={"effort": "low"},
        # if a safety classifier declines, the API retries on a fallback model in the same call
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": MATCH_PROMPT.format(resume=resume, roles=roles)}],
        output_format=FitList,
    )
    if resp.stop_reason == "refusal" or resp.parsed_output is None:
        raise RuntimeError("Claude couldn't rank these roles. Showing similarity order instead.")
    return {f.id: f for f in resp.parsed_output.matches}
