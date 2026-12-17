"""Label each job: likely sponsors / unclear / no sponsorship.

Two signals, in this order:
1. What the job description says (an explicit "no" or "yes" wins).
2. Whether the employer is on an official sponsor list for that country
   (CSV files in data/sponsors/, see the README there).
"""
import csv
import glob
import os
import re

VISA_NAMES = {"USA": "H-1B", "UK": "Skilled Worker visa", "Canada": "work permit",
              "Germany": "EU Blue Card", "Ireland": "Critical Skills permit",
              "Netherlands": "highly skilled migrant visa", "India": "employment visa",
              "Singapore": "Employment Pass", "Australia": "skilled visa", "UAE": "work visa"}

NEGATIVE = [
    r"\b(will|can|do|does|are|is)\s*(n[o']?t|not)\s+(be\s+able\s+to\s+)?((offer|provide)\s+)?(visa\s+|immigration\s+|work\s+)?sponsor",
    r"\bwon['’]?t\s+(be\s+able\s+to\s+)?((offer|provide)\s+)?(visa\s+)?sponsor",
    r"\bcannot\s+(offer\s+|provide\s+)?(visa\s+|immigration\s+)?sponsor",
    r"(unable|not able)\s+to\s+(offer\s+|provide\s+)?(visa\s+)?sponsor",
    r"\bno\s+(visa\s+|work\s+)?sponsorship",
    r"sponsorship\s+(is\s+)?(not|un)\s*available",
    r"not\s+(be\s+)?eligible\s+for\s+(visa\s+|immigration\s+)?sponsorship",
    r"without\s+(the\s+need\s+for\s+)?(current\s+or\s+future\s+|any\s+)?(visa\s+|employer\s+)?sponsorship",
    r"does\s+not\s+(offer|provide)\s+(visa\s+)?sponsorship",
    r"must\s+(already\s+)?have\s+(the\s+)?(full\s+|existing\s+)?(right|permission|authori[sz]ation)\s+to\s+work",
    r"us\s+citizens?\s+only|requires?\s+(us|u\.s\.)\s+citizenship|security\s+clearance\s+required",
]
POSITIVE = [
    r"visa\s+sponsorship\s+(is\s+)?(available|offered|provided|possible)",
    r"(we|will|can|do)\s+(happily\s+)?(offer\s+|provide\s+)?(visa\s+)?sponsor(ship)?\b",
    r"sponsorship\s+(is\s+)?(available|offered|provided)",
    r"open\s+to\s+sponsor",
    r"h-?1b\s+(sponsorship|transfer)",
    r"(relocation|immigration)\s+(and|&)\s+visa\s+support|visa\s+(and\s+relocation\s+)?support",
    r"blue\s+card", r"skilled\s+worker\s+(visa\s+)?sponsorship", r"\blmia\b",
]
NEG_RE = [re.compile(p, re.I) for p in NEGATIVE]
POS_RE = [re.compile(p, re.I) for p in POSITIVE]

SUFFIXES = re.compile(r"\b(inc|llc|l\.l\.c|ltd|limited|plc|gmbh|ag|corp|corporation|co|company|"
                      r"pvt|private|llp|lp|sa|bv|holdings|group|technologies|technology)\b\.?", re.I)


def norm(name: str) -> str:
    name = SUFFIXES.sub(" ", name.lower())
    return re.sub(r"[^a-z0-9]+", " ", name).strip()


_lists: dict[str, set[str]] = {}


def load_sponsor_lists(folder: str = "data/sponsors") -> dict[str, int]:
    """Read every <Country>.csv in the folder. Returns employers loaded per country."""
    _lists.clear()
    for path in glob.glob(os.path.join(folder, "*.csv")):
        country = os.path.splitext(os.path.basename(path))[0]
        names: set[str] = set()
        with open(path, newline="", encoding="utf-8-sig", errors="ignore") as f:
            reader = csv.reader(f)
            header = next(reader, [])
            col = next((i for i, h in enumerate(header)
                        if re.search(r"employer|organi[sz]ation", h, re.I)), 0)
            for row in reader:
                if len(row) > col and row[col].strip():
                    names.add(norm(row[col]))
        _lists[country] = names
    return {k: len(v) for k, v in _lists.items()}


def on_sponsor_list(country: str | None, *names: str) -> bool:
    lst = _lists.get(country or "")
    return bool(lst) and any(n and norm(n) in lst for n in names)


def classify(description: str | None, country: str | None, company: str,
             legal_name: str | None = None) -> tuple[str, str]:
    text = re.sub(r"\s+", " ", description or "")
    for r in NEG_RE:
        m = r.search(text)
        if m:
            return "no", f'Job description says: "{m.group(0)}"'
    for r in POS_RE:
        m = r.search(text)
        if m:
            return "likely", f'Job description says: "{m.group(0)}"'
    if on_sponsor_list(country, company, legal_name or ""):
        return "likely", f"{company} is on the official {country} sponsor list"
    return "unclear", "No mention in the job description and not on a sponsor list"
