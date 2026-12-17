"""CSV and Excel downloads."""
import csv
import io

from openpyxl import Workbook
from openpyxl.styles import Font

COLUMNS = {
    "applications": [("company", "Company"), ("title", "Role"), ("country", "Country"),
                     ("visa_label", "Work visa"), ("status", "Status"), ("applied_on", "Applied on"),
                     ("url", "Application link"), ("notes", "Notes")],
    "jobs": [("company", "Company"), ("title", "Role"), ("location", "Location"), ("country", "Country"),
             ("visa_label", "Visa sponsorship"), ("visa_reason", "Why"), ("skills_label", "Skills"), ("posted_at", "Posted"),
             ("first_seen", "First seen"), ("source", "Source"), ("url", "Apply link")],
    "recruiters": [("company", "Company"), ("name", "Name"), ("title", "Title"), ("email", "Email"),
                   ("verified_label", "Email verified"), ("linkedin", "LinkedIn"), ("status", "Outreach"),
                   ("source", "Source")],
}
VISA_LABEL = {"likely": "Yes", "no": "No", "unclear": "Unclear"}


def prepare(kind: str, items: list[dict]) -> list[list]:
    out = []
    for it in items:
        it = dict(it)
        it["visa_label"] = VISA_LABEL.get(it.get("visa"), "")
        it["verified_label"] = "Yes" if it.get("verified") else "No"
        it["skills_label"] = ", ".join(it.get("skills") or [])
        out.append([it.get(k) or "" for k, _ in COLUMNS[kind]])
    return out


def to_csv(kind: str, items: list[dict]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([h for _, h in COLUMNS[kind]])
    w.writerows(prepare(kind, items))
    return buf.getvalue().encode("utf-8-sig")       # BOM so Excel reads UTF-8 correctly


def to_xlsx(kind: str, items: list[dict]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = kind.capitalize()
    ws.append([h for _, h in COLUMNS[kind]])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for row in prepare(kind, items):
        ws.append(row)
    for col in ws.columns:
        width = max(len(str(c.value or "")) for c in col[:200])
        ws.column_dimensions[col[0].column_letter].width = min(max(12, width + 2), 60)
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
