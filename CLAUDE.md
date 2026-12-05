# Working on SmartHomes

A database of suppliers, products, prices, phone calls and customer enquiries
for a smart-home business in Egypt. Information arrives one record at a time,
from phone calls, WhatsApp, online stores and showroom visits.

Read [HANDOFF.md](HANDOFF.md) for where things currently stand and what is
still open, and [docs/architecture.md](docs/architecture.md) for what every
component is and why. This file is the standing rules.

## The shape of it

```
data/*.csv          the database. Six tables, plus four supporting files.
scripts/sh_core.py  the engine. Matching, validation, reading, writing.
scripts/db.py       the command line, a thin layer over sh_core.
scripts/mcp_server.py  21 tools over the same engine, for agents.
bridge/             a Discord bot, so other people can add things.
agy/                where the Antigravity CLI runs: AGENTS.md and its skill.
```

`sh_core.py` is imported by the CLI, the MCP server and the bridge, so a rule
lives in exactly one place and cannot drift between them. Put new rules there,
not in a caller.

## Invariants. Breaking one of these is worse than shipping nothing

**Prices are append-only.** A new price is a new row with a new date, never an
edit. The history is the most valuable thing in the database. `update_record`
exists to fix a typo, not to record a price change.

**Quantity tiers are separate offers.** 790 for fifty pieces is not a discount
on 850 for ten. Keep them apart everywhere they are reported, and when naming
a cheapest price, always say what minimum order it needs.

**Do not raise approximate match scores into the confident band.** Scoring is
three bands on purpose: 80+ resolves, 60–79 returns `needs_choice` and never
acts alone, under 60 is not offered. `Hassan` and `Hussein` share every
consonant; an earlier version scored them 97 and would have merged two
companies. Confident scores are for structural matches only.

**Do not make spelling correction fuzzy.** `data/lexicon.csv` is an exact
lookup over a curated list. Automatic correction is the one feature here that
can silently write a wrong word and report success. Two rules hold it safe: a
word that is itself canonical is never corrected (`Hub` never becomes `Hue`),
and corrections are scoped per column (`meter` survives in a product name,
becomes `metre` in the `unit` column). It keys on `lex_key()`, not
`normalize()` — `normalize()` folds ة/ه and ى/ي together for *matching* and so
cannot tell those spellings apart in order to fix one.

**The lexicon and `aka` are different things.** The lexicon fixes errors.
`aka` records legitimately different names for the same thing — the Arabic
spelling of a company, a shop's own listing title. Never "fix" an `aka`.

**Every write holds the lock.** `data/.write.lock`, taken around the whole
read-then-write window in `insert`, `update`, `archive` and `restore`. Without
it, twelve simultaneous writers produced seven rows and six shared one id —
measured, not theoretical. Any new write path must take it.

**Ask rather than guess.** A missing row gets added tomorrow; a price filed
against the wrong supplier corrupts every comparison that supplier appears in
and nobody finds out for months. When a tool answers `needs_choice`, that is
the engine saying it cannot decide — a caller knows less than it does, not
more.

## Before saying anything works

```
python scripts/db.py test      # 5 suites, offline, no quota, ~90s
python scripts/db.py check     # the data itself: typos, bad links, dupe ids
python bridge/policy.py        # what the Discord agent may do
```

Two that cost quota and start `agy`, so run them deliberately:

```
python bridge/discord_bot.py --selftest        the whole Discord chain
python scripts/test_models.py <model-id>       does a model behave well enough
```

The matching tests exist to stop a tweak that fixes one spelling from quietly
merging two companies. The lexicon tests exist to stop correction from turning
a real word into the wrong one. If a change makes either fail, the change is
wrong until proven otherwise — do not adjust the test to match the code.

## The permission boundary

`bridge/policy.py` is the security boundary for everyone reaching the database
through Discord, and it is deliberately code rather than config. Antigravity
asks permission for **every** tool call over ACP and that file answers.

It allows calls into the `smarthomes` MCP server naming a tool on its list,
and refuses everything else — shell, file reads, web, browser, other MCP
servers. Read the structured `ServerName` and `ToolName` fields, never search
the payload for a substring: a request to read `D:/SmartHomes/data/
suppliers.csv` contains "smarthomes" in its path, and an early draft waved it
straight through. That case is in the test.

**All 21 tools are allowed to Discord users, including edit and delete. That
is the owner's explicit decision, not an oversight** — do not narrow
`ALLOWED_TOOLS` as a "fix". The mitigations chosen instead: removals archive
rather than delete, `restore_record` undoes them, prices cannot be
overwritten, and destructive calls are logged.

## House style

Data files are CSV because they open in Excel, diff as text and can be
repaired by hand. Keep them that way unless the owner decides otherwise (see
[docs/multi-database-design.md](docs/multi-database-design.md), which weighs
moving to SQLite).

Money is a plain number; the currency is its own column. Dates are
`YYYY-MM-DD`. Empty is allowed everywhere except an id — record what is known
and leave the rest blank rather than guessing. Ids come from a search, never
from memory or from guessing the next number.

Comments explain *why*, especially where something looks odd — the two-
skeleton vowel folding, the lock, `lex_key` vs `normalize`. Those are the
places a future change goes wrong.
