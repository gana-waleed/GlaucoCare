"""Write database/erd/ERD.md from the models, so the diagram can never drift from the code.

    python tools/make_erd.py            write the file
    python tools/make_erd.py --check    exit with an error if the file is out of date

The diagram is Mermaid text, which GitHub draws as a picture when the file is opened.
"""
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)

from app.models import Base  # noqa: E402

OUT = os.path.abspath(os.path.join(ROOT, "..", "database", "erd", "ERD.md"))

PURPOSE = {
    "organisations": "A clinic or hospital. Every clinical record belongs to exactly one.",
    "users": "An account: admin, doctor or patient. Staff belong to an organisation.",
    "refresh_tokens": "Signed-in sessions. Only a hash of the token is stored.",
    "patients": "The clinic's record of a person. `user_id` links it to that person's own account, once they redeem a link code.",
    "consents": "Each time consent was given or withdrawn. Rows are added, never changed; the newest one counts.",
    "link_codes": "One-time codes a clinic gives a patient to connect their account to their record. Only a hash is stored.",
    "scans": "An uploaded fundus photograph: where the file is, its checksum and size.",
    "analyses": "One run of the model on a scan. This table is also the work queue (`status`).",
    "reports": "One report per scan: the draft, the doctor's assessment and the sign-off.",
    "audit_logs": "Who did what to which record, and when. Rows are only ever added.",
}


def type_name(column):
    name = type(column.type).__name__.lower()
    return {"string": "string", "text": "text", "datetime": "datetime", "date": "date", "boolean": "boolean",
            "integer": "int", "float": "float", "double": "float", "json": "json"}.get(name, name)


def build() -> str:
    tables = Base.metadata.sorted_tables
    lines = ["# Database: entity-relationship diagram", "",
             "Generated from `backend/app/models/tables.py` by `backend/tools/make_erd.py`. Do not edit by hand: "
             "change the models, write a migration, and run the tool again. A test fails if this file is out of date.", "",
             f"{len(tables)} tables. The migrations that build them are in `backend/alembic/versions/`.", "",
             "```mermaid", "erDiagram"]
    for table in tables:
        for fk in sorted(table.foreign_keys, key=lambda f: f.parent.name):
            one = "||" if not fk.parent.nullable else "|o"
            many = "o|" if any(fk.parent.name in [c.name for c in u.columns] and len(u.columns) == 1
                               for u in table.constraints if type(u).__name__ == "UniqueConstraint") else "o{"
            lines.append(f"    {fk.column.table.name} {one}--{many} {table.name} : {fk.parent.name}")
    for table in tables:
        lines.append(f"    {table.name} {{")
        unique = {c.name for u in table.constraints if type(u).__name__ == "UniqueConstraint" and len(u.columns) == 1 for c in u.columns}
        unique |= {c.name for i in table.indexes if i.unique and len(i.columns) == 1 for c in i.columns}
        for column in table.columns:
            keys = [k for k, on in (("PK", column.primary_key), ("FK", bool(column.foreign_keys)), ("UK", column.name in unique)) if on]
            note = "" if column.nullable else ' "required"'
            lines.append(f"        {type_name(column)} {column.name}{' ' + ','.join(keys) if keys else ''}{note}")
        lines.append("    }")
    lines += ["```", "", "## What each table is for", "", "| Table | Purpose | Columns |", "|---|---|---|"]
    for table in sorted(tables, key=lambda t: t.name):
        lines.append(f"| `{table.name}` | {PURPOSE[table.name]} | {len(table.columns)} |")
    lines += ["", "## Notes", "",
              "- Photographs and heat maps are files in the object store, not rows. The tables hold only the file's key "
              "(`scans.storage_key`, `analyses.heatmap_key`).",
              "- Identifiers are UUIDs stored as 36-character text, so the same schema runs on SQLite (development, tests) and PostgreSQL.",
              "- Every date-time is stored in UTC.",
              "- `audit_logs` has no foreign keys on purpose: a log row must survive whatever it refers to.", ""]
    return "\n".join(lines)


if __name__ == "__main__":
    text = build()
    if "--check" in sys.argv:
        current = open(OUT, encoding="utf-8").read() if os.path.exists(OUT) else ""
        if current != text:
            sys.exit("database/erd/ERD.md is out of date: run python tools/make_erd.py")
        print("database/erd/ERD.md is up to date")
    else:
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        with open(OUT, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        print(f"wrote {OUT}: {len(Base.metadata.tables)} tables")
