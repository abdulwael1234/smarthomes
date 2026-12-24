# Every component, and why it is there

A reference for picking this up cold. [CLAUDE.md](../CLAUDE.md) has the rules
that must not be broken, [HANDOFF.md](../HANDOFF.md) has the current state and
what is open. This file explains the parts.

## The shape of it

```
                  ┌──────────────────────────────────────┐
   you ──────────►│  scripts/db.py        command line   │
                  ├──────────────────────────────────────┤
   an agent ─────►│  scripts/mcp_server.py   21 tools    │
                  ├──────────────────────────────────────┤
   friends ──────►│  bridge/   Discord → agy acp → MCP   │
                  └──────────────────┬───────────────────┘
                                     │  all three go through
                                     ▼
                        ┌─────────────────────────┐
                        │  scripts/sh_core.py     │  the engine
                        │  matching, validation,  │
                        │  locking, audit, SQL    │
                        └────────────┬────────────┘
                                     ▼
                              data/*.csv
```

Three ways in, one engine, one set of files. **Nothing bypasses `sh_core`.**
That is the single most important structural fact: a rule written there
applies to the command line, to an agent and to Discord at once, and cannot
drift between them. A rule written in a caller applies to one of the three
and silently lies about the other two.

Two constraints hold across every file here, and a new one has to keep them:

- **Standard library only, outside `bridge/`.** `sh_core.py`, `db.py`,
  `mcp_server.py` and the six test suites import nothing that needs
  installing, so the MCP server starts from any agent's config on any machine
  with a bare Python. `discord.py` is the single third-party dependency and
  only the bridge may use it.
- **UTF-8 at every edge.** Every entry point rewraps `sys.stdout` as UTF-8 and
  each MCP registration sets `PYTHONIOENCODING=utf-8`. Half the data is
  Arabic, and a bare `print()` of it raises `UnicodeEncodeError` on a Windows
  cp1252 console. A new script needs the same preamble; `agy` showing `???`
  instead of Arabic means the env var is missing from its server config.

The interpreter on the owner's machine is `D:\programs\python\python.exe`
(3.13), named by absolute path in `.mcp.json` and in the `agy` registration.

---

## The data

### `data/*.csv` — the database

Six tables. CSV rather than a database engine on purpose: they open in Excel,
diff as readable text in git, can be repaired by hand with a text editor, and
cannot be corrupted into an unopenable state.

| File | One row is |
|---|---|
| `suppliers.csv` | a company to buy from. An online store is one of these with `type=online_store` |
| `contacts.csv` | a person at a supplier. Three salesmen is three rows |
| `products.csv` | a thing we buy or sell, described once |
| `prices.csv` | **one price, one supplier, one date.** The core table |
| `calls.csv` | one phone or WhatsApp conversation |
| `leads.csv` | a customer who enquired |

Plus four files the tools maintain rather than people filling in:

| File | What it is for |
|---|---|
| `lexicon.csv` | correct spellings, and the misspellings that become them |
| `corrections.csv` | what was *actually typed*, before correction. Nothing a person wrote is lost |
| `audit.csv` | every add, update, removal, restore and refused tool call |
| `_archive.csv` | removed rows, kept whole so `restore_record` can put them back |

**`prices.csv` is append-only.** A new price is a new row with a new date,
never an edit. The history is the most valuable thing here — it shows who
drifts upward and who holds their price. Quantity tiers are separate rows
with different `qty_min`, and are kept apart everywhere they are reported:
790 for fifty pieces is a different offer, not a discount on 850 for ten.

Column-by-column definitions are in [SCHEMA.md](../SCHEMA.md).

### `schema/*.csv` — the templates

Header-only copies of the six tables, plus the seed lexicon.

These exist because of a structural fact that is easy to miss: **the column
definitions live only in the CSV headers.** `sh_core.header()` reads them off
the file. So the tools repository is public and the data repository is
private, and without `schema/` a fresh clone of the tools would have no
column definitions and could not run at all.

`python scripts/db.py init` creates `data/` from these, and never overwrites
an existing file.

