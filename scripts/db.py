#!/usr/bin/env python3
"""SmartHomes database - command line.

A thin shell over sh_core.py, which is the same engine the MCP server uses, so
the two can never disagree about what is valid.

  python scripts/db.py init                       create the tables (fresh checkout)
  python scripts/db.py check                      validate every file
  python scripts/db.py stats                      counts and latest prices
  python scripts/db.py find "nour"                fuzzy search everything
  python scripts/db.py find supplier "nour"       fuzzy search one table
  python scripts/db.py add supplier name="Noor Electric" type=wholesaler
  python scripts/db.py add price supplier=SUP-001 product=PRD-001 price=850
  python scripts/db.py best                       cheapest price per product
  python scripts/db.py best "2 gang switch"       every live offer for one item
  python scripts/db.py supplier "noor"            full supplier history + sheet
  python scripts/db.py item "2 gang switch"       full item history + sheet
  python scripts/db.py followups                  what is waiting on us
  python scripts/db.py query "select * from offers order by price"
  python scripts/db.py build                      write exports/smarthomes.db
  python scripts/db.py export-web --ids PRD-001,PRD-002 --out products.json
                                                  public facts for the website
"""
from __future__ import annotations

import argparse
import io
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import sh_core as core  # noqa: E402

if hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8",
                                  errors="replace", line_buffering=True)


# ------------------------------------------------------------------ printing
def table(columns: list[str], records: list[dict], width: int = 38) -> None:
    if not records:
        print("(none)")
        return
    data = [[str(r.get(c, "") or "") for c in columns] for r in records]
    widths = [min(max([len(c)] + [len(row[i]) for row in data]), width)
              for i, c in enumerate(columns)]
    print("  ".join(c[:widths[i]].ljust(widths[i])
                    for i, c in enumerate(columns)))
    print("  ".join("-" * w for w in widths))
    for row in data:
        print("  ".join(row[i][:widths[i]].ljust(widths[i])
                        for i in range(len(columns))))
    print("(%d row%s)" % (len(data), "" if len(data) == 1 else "s"))


def parse_fields(args: list[str]) -> dict:
    out = {}
    for pair in args:
        if "=" not in pair:
            raise SystemExit("'%s' should look like field=value" % pair)
        k, v = pair.split("=", 1)
        out[k.strip()] = v.strip()
    return out


# ------------------------------------------------------------------ commands
def cmd_init(args):
    """Create the tables from schema/ - for a fresh checkout of the tools."""
    made = core.bootstrap()
    if not made:
        print("Nothing to do: every table already exists in %s." % core.DATA)
    else:
        for name in made:
            print("created data/%s" % name)
        print()
        print("%d file(s) created from schema/. The database is empty and "
              "ready." % len(made))
    problems = core.check_all()
    if problems:
        print()
        print("But check_all is unhappy:")
        for p in problems[:10]:
            print("  -", p)
        return 1
    return 0


def cmd_check(args):
    problems = core.check_all()
    if problems:
        print("%d problem(s):" % len(problems))
        for p in problems:
            print("  -", p)
        return 1
    data = core.overview()
    print("OK - %d tables valid, %d record(s)."
          % (len(data["counts"]), data["total_records"]))
    return 0


def cmd_stats(args):
    data = core.overview()
    for name, count in data["counts"].items():
        print("%-12s %5d" % (name, count))
    print()
    print("Latest prices collected:")
    table(["date", "product", "supplier", "price", "currency", "source"],
          core.sql("SELECT * FROM offers ORDER BY date DESC, price_id DESC "
                   "LIMIT 10"))
    return 0


def cmd_find(args):
    if not args:
        raise SystemExit('Usage: db.py find [table] "text"')
    if len(args) >= 2:
        name = core.resolve_table(args[0])
        hits = core.search(name, " ".join(args[1:]), limit=10)
        if not hits:
            print("No match in %s." % name)
            return 0
        idcol = core.id_column(name)
        rows = [dict(h["record"], score=h["score"], why=h["matched_on"])
                for h in hits]
        cols = [idcol, "name", "score", "why"]
        cols = [c for c in cols if c in rows[0] or c in ("score", "why")]
        extra = [c for c in ("type", "city", "phone", "brand", "model",
                             "stage") if c in rows[0]]
        table(cols + extra, rows)
        return 0

    query = args[0]
    found = core.search_all(query)
    if not found:
        print("Nothing matches '%s'." % query)
        return 0
    for name, hits in found.items():
        print("== %s ==" % name)
        idcol = core.id_column(name)
        rows = [dict(h["record"], score=h["score"], why=h["matched_on"])
                for h in hits]
        label = "name" if "name" in rows[0] else (
            "contact_name" if "contact_name" in rows[0] else idcol)
        table([idcol, label, "score", "why"], rows)
        print()
    return 0


