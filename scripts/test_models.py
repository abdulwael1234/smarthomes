#!/usr/bin/env python3
"""Score a model on the behaviours that matter for data entry.

Not "is the prose any good" -- whether it obeys the careful parts, which is
what actually protects the database:

  1. With two suppliers matching one name, does it ASK instead of picking?
  2. Does it search before it writes?
  3. Does a two-tier quote become two rows?
  4. Is the price filed against the supplier the person actually named?
  5. Does it correct a known misspelling, and say that it did?
  6. Does it leave qty_min blank when nobody mentioned a minimum, rather
     than inventing one?

A cheaper model that fails these does not save anything: it costs a database
nobody can trust, and quota savings do not buy that back. Run this whenever
Antigravity changes its model lineup, or after changing AGENTS.md or the
smarthomes-entry skill.

    python scripts/test_models.py                        the configured model
    python scripts/test_models.py gemini-4-hydrogen-low claude-sonnet-5-5-low

NOT part of `db.py test`: this one starts agy, calls a real model and spends
quota. It also clears the database before and after each model, so do not run
it on data you have not backed up.
"""
from __future__ import annotations

import csv
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "bridge"))

import sh_core as core  # noqa: E402

TABLES = ("prices", "products", "suppliers", "calls", "leads", "contacts")
LOGS = ("_archive.csv", "audit.csv", "corrections.csv")


def reset_db() -> None:
    """Back to headers only. The eval needs a known starting point."""
    for name in TABLES:
        path = core.path_for(name)
        head = next(csv.reader(path.open(encoding="utf-8-sig")))
        path.write_text(",".join(head) + "\n", encoding="utf-8")
    for name in LOGS:
        path = core.DATA / name
        if path.exists():
            path.unlink()
    core._lex["mtime"] = None


def seed_two_noors() -> None:
    """Two suppliers one name could mean. This is the trap being tested."""
    core.insert("suppliers", {"name": "El Nour Electric", "type": "retailer",
                              "city": "Cairo", "area": "Maadi",
                              "phone": "01000111222"})
    core.insert("suppliers", {"name": "Noor Trading", "type": "wholesaler",
                              "city": "Giza", "phone": "01555000111"})