**So a column exists in two places and has to be changed in both.** Adding,
renaming or reordering one means editing `schema/<table>.csv` *and*
`data/<table>.csv` together. Edit only `data/` and a fresh checkout builds the
old shape; edit only `schema/` and the live database never hears about it.
`python scripts/db.py check` will not catch the mismatch, because each file is
valid against its own header. See [schema/README.md](../schema/README.md).

---

## `scripts/sh_core.py` — the engine (1667 lines)

Everything else is a thin layer over this. It is organised in sections, and
worth reading in this order:

### Table shapes

`TABLES`, `ENUMS`, `FKS`, `SEARCH_FIELDS`, `FIELD_WEIGHTS`, `DEFAULTS`. The
registry: id prefixes, which columns accept a fixed list of values, which
columns point at which table, which fields a search looks at and how heavily
each counts. Adding an allowed value to an enum is a one-line change here and
both the CLI and the MCP server pick it up.

These registries are the intended edit points for most changes, and editing
one is enough — every caller reads them:

| To change | Edit |
|---|---|
| the values a column accepts | `ENUMS` |
| what a search looks at, and how heavily each field counts | `SEARCH_FIELDS`, `FIELD_WEIGHTS` |
| which columns spelling correction may touch | `FIELD_KINDS` (below, with the lexicon) |
| what a blank field becomes on insert | `DEFAULTS` |
| which column points at which table | `FKS` — read by `validate` and `dependents` |
| a table's id prefix | `TABLES` |

A column itself is not here: columns live in the CSV headers (above).

### Normalisation

Turning a name as typed into something comparable. Arabic diacritics stripped,
letter forms folded (أإآ→ا, ة→ه, ى→ي), Arabic-Indic digits mapped,
transliteration the way Egyptians write it (ج→g, ق→k), digraphs collapsed
(`kh`/`gh`/`sh`/`th`→one letter, `oo`/`ou`→`u`), the definite article removed
whether written `El`, `Al` or glued on as in `النور`, and stop-words dropped
in both scripts (`Company`, `Trading`, `شركة`, `للتجارة`).

**Two skeletons, and the difference matters.** `skeleton()` folds vowels into
two groups — back (o, u, w) and front (a, e, i, y) — keeping vowel colour, and
is used when comparing within one script. `consonant_skeleton()` drops vowels
entirely and is only valid *across* scripts, because Arabic does not write
short vowels. Using the vowel-dropping form within one script was a real bug:
Mohamed and Mahmoud both reduce to `mhmd`, and it scored them 97.

### Scoring

`name_score(query, candidate)` returns a score and the reason for it. The
bands are the whole design:

| Score | Meaning | What happens |
|---|---|---|
| 80–100 | the same thing | resolved, work continues |
| 60–79 | could be the same thing | `needs_choice`. **Never acts alone** |
| under 60 | different | not offered |

Confident scores are reserved for **structural** matches: exact, same folded
skeleton, same set of key words. Everything merely similar is capped at 79 by
`CANDIDATE_CEILING`. The middle band exists because some pairs cannot be
separated by looking at letters: `Hassan` and `Hussein` share every consonant,
`Youssef` and `Yusuf` differ only in a vowel Arabic does not write. A matching
phone number scores 99 — the most reliable signal available.

`resolve_one()` adds a gap rule: if a rival is within 8 points, it is
ambiguous even when the top score is confident.

### The lexicon

Spelling correction, and deliberately **not** another fuzzy heuristic — an
exact lookup over a curated list, so a correction only happens for a pair a
human already wrote down.

Two rules make it safe to run unattended:

- **A word that is itself correct is never corrected.** `Hub` stays `Hub`
  however much it resembles `Hue`. This is why `lexicon.csv` contains entries
  with no variants at all: they exist purely to protect a word.
- **Corrections are scoped to the column** via `FIELD_KINDS`. `meter` is a
  real device in a product name and a misspelling of `metre` in the `unit`
  column. Free text (`notes`, `specs`, `summary`, `needs`) and `model` are
  never touched, because a mangled note is worse than a typo in one.