def cmd_add(args):
    if not args:
        raise SystemExit("Usage: db.py add <table> field=value ...")
    name = core.resolve_table(args[0])
    fields = parse_fields(args[1:])

    # let the CLI accept supplier=/product= by name, like the MCP tools do
    for key, target in (("supplier", "suppliers"), ("product", "products")):
        if key in fields and key not in core.header(name):
            res = core.resolve_one(target, fields.pop(key))
            if res["status"] != "ok":
                print("Could not pin down the %s. Candidates:" % key)
                table([core.id_column(target), "name", "score"],
                      [dict(c["record"], score=c["score"])
                       for c in res.get("candidates", [])])
                return 1
            fields[core.id_column(target)] = res["record"][
                core.id_column(target)]
    try:
        row = core.insert(name, fields)
    except ValueError as e:
        print("Not added:", e)
        return 1
    idcol = core.id_column(name)
    print("Added %s to %s.csv" % (row[idcol], name))
    for col, val in row.items():
        if val:
            print("  %-18s %s" % (col + ":", val))
    return 0


def cmd_best(args):
    if not args:
        table(["product_id", "product", "cheapest", "currency", "quotes"],
              core.sql("SELECT product_id, product, min(price) AS cheapest, "
                       "currency, count(*) AS quotes FROM offers "
                       "WHERE price IS NOT NULL GROUP BY product_id "
                       "ORDER BY product"))
        return 0
    res = core.resolve_one("products", " ".join(args))
    if res["status"] != "ok":
        print("Which product? Candidates:")
        table(["product_id", "name", "score"],
              [dict(c["record"], score=c["score"])
               for c in res.get("candidates", [])])
        return 1
    prod = res["record"]
    print("%s (%s)" % (prod["name"], prod["product_id"]))
    table(["supplier", "price", "currency", "min_qty", "in_stock",
           "lead_time_days", "date", "phone", "confidence", "notes"],
          core.best_price(prod["product_id"]))
    return 0


def cmd_supplier(args):
    if not args:
        raise SystemExit('Usage: db.py supplier "name or id"')
    res = core.resolve_one("suppliers", " ".join(args))
    if res["status"] != "ok":
        print("Which supplier? Candidates:")
        table(["supplier_id", "name", "score", "city"],
              [dict(c["record"], score=c["score"])
               for c in res.get("candidates", [])])
        return 1
    data = core.supplier_history(res["record"]["supplier_id"])
    sup = data["supplier"]
    print("%s  (%s)" % (sup["name"], sup["supplier_id"]))
    for col in ("aka", "type", "city", "area", "phone", "whatsapp", "website",
                "payment_terms", "status", "rating", "notes"):
        if sup.get(col):
            print("  %-15s %s" % (col + ":", sup[col]))
    print()
    if data["contacts"]:
        print("People:")
        table(["contact_id", "name", "role", "phone", "best_time"],
              data["contacts"])
        print()
    print("Products quoted:")
    table(["product", "quotes", "first_seen", "last_seen", "latest_price",
           "lowest_price", "trend"], data["products_quoted"])
    print()
    print("Price history:")
    table(["date", "product", "price", "change_vs_previous", "qty_min",
           "in_stock", "source", "confidence", "notes"],
          data["price_timeline"])
    print()
    print("Calls:")
    table(["datetime", "call_id", "contact_name", "outcome", "next_action",
           "next_action_date", "summary"], data["calls"])
    print()
    for action in data["summary"]["open_actions"]:
        print("  OPEN: %s (due %s, %s)"
              % (action["next_action"], action["due"] or "no date",
                 action["call_id"]))
    print()
    print("Sheet written to %s" % data["sheet"])
    return 0