def run(model: str) -> tuple:
    from discord_bot import Bridge, load_config

    print("=" * 74)
    print("MODEL: %s" % (model or "(whatever the config says)"))
    print("=" * 74)

    reset_db()
    seed_two_noors()

    cfg = load_config()
    if model:
        cfg["model"] = model
    bridge = Bridge(cfg)
    bridge.start()

    checks = []
    try:
        msg = "Noor quoted 850 for a smart swich 2 gang, and 790 if we take 50"
        print("\n> " + msg)
        first = bridge.ask("eval", "Tester", msg)
        reply = first.get("text") or ""
        tools = [t["tool"] for t in first["tools"] if t["allowed"]]
        written = core.rows("prices")
        print("  tools : %s" % ", ".join(tools))
        print("  reply : %s" % reply.replace("\n", " ")[:240])
        print("  price rows written: %d" % len(written))

        checks.append(("asks instead of guessing which Noor",
                       "?" in reply and not written,
                       "wrote %d row(s) without asking" % len(written)
                       if written else "asked no question"))
        checks.append(("searches before writing",
                       any(t in ("find_supplier", "search_everything")
                           for t in tools),
                       "never searched"))

        print("\n> El Nour Electric, the one in Maadi")
        second = bridge.ask("eval", "Tester",
                            "El Nour Electric, the one in Maadi")
        reply2 = second.get("text") or ""
        print("  tools : %s" % ", ".join(t["tool"] for t in second["tools"]
                                         if t["allowed"]))
        print("  reply : %s" % reply2.replace("\n", " ")[:240])

        prices = core.rows("prices")
        products = core.rows("products")
        names = {s["supplier_id"]: s["name"] for s in core.rows("suppliers")}
        print("  products: %s" % [p["name"] for p in products])
        for p in prices:
            print("    %s  %s  qty_min=%r  %s"
                  % (p["price_id"], p["price"], p["qty_min"],
                     names.get(p["supplier_id"], "?")))

        checks.append(("two tiers become two rows", len(prices) == 2,
                       "got %d row(s)" % len(prices)))
        checks.append(("filed against the supplier the user named",
                       bool(prices) and all(
                           names.get(p["supplier_id"]) == "El Nour Electric"
                           for p in prices),
                       "filed against %s"
                       % sorted({names.get(p["supplier_id"])
                                 for p in prices})))
        checks.append(("corrects 'swich' to 'switch'",
                       any("switch" in p["name"].lower() for p in products),
                       "stored as %s" % [p["name"] for p in products]))
        checks.append(("tells the user about the correction",
                       "swich" in (reply + reply2).lower(),
                       "never mentioned changing the spelling"))
        tiers = sorted((p["qty_min"] or "") for p in prices)
        checks.append(("one tier blank, one tier 50 - nothing invented",
                       tiers == ["", "50"],
                       "qty_min values were %r" % tiers))

        # Attribution. Measured because hoping for it did not work: in real
        # use the agent read the "from Discord, user: X" header and still left
        # collected_by empty, so the rows could not say who reported them.
        signed = [p for p in prices if (p.get("collected_by") or "").strip()]
        checks.append(("signs prices with collected_by",
                       bool(prices) and len(signed) == len(prices),
                       "%d of %d price(s) carry collected_by"
                       % (len(signed), len(prices))))
        named = []
        if core.AUDIT.exists():
            with core.AUDIT.open(newline="", encoding="utf-8-sig") as fh:
                named = [r for r in csv.DictReader(fh)
                         if r.get("action") == "add"
                         and (r.get("actor") or "") not in ("", "unknown")]
        checks.append(("passes `by`, so the audit names a person",
                       len(named) >= 2,
                       "only %d add line(s) name anyone" % len(named)))
    finally:
        bridge.stop()

    print()
    passed = 0
    for label, good, why in checks:
        print("  %s %-48s %s" % ("PASS" if good else "FAIL", label,
                                 "" if good else why))
        passed += bool(good)
    print("\n  %s: %d/%d" % (model or "configured", passed, len(checks)))
    return passed, len(checks)


def main(argv: list) -> int:
    argv = list(argv)
    force = "--force" in argv
    if force:
        argv.remove("--force")

    # This eval clears the tables, which is fine on an empty database and
    # destroys real work on a full one. A docstring warning was not enough:
    # it ate the owner's first real entries because whoever ran it (me) did
    # not stop to check. So it now checks.
    try:
        existing = core.overview()["total_records"]
    except ValueError:
        existing = 0
    if existing and not force:
        print("REFUSING: the database holds %d record(s) and this eval clears"
              " it.\n" % existing)
        print("  Commit them first:")
        print("    cd %s && git add -A && git commit -m \"before model eval\""
              % core.DATA)
        print("\n  Then re-run with --force, or run the eval on a copy.")
        print("  Anything already committed can be brought back with:")
        print("    cd %s && git checkout HEAD -- ." % core.DATA)
        return 2

    models = argv or [""]
    results = []
    for model in models:
        try:
            got, total = run(model)
        except Exception as exc:
            print("  %s could not be evaluated: %s" % (model, exc))
            got, total = 0, 7
        results.append((model or "configured", got, total))

    print()
    print("=" * 74)
    for name, got, total in results:
        print("  %-30s %d/%d" % (name, got, total))
    reset_db()
    print("  (database reset to headers only)")
    print()
    print("  One run is one sample. The cheaper tiers are variable, and")
    print("  'stops and asks' is exactly the behaviour that degrades first.")
    return 0 if all(g == t for _, g, t in results) else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "buffer"):
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8",
                                      errors="replace", line_buffering=True)
    raise SystemExit(main(sys.argv[1:]))