`lex_key()` is a lighter normalisation than `normalize()`, and has to be:
`normalize()` folds ة/ه and ى/ي together so those spellings *match*, which
means it cannot tell them apart well enough to *fix* one into the other.

`suggest_terms()` is the "did you mean?" path — close terms, offered for
asking about, never applied.

### Write serialising

`write_lock()`. A lock file created with `O_CREAT|O_EXCL`, which is atomic on
Windows and POSIX alike and needs no dependency. Held around the whole
read-then-write window in `insert`, `update`, `archive` and `restore`,
re-entrant within a thread because `update` calls `write_all`.

This is not precautionary. `insert()` finds the next id by scanning the file
and then appends — two steps. Without the lock, twelve simultaneous writers
produced **seven rows**, six sharing one id. Measured, not theorised:
`test_concurrency.py` reproduces it.

Stale locks (a killed process) are broken after 30 seconds; waiting longer
than 15 seconds raises `Busy` with a plain "try again" message rather than
corrupting anything.

Two details that look like noise and are not. **Windows raises `EACCES`, not
`EEXIST`, when the lock file is in a delete-pending state** — which is exactly
the moment another writer is releasing it. An earlier version caught only
`FileExistsError` and so crashed roughly one writer in twelve under
contention, intermittently enough to pass a single test run. And the holder
writes a **token** into the lock, releasing it only if the token still
matches: otherwise a process whose lock had been broken as stale would delete
the next owner's lock on its way out, putting two writers inside at once.

If you touch `write_lock()`, run `test_concurrency.py` several times, not
once. The bug it catches is intermittent by nature.

### Audit trail

`audit()` appends to `data/audit.csv`, and is called from inside `insert`,
`update` and `archive` rather than from each caller — so no write can slip
through unattributed however it arrived. It never raises: a failed audit must
not lose the write it was describing.

The actor comes from a `by` parameter, `set_actor()`, or `SH_ACTOR`.
`update` records the **previous** value as well as the new one, because an
edit is the one change the archive cannot recover.

### CSV layer

`rows`, `header`, `insert`, `update`, `archive`, `restore`, `next_id`,
`validate`, `bootstrap`. Reading, writing, id allocation and validation.
`write_all` writes to a temp file and renames, so an interrupted write cannot
truncate a table.

### Matching, SQLite, history

`search` and `search_all` apply scoring across tables — and correct the query
first, so searching "lamb" finds the lamp.

`connect()` builds an in-memory SQLite database from the CSVs on demand, with
an `offers` view joining prices to products and suppliers, plus the four
supporting files as tables so "who added this" is answerable in SQL.
`read_only_sql()` permits one `SELECT` or `WITH` statement and refuses
everything else.

`supplier_history()` and `item_history()` assemble the narrative reports and
write Excel-friendly sheets to `exports/`. `best_price()` is keyed by
`(supplier, min_qty)` so tiers stay distinct, and `_trend()` compares
cheapest-per-date across at least two distinct dates — an earlier version
compared across suppliers and reported "up 25%" from a single day's quotes.

### The website export

`web_products()` is the only way anything leaves for the public website. It
opens `products.csv` alone and copies the columns in `WEB_COLUMNS`, for the
ids it is given. The website chooses the ids and runs it, through
`npm run sync:products`. It is not an MCP tool, because publishing is not
something a chat message should be able to do.

It guards columns, not words: a supplier's name written inside a product's
`name` or `brand` goes out with it. Choosing what to publish is where that
gets caught.

---

## The three ways in

### `scripts/db.py` — the command line (364 lines)

