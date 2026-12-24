# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with
code in this repository.

Suppliers, products, prices, phone calls and customer enquiries for a
smart-home business in Egypt, arriving one record at a time. These are the
standing rules; the detail lives elsewhere and is not repeated here.
[HANDOFF.md](HANDOFF.md) is the current state and what is still open,
[docs/architecture.md](docs/architecture.md) every component and why it is
there, [SCHEMA.md](SCHEMA.md) the columns and the conventions,
[MCP.md](MCP.md) the 21 agent tools.

## The shape of it

```
data/*.csv          the database. Six tables plus four the tools maintain.
                    Its own private git repo, ignored by this one.
schema/*.csv        header-only templates - see schema/README.md.
scripts/sh_core.py  the engine. Its registries are the edit points.
scripts/db.py       the command line.  scripts/mcp_server.py  21 agent tools.
bridge/             Discord -> agy acp -> MCP. policy.py is the boundary.
agy/                the Antigravity CLI's workspace: AGENTS.md and its skill.
```

All three ways in go through `sh_core.py`. A rule belongs there, never in a
caller, where it would cover one path and silently lie about the other two.
For your own reading, shell out to `db.py` rather than take an MCP round trip.

## Invariants. Breaking one is worse than shipping nothing

- **Prices are append-only.** A new price is a new row with a new date, never
  an edit. `update_record` exists to fix a typo.
- **Quantity tiers are separate offers.** Keep them apart everywhere they are
  reported, and name the minimum order with every cheapest price.
- **Never lift an approximate score into the confident band.** 80+ resolves,
  60-79 returns `needs_choice` and never acts alone, under 60 is not offered.
  Confident scores are for structural matches only.
- **Never make spelling correction fuzzy.** `data/lexicon.csv` is an exact
  lookup over a curated list. A word that is itself canonical is never
  corrected, corrections are scoped per column, and it keys on `lex_key()`,
  not `normalize()`.
- **The lexicon fixes errors; `aka` records legitimately different names for
  the same thing.** Never "fix" an `aka`.
- **Every write holds the lock**, `data/.write.lock`, around the whole
  read-then-write window. Any new write path must take it.
- **Columns live in the CSV header and nowhere else.** Adding or renaming one
  means editing `schema/<table>.csv` and `data/<table>.csv` together.
- **Ask rather than guess.** `needs_choice` is the engine saying it cannot
  decide, and a caller knows less than it does, not more.

Each of these has a scar behind it, kept in
[docs/architecture.md](docs/architecture.md).

## Before saying anything works

```
python scripts/db.py test      # 6 suites, offline, no quota, ~90s
python scripts/db.py check     # the data itself: typos, bad links, dupe ids
python bridge/policy.py        # what the Discord agent may do
```

**Run `db.py test` in a copy, never on the live `data/`**: it now holds real
records, and three of the suites write to it (HANDOFF.md says how).

No test filter: each suite is a standalone script, so run one on its own
(`python scripts/test_matching.py`), and run `test_concurrency.py` several
times rather than once, because the race it catches is intermittent. Two more
cost quota and start `agy`, and `test_models.py` **clears the database**:

```
python bridge/discord_bot.py --selftest        the whole Discord chain
python scripts/test_models.py <model-id>       does a model behave well enough
```

A failing matching or lexicon test means the change is wrong until proven
otherwise. Do not adjust the test to match the code.

## The permission boundary

`bridge/policy.py` answers Antigravity's permission request for every tool
call made through Discord, and is code rather than config on purpose. Two
rules hold it safe. Judge the structured `ServerName` and `ToolName` fields,
never a substring of the payload - `D:/SmartHomes/data/suppliers.csv` contains
"smarthomes" and an early draft waved it straight through. And **do not narrow
`ALLOWED_TOOLS` as a "fix"**: full access including delete is the owner's
explicit decision, mitigated instead by archive, `restore_record`,
append-only prices and logging. [bridge/README.md](bridge/README.md) has the
rest, including what that cost in practice.

## House style

CSV because it opens in Excel, diffs as text and can be repaired by hand -
keep it that way unless the owner decides otherwise
([docs/multi-database-design.md](docs/multi-database-design.md) weighs
SQLite). Money, dates, phones and blanks follow [SCHEMA.md](SCHEMA.md); ids
come from a search, never from memory or the next number.

Standard library only outside `bridge/`, whose one dependency is `discord.py`:
the MCP server must start from any agent's config with no install step. Every
entry point rewraps stdout as UTF-8, because half the data is Arabic and a
bare `print()` dies on a cp1252 console.

Comments explain *why*, especially where something looks odd - the two vowel
skeletons, the lock, `lex_key` vs `normalize`. Those are the places a future
change goes wrong.

**Two repositories, one directory.** Tools public, records private: `data/`
has its own `.git` and its own remote, so `git add -A` at the root never
includes a data change. Commit in `data/` separately.
