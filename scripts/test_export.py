#!/usr/bin/env python3
"""Prove that only public product facts can leave for the website.

The website is public and its history cannot be taken back, so one leaked
column is leaked for good. This plants a secret in every private column and
then looks for it in the output, rather than trusting the code that is meant
to leave it out.

WEB_COLUMNS is written out again below on purpose. Widening the whitelist in
sh_core.py has to fail here first, so it is always a decision and never a
side effect.

Unlike the other suites this one never touches data/. It builds its own
tables in a temporary folder from schema/.

Run: python scripts/test_export.py
"""
from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# db rewraps stdout as UTF-8 when it is imported. Wrapping it here as well
# would close the stream: the first wrapper is dropped, and takes it along.
import db  # noqa: E402
import sh_core as c  # noqa: E402

ALLOWED = ["product_id", "name", "category", "subcategory", "brand", "model",
           "protocol", "power", "specs", "unit"]
SECRET = "DO-NOT-PUBLISH"

failures: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print("  %-4s %s" % ("ok" if ok else "FAIL", label))
    if not ok:
        failures.append(label + (": " + detail if detail else ""))


def export(ids: str, out: Path) -> str:
    """Run the real command. Returns the error, or "" when it worked."""
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            db.cmd_export_web(["--ids", ids, "--out", str(out)])
        except ValueError as exc:
            return str(exc)
    return ""


def fill_tables() -> None:
    """Products with a secret in every private column, and one archived."""
    c.bootstrap()
    private = [col for col in c.header("products") if col not in ALLOWED]
    names = {"PRD-002": "Smart switch 2 gang", "PRD-010": "مفتاح ذكي",
             "PRD-999": "Motion sensor", "PRD-1000": "Curtain motor"}
    # Out of order, so that sorted output is the export's own doing.
    c.write_all("products", [
        dict({"product_id": i, "name": names[i], "protocol": "zigbee"},
             **{col: "%s %s" % (SECRET, col) for col in private})
        for i in ("PRD-1000", "PRD-010", "PRD-999", "PRD-002")])
    c.archive("products", "PRD-999", "test")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="sh_export_") as tmp:
        c.DATA = Path(tmp) / "data"
        c.ARCHIVE = c.DATA / "_archive.csv"
        c.AUDIT = c.DATA / "audit.csv"
        c.LOCK = c.DATA / ".write.lock"
        fill_tables()
        out = Path(tmp) / "products.json"

        opened: list[str] = []
        real_path_for = c.path_for
        c.path_for = lambda table: opened.append(table) or real_path_for(table)
        error = export("prd-1000, PRD-010,PRD-002,PRD-010", out)
        c.path_for = real_path_for

        raw = out.read_bytes() if out.exists() else b""
        text = raw.decode("utf-8")
        records = json.loads(text or "[]")

        print("What may leave:")
        check("the export runs", error == "", error)
        check("the whitelist is the agreed one", list(c.WEB_COLUMNS) == ALLOWED,
              ", ".join(c.WEB_COLUMNS))
        check("a private column exists to leak",
              set(c.header("products")) - set(ALLOWED) >= {"aka", "notes"})
        check("every record has the agreed columns, in order",
              bool(records) and all(list(r) == ALLOWED for r in records))
        check("no secret is in the file", SECRET not in text)
        check("only products.csv is opened", set(opened) == {"products"},
              ", ".join(sorted(set(opened))))

        print("What the file looks like:")
        check("asked-for products only, once each, in number order",
              [r["product_id"] for r in records]
              == ["PRD-002", "PRD-010", "PRD-1000"])
        check("Arabic stays readable", "مفتاح ذكي" in text)
        check("LF line endings, on Windows too",
              b"\r" not in raw and raw.endswith(b"]\n"))
        export("PRD-010,PRD-1000,PRD-002", out)
        check("the same products always give the same bytes",
              out.read_bytes() == raw)

        print("What is refused:")
        for label, ids in (("an unknown id", "PRD-002,PRD-777"),
                           ("an archived id", "PRD-002,PRD-999"),
                           ("an id from another table", "SUP-001")):
            error = export(ids, out)
            check(label + " is named in the error", ids[-7:] in error, error)
        check("a refused export leaves the old file alone",
              out.read_bytes() == raw)

        check("no ids gives an empty list", export("", out) == ""
              and out.read_bytes() == b"[]\n")

        with c.path_for("products").open(encoding="utf-8") as fh:
            table = list(csv.reader(fh))
        table[0][table[0].index("unit")] = "units"
        with c.path_for("products").open("w", encoding="utf-8",
                                         newline="") as fh:
            csv.writer(fh).writerows(table)
        check("a renamed column is an error, not a blank",
              "unit" in export("PRD-002", out))

    print()
    if failures:
        print("FAIL")
        for f in failures:
            print("  - " + f)
        return 1
    print("PASS - %d columns may leave, and nothing else does" % len(ALLOWED))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