A thin layer for the owner's own work. `init check stats find add best
supplier item followups query build export-web test`. Accepts `supplier=` and `product=`
by name, resolved fuzzily, so nobody has to know an id. `db.py test` runs the
six offline suites.

Preferred over a tool round-trip for Claude's own work: shelling out is
cheaper.

### `scripts/mcp_server.py` — 21 tools (949 lines)

The database behind typed tools, so an agent never loads the CSV files into
its context. Two reasons that matters: a tool call returns only matching rows,
so cost scales with results rather than database size; and the server
validates, so a small model gets a clear error instead of corrupting a sheet.

Every tool returns a `status`:

| `status` | Meaning |
|---|---|
| `ok` | it worked |
| `needs_choice` | several records could be meant. **Do not guess** |
| `possible_duplicate` | this looks like something already on file |
| `error` | nothing was written; the message says why |

`needs_choice` is the engine reporting that it cannot decide, and a caller
knows less than it does rather than more. The asymmetry is the reason: a row
that does not get added today gets added tomorrow, while a price filed against
the wrong supplier corrupts every comparison that supplier appears in, and
nobody finds out for months.

Grouped: finding (`db_overview`, `find_supplier`, `find_product`,
`search_everything`), adding (`add_supplier`, `add_product`, `add_price`,
`log_call`, `add_lead`, `add_alias`), spelling (`check_spelling`, `add_term`),
reading (`supplier_history`, `item_history`, `best_price`, `list_followups`,
`run_query`, `list_archived`), changing (`update_record`, `remove_record`,
`restore_record`).

`add_price` and `log_call` take the supplier and product **by name**, so an
entry agent never needs an id. Every writing tool takes `by`, and
`collected_by` is derived from it — measurement showed agents reliably pass
`by` and reliably forget `collected_by`.

`--selftest` exercises every tool against the real files and then removes what
it wrote.

### `bridge/` — Discord

So other people can add things without this machine. Three files do the work.

**`acp_client.py`** (362 lines) speaks Agent Client Protocol over stdio to one
long-lived `agy acp` child process. The wire shapes it depends on were
established by probing, not documentation, and are recorded in its docstring.

It declares **no filesystem and no terminal capability**, which is
load-bearing: an ACP agent can only touch files through its client, so
declining those removes the ability to ask rather than refusing the request.

**`policy.py`** (238 lines) is the security boundary, and is code rather than
configuration on purpose. Antigravity asks permission for *every* tool call
and this file answers. It allows calls into the `smarthomes` MCP server naming
a tool on its list, and refuses everything else — shell, file reads, web,
browser, other MCP servers.

It reads the structured `ServerName` and `ToolName` fields, never a substring
of the payload. An early draft searched the payload for "smarthomes" and
therefore allowed reading `D:/SmartHomes/data/suppliers.csv`, because the word
is in the path. That case is in its test table so it cannot come back.

All 21 tools are allowed, including edit and delete — the owner's explicit
decision. The mitigations chosen instead of restriction: removals archive,
`restore_record` undoes them, prices cannot be overwritten, destructive calls
are logged.

**`discord_bot.py`** (613 lines) is the Discord client. One ACP session per
**user + channel pair**, so two people's half-finished entries cannot
interleave and one channel's context cannot leak into another. Sessions expire
after 120 idle minutes, on `!reset`, or when the process restarts.

It answers only in allowed channels, only when mentioned, replied to, or in a
direct message. It rate-limits per person, chunks replies to Discord's limit,
and attaches the spreadsheet when a history tool writes one.

**Attribution does not depend on the model cooperating.** The bot watches the
tool calls in the stream and writes its own audit line naming the Discord user
and the raw message. That line is the record to trust; `by` on the rows is the
convenience.

`config.example.json` documents every setting; `config.json` is the live one
and is gitignored because it names real channels and real people.
`bridge/.env` holds the Discord token and is gitignored.

---

## `agy/` — how the entry agent is told to behave

**`AGENTS.md`** (135 lines) is the standing contract, always loaded: what the
database is, never touch the CSV files, always search before adding, how to
read each status, money as a plain number, never update a price, blank beats
invented, and — added after the owner asked whether it might answer from chat
history — never answer a question about the database from the conversation.

**`.gemini/skills/smarthomes-entry/SKILL.md`** (192 lines) is the procedure,
loaded when it is relevant. The detail AGENTS.md should not carry: how to word
a numbered question in English and Arabic, when to batch several ambiguities
into one message, how to report a corrected spelling, how to sign entries,
worked examples.

The split exists so the always-loaded file stays short while the detail is
available when needed. `agy` discovers skills from `.gemini/skills/`, and the
same directory is the workspace the Discord bridge points `agy acp` at — so
these instructions govern Discord users too.

---

## The tests, and what each is for

Six run offline, cost nothing and are fast (`python scripts/db.py test`):

| Suite | What it protects |
|---|---|
| `test_matching.py` | 62 real spelling pairs, each asserted into its band. Stops a tweak that fixes one spelling from quietly merging two companies |
| `test_lexicon.py` | what must be corrected and, more importantly, what must be left alone — including every canonical term against every other |
| `test_export.py` | the website whitelist. Plants a secret in every private column and looks for it in the output. The one suite that never touches `data/` |
| `test_concurrency.py` | twelve real processes writing at the same instant. Fails against the pre-lock code, which is the point |
| `mcp_server.py --selftest` | all 21 tools against the real files, bad input refused, then cleans up |
| `test_protocol.py` | launches the server as a separate process and talks raw JSON-RPC, the way an agent does |

Two cost quota and start `agy`, so run them deliberately:

| | |
|---|---|
| `bridge/policy.py` | the allowlist, including the substring trap. Offline and free, despite living in `bridge/` |
| `bridge/discord_bot.py --selftest` | the whole chain: a database read works, and file reads, shell commands and foreign MCP servers are refused. The gate is also probed directly, because waiting for a model to misbehave is not a test |
| `scripts/test_models.py` | whether a model obeys the careful parts: asks instead of guessing, splits tiers, corrects spelling, invents no minimum, signs its work. **Clears the database**, so it refuses when records exist unless given `--force` |

### Running them

There is no test filter. Each suite is a standalone script, so run one on its
own rather than reaching for an option that does not exist:

```
python scripts/test_matching.py
```

Three things are worth knowing before running any of them:

- **Run `test_concurrency.py` several times, not once.** The Windows
  `EACCES`-on-delete-pending race it exists to catch is intermittent, and a
  single green run proves little.
- **The suites write to the real `data/` files.** `mcp_server.py --selftest`
  adds rows through every writing tool and then archives them again, so
  `audit.csv` and `_archive.csv` grow on every run. The database holds real
  records now, so run them in a copy: [HANDOFF.md](../HANDOFF.md) says how.
  `test_export.py` is the exception, and builds its own tables.
- **`test_models.py` clears the database** before and after each model, and
  refuses to start when records exist unless given `--force`. Once there is
  real data this is not a test to run casually, and it takes the audit log
  with it.

If a matching or lexicon test fails after a change, the change is wrong until
proven otherwise. Do not adjust the test to match the code.

---

## Everything else

| Path | What it is |
|---|---|
| `.mcp.json` | registers the server for Claude Code in this folder |
| `notes/` | one markdown file per call — the long version, with `_template.md` to start from |
| `raw/` | untouched source material: screenshots, price list PDFs, store pages |
| `exports/` | generated sheets. Safe to delete, rebuilt on demand, gitignored |
| `docs/multi-database-design.md` | the agreed direction for several databases, and the question blocking it |

## Two repositories, one directory

The tools are public and the records are private, so they are separate
repositories: `data/` has its own `.git` and the outer repository ignores it.

Not a submodule, deliberately. A public repository pointing at a private
submodule fails to clone for exactly the people the public repository is for,
and would leak a timestamped record of how often data changes for no benefit.

```
cd D:\SmartHomes\data && git add -A && git commit -m "..." && git push   # records
cd D:\SmartHomes      && git add -A && git commit -m "..." && git push   # tools
```

Each has its own remote: `smarthomes` for the tools, `smarthomes-data` for the
records. The consequence to remember is that **`git add -A` at the root never
includes a data change** — the outer `.gitignore` excludes `data/` — so a
session that edits records and commits only at the root has committed nothing
of what it changed.
