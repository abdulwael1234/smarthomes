#!/usr/bin/env python3
"""Prove that simultaneous writers do not tread on each other.

The database used to be a single-user thing. Now the owner writes at the
command line, an agent writes over MCP, and friends write through Discord --
all at once, all into the same CSV files.

insert() finds the next id by scanning the file for the highest one, then
appends. Those are two steps. Without a lock around both, two writers that
arrive in the same moment are handed the same id, and one of the two rows
ends up carrying an id that belongs to the other.

This test runs real processes, not threads, because that is the actual
situation: separate Python interpreters, no shared memory to coordinate
through. Threads would also be caught, but passing with threads would prove
much less.

Run: python scripts/test_concurrency.py
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

if hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8",
                                  errors="replace", line_buffering=True)

import sh_core as c  # noqa: E402

WRITERS = 12

# Each child runs this: wait for the shared start time, then insert. The
# barrier matters -- processes that start milliseconds apart would not collide
# and the test would pass whether or not the lock works.
CHILD = """
import os, sys, time
sys.path.insert(0, %(here)r)
import sh_core as c

go = float(sys.argv[1])
tag = sys.argv[2]
while time.time() < go:
    time.sleep(0.001)
try:
    row = c.insert("products", {"name": "Concurrency probe " + tag,
                                "category": "test"})
    print(row["product_id"])
except Exception as exc:
    print("FAILED " + type(exc).__name__ + ": " + str(exc))
"""


def run_writers(count: int) -> list[str]:
    """Fire `count` processes at the same instant; collect what each wrote."""
    import time

    script = os.path.join(tempfile.mkdtemp(prefix="sh_conc_"), "writer.py")
    with open(script, "w", encoding="utf-8") as fh:
        fh.write(CHILD % {"here": HERE})

    go = time.time() + 2.0          # enough for every interpreter to boot
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    procs = [subprocess.Popen([sys.executable, script, "%.3f" % go, str(n)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, encoding="utf-8", env=env)
             for n in range(count)]

    out = []
    for p in procs:
        stdout, stderr = p.communicate(timeout=120)
        line = (stdout or "").strip().splitlines()
        if not line:
            out.append("NO OUTPUT: " + (stderr or "").strip()[-200:])
        else:
            out.append(line[-1].strip())
    return out


def main() -> int:
    before = {r["product_id"] for r in c.rows("products")}
    print("products before: %d" % len(before))
    print("launching %d writers at the same instant..." % WRITERS)

    results = run_writers(WRITERS)
    failures = [r for r in results if not r.startswith("PRD-")]
    ids = [r for r in results if r.startswith("PRD-")]

    after = c.rows("products")
    mine = [r for r in after
            if r["product_id"] not in before
            and r.get("name", "").startswith("Concurrency probe")]

    problems = []
    if failures:
        problems.append("%d writer(s) errored: %s" % (len(failures),
                                                      failures[:3]))
    if len(set(ids)) != len(ids):
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        problems.append("ids handed out twice: %s" % dupes)
    if len(mine) != WRITERS:
        problems.append("expected %d new rows, found %d"
                        % (WRITERS, len(mine)))
    row_ids = [r["product_id"] for r in mine]
    if len(set(row_ids)) != len(row_ids):
        problems.append("duplicate ids landed in products.csv: %s"
                        % sorted({i for i in row_ids if row_ids.count(i) > 1}))
    if c.header("products")[0] != "product_id":
        problems.append("header damaged: %s" % c.header("products")[:3])
    for p in c.check_all():
        problems.append("check_all: " + p)

    # Clean up whatever survived, pass or fail.
    for r in mine:
        try:
            c.archive("products", r["product_id"], "concurrency test cleanup")
        except Exception as exc:
            print("  cleanup of %s failed: %s" % (r["product_id"], exc))

    print()
    if problems:
        print("FAIL")
        for p in problems:
            print("  - " + p)
        return 1
    print("PASS - %d writers, %d distinct ids, %d rows, tables still valid"
          % (WRITERS, len(set(ids)), len(mine)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
