"""Classify a job title into a software-development role and level.

Categories: fullstack, frontend, backend, consulting, sde (general software engineer),
or other (anything else: sales, data science, design, management...).
Levels:     intern, entry (SDE 1 / new grad), mid (SDE 2), senior (senior, staff,
            principal, lead), or unspecified (no level in the title).

With ROLE_FILTER=software (the default) only the five software categories are kept
when job boards are read. ROLE_FILTER=all keeps every role.
"""
import os
import re

CATEGORIES = {"backend": "Backend", "frontend": "Frontend", "fullstack": "Full stack",
              "sde": "Software engineer", "consulting": "Consulting"}
LEVELS = {"entry": "SDE 1 / new grad", "mid": "SDE 2", "unspecified": "Level not stated",
          "senior": "Senior+", "intern": "Intern"}


def _r(p):
    return re.compile(p, re.I)


# Not individual-contributor software development, whatever else the title says
EXCLUDE = _r(r"^manager\b|\bmanager,|\b(engineering|product|program|project|account|general|delivery|senior|sr\.?)\s+manager\b|"
             r"\b(director|head of|vp\b|vice president|chief|recruit|sourcer|talent|"
             r"designer|design engineer|sales|account (executive|manager)|marketing|counsel|attorney|"
             r"analyst|scientist|researcher|data engineer|machine learning engineer|ml engineer|"
             r"site reliability|\bsre\b|devops|network engineer|hardware|mechanical|electrical|security engineer|"
             r"\bit (systems|support|engineer|operations)|systems engineer|production engineer|quality engineer|"
             r"in test\b|\bsdet\b|\bqa\b|quality assurance|test engineer|support engineer|"
             r"technical writer|people partner)")

FULLSTACK = _r(r"full[\s-]?stack")
FRONTEND = _r(r"front[\s-]?end|\bui engineer|\bweb (developer|engineer)|\b(react|angular|vue)\b")
BACKEND = _r(r"back[\s-]?end|\bserver[\s-]side|\bapi engineer|distributed systems engineer")
CONSULTING = _r(r"forward[\s-]deployed|solutions? (engineer|architect)|implementation engineer|"
                r"(technical|technology|software|solutions?|implementation|integration|cloud|it|engineering|"
                r"digital|application|platform|salesforce|sap|servicenow)\s+consultant|consultant[,\s-]+(software|engineering|technology|it\b)|"
                r"technology consulting|software consulting")
SDE = _r(r"software (dev(elopment)? )?engineer|\bsde\b|\bswe\b|software developer|\bdeveloper\b|"
         r"member of (the )?technical staff|\bmts\b|application (engineer|developer)|product engineer|"
         r"(mobile|ios|android|platform|infrastructure|founding|generalist) engineer|"
         r"^((senior|staff|principal|lead|sr\.?)\s+)*engineer\b|"
         r"engineer,? (product|platform|infrastructure|backend|frontend|core)|\bprogrammer\b")
CONSULTING_EXCLUDE = _r(r"\b(tax|benefits|hr|sales|marketing|legal|financial|insurance|beauty|wellness)\b")

INTERN = _r(r"\bintern(ship)?\b|\bco-?op\b|apprentice")
SENIOR = _r(r"\b(senior|sr\.?|(?<!technical )staff|principal|lead|distinguished|fellow)\b|\b(iii|iv|v)\b|"
            r"\b(sde|engineer|developer|swe)\s*[-]?\s*(3|4|5)\b|\bl[5-8]\b|\be[5-8]\b")
ENTRY = _r(r"new grad|graduate|entry[\s-]level|early[\s-]career|university|junior|\bjr\.?\b|"
           r"\bassociate\b|\bi\b(?![\s-]*[iv])|\b(sde|engineer|developer|swe)\s*[-]?\s*1\b|\bl3\b|\be3\b|fresher|campus")
MID = _r(r"\bii\b|\b(sde|engineer|developer|swe)\s*[-]?\s*2\b|\bmid[\s-]?(level|senior)?\b|\bl4\b|\be4\b|intermediate")


def classify(title: str) -> tuple[str, str]:
    t = re.sub(r"\s+", " ", title or "").strip()
    category = "other"
    if EXCLUDE.search(t):
        pass
    elif CONSULTING.search(t) and not CONSULTING_EXCLUDE.search(t):
        category = "consulting"
    else:
        if FULLSTACK.search(t):
            category = "fullstack"
        elif FRONTEND.search(t):
            category = "frontend"
        elif BACKEND.search(t):
            category = "backend"
        elif SDE.search(t):
            category = "sde"
    if INTERN.search(t):
        level = "intern"
    elif SENIOR.search(t):
        level = "senior"
    elif ENTRY.search(t):
        level = "entry"
    elif MID.search(t):
        level = "mid"
    else:
        level = "unspecified"
    return category, level


def keep(category: str) -> bool:
    """Whether a role is stored when job boards are read."""
    return os.getenv("ROLE_FILTER", "software").lower() == "all" or category != "other"