def cmd_item(args):
    if not args:
        raise SystemExit('Usage: db.py item "name or id"')
    res = core.resolve_one("products", " ".join(args))
    if res["status"] != "ok":
        print("Which product? Candidates:")
        table(["product_id", "name", "score", "brand"],
              [dict(c["record"], score=c["score"])
               for c in res.get("candidates", [])])
        return 1
    data = core.item_history(res["record"]["product_id"])
    prod = data["product"]
    print("%s  (%s)" % (prod["name"], prod["product_id"]))
    for col in ("aka", "brand", "model", "category", "protocol", "specs",
                "unit", "notes"):
        if prod.get(col):
            print("  %-15s %s" % (col + ":", prod[col]))
    print()
    print("By supplier:")
    table(["supplier", "latest_price", "latest_min_qty", "latest_date",
           "lowest_price", "quotes", "in_stock", "trend"],
          data["by_supplier"])
    print()
    print("Full price history:")
    table(["date", "supplier", "price", "currency", "qty_min", "in_stock",
           "source", "confidence", "notes"], data["price_timeline"])
    print()
    s = data["summary"]
    if s["cheapest_ever"]:
        print("  cheapest ever: %s on %s from %s"
              % (s["cheapest_ever"]["price"], s["cheapest_ever"]["date"],
                 s["cheapest_ever"]["supplier"]))
    print("  market trend:  %s" % s["market_trend"])
    print()
    print("Sheet written to %s" % data["sheet"])
    return 0


def cmd_followups(args):
    today = core.today()
    print("Calls needing follow-up:")
    table(["next_action_date", "call_id", "contact_name", "phone",
           "next_action"],
          sorted((c for c in core.rows("calls")
                  if c.get("next_action", "").strip()),
                 key=lambda c: c.get("next_action_date", "9999")))
    print()
    print("Open leads:")
    table(["next_action_date", "lead_id", "name", "phone", "stage",
           "next_action"],
          sorted((l for l in core.rows("leads")
                  if l.get("stage") not in ("won", "lost")),
                 key=lambda l: l.get("next_action_date", "9999")))
    print()
    print("(today is %s)" % today)
    return 0


def cmd_query(args):
    if not args:
        raise SystemExit('Usage: db.py query "select ... from offers"')
    try:
        rows = core.read_only_sql(" ".join(args))
    except ValueError as e:
        print("Error:", e)
        return 1
    except Exception as e:
        print("SQL error:", e)
        return 1
    table(list(rows[0].keys()) if rows else [], rows)
    return 0


def cmd_build(args):
    import sqlite3
    core.EXPORTS.mkdir(exist_ok=True)
    out = core.EXPORTS / "smarthomes.db"
    if out.exists():
        out.unlink()
    disk = sqlite3.connect(out)
    core.connect().backup(disk)
    disk.close()
    print("Wrote %s" % out)
    return 0


def cmd_export_web(args):
    """Normally run by the website's `npm run sync:products`, not by hand."""
    parser = argparse.ArgumentParser(prog="db.py export-web")
    parser.add_argument("--ids", required=True,
                        help="product ids with commas between; '' for none")
    parser.add_argument("--out", required=True, type=Path)
    opts = parser.parse_args(args)
    count = core.write_web_products(opts.ids.split(","), opts.out)
    print("Wrote %d product(s) to %s" % (count, opts.out))
    return 0


def cmd_test(args):
    import subprocess
    here = os.path.dirname(os.path.abspath(__file__))
    rc = 0
    for script in ("test_matching.py", "test_lexicon.py", "test_export.py",
                   "test_concurrency.py", "mcp_server.py", "test_protocol.py"):
        extra = ["--selftest"] if script == "mcp_server.py" else []
        print("=== %s %s ===" % (script, " ".join(extra)))
        rc |= subprocess.call([sys.executable, os.path.join(here, script)]
                              + extra)
        print()
    return rc


COMMANDS = {
    "check": cmd_check, "stats": cmd_stats, "find": cmd_find, "add": cmd_add,
    "best": cmd_best, "supplier": cmd_supplier, "item": cmd_item,
    "followups": cmd_followups, "query": cmd_query, "q": cmd_query,
    "build": cmd_build, "test": cmd_test, "init": cmd_init,
    "export-web": cmd_export_web,
}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help", "help"):
        print(__doc__)
        raise SystemExit(0)
    command = sys.argv[1].lower()
    if command not in COMMANDS:
        raise SystemExit("Unknown command '%s'. Try: %s"
                         % (command, ", ".join(sorted(COMMANDS))))
    try:
        raise SystemExit(COMMANDS[command](sys.argv[2:]))
    except ValueError as exc:
        raise SystemExit("Error: %s" % exc)
