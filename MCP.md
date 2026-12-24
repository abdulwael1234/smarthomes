# The MCP server

`scripts/mcp_server.py` puts the database behind 21 typed tools, so an agent
can read and write it without ever loading the CSV files into its context.

Two reasons that matters:

- **Cost.** A tool call returns only the rows that matched. Reading the files
  means the whole database enters the conversation every time, and the bill
  grows with the data.
- **Safety.** The server validates. An agent that types `source=pigeon`, makes
  up a supplier id, or tries to delete a product that prices point at gets a
  clear error instead of a quietly broken sheet.

The server and the command line share one engine (`scripts/sh_core.py`), so the
rules cannot drift apart.

## Connecting an agent

**Claude Code** — already done. `.mcp.json` in this folder registers it for
this project; open a session here and the tools appear. To check:

```
claude mcp list
```

**Claude Desktop** — add this to `claude_desktop_config.json`
(`%APPDATA%\Claude\` on Windows), then restart the app:

```json
{
  "mcpServers": {
    "smarthomes": {
      "command": "D:\\programs\\python\\python.exe",
      "args": ["D:\\SmartHomes\\scripts\\mcp_server.py"],
      "env": { "PYTHONIOENCODING": "utf-8" }
    }
  }
}
```

**Antigravity CLI (`agy`)** — already done, at user level, so `agy` finds it
from any folder:

```
agy mcp add -e PYTHONIOENCODING=utf-8 smarthomes "D:\programs\python\python.exe" "D:\SmartHomes\scripts\mcp_server.py"
```

It runs out of `D:\SmartHomes\agy`, which holds its `AGENTS.md` instructions
and the `smarthomes-entry` skill. See [agy/README.md](agy/README.md).

**Discord, for other people** — `bridge/` runs a bot backed by one long-lived
`agy acp` session, restricted to these tools and nothing else. See
[bridge/README.md](bridge/README.md).

**Anything else** — it is a standard stdio MCP server. Run
`D:\programs\python\python.exe D:\SmartHomes\scripts\mcp_server.py` and talk
JSON-RPC to it. No network, no API key, no database engine to install.

## The tools

### Finding things — do this before adding anything

| Tool | What it does |
|---|---|
| `db_overview` | Counts, every table's columns, and the allowed values. Read it first in a new session. |
| `find_supplier` | By name, phone, city or trade. Spelling-tolerant. |
| `find_product` | By name, brand, model or description. Word order does not matter. |
| `search_everything` | All six tables at once. Use it before a call to see what is already known. |

### Adding

| Tool | What it does |
|---|---|
| `add_supplier` | A company or an online store. Refuses a near-duplicate unless `confirm_new=true`. |
| `add_product` | Describe a product once; prices then refer to it. Same duplicate guard. |
| `add_price` | One price, one supplier, one date. Give the supplier and product **by name** — they are matched for you. |
| `log_call` | A call, plus the prices quoted on it, in one step. Each price is linked back to the call. |
| `add_lead` | A customer enquiry. |
| `add_alias` | Record a confirmed spelling so it matches at full strength next time. |

Every writing tool takes `by` — the name of whoever the information came
from. It ends up in `data/audit.csv`. On a price row, `collected_by` is
derived from it rather than asked for separately: measurement showed agents
pass `by` reliably and forget `collected_by` reliably.

### Spelling

| Tool | What it does |
|---|---|
| `check_spelling` | What a word would be stored as, before storing it, plus anything it is unsure about. Pass `field`, because the answer depends on the column. |
| `add_term` | Teach a confirmed correction, so nobody is asked about it twice. |

### Reading

| Tool | What it does |
|---|---|
| `supplier_history` | One supplier's whole story: details, people, every price with the change since their last one, every call, what is outstanding. Writes a spreadsheet to `exports/`. |
| `item_history` | One product across every supplier: each one's latest and lowest, the trend, the cheapest ever. Writes a spreadsheet to `exports/`. |
| `best_price` | Who to buy from right now, cheapest first. Pass `qty` to drop tiers you cannot reach. |
| `list_followups` | Calls with an unfinished action and leads not yet won or lost. |
| `run_query` | Read-only SQL for anything the above do not answer. `SELECT` only; writes are refused. |

### Changing

| Tool | What it does |
|---|---|
| `update_record` | Set fields on any row. Not for prices — add a new price row instead. |
| `remove_record` | Archives the row to `data/_archive.csv` first, so it can be put back. Refuses if other rows point at it, unless `force=true`. |
| `restore_record` | Puts back a row `remove_record` archived. The other half of a delete. |
| `list_archived` | What has been removed and can still be restored, newest first. |

## What the answers look like

Every tool returns a `status` and a plain-English `message`:

| status | Meaning |
|---|---|
| `ok` | It worked. |
| `needs_choice` | Several records could be meant. **Do not guess** — call again with the exact id, or ask. |
| `possible_duplicate` | This looks like something already on file. Update that one, or pass `confirm_new=true`. |
| `error` | Nothing was written. The message says why. |

## How spelling correction works

Two mechanisms, doing two different jobs. Confusing them is the main way to
get this wrong.

| | What it is for | Where it lives |
|---|---|---|
| **The lexicon** | A **wrong** spelling, fixed to the one correct form. `lamb` is stored as `lamp`. | `data/lexicon.csv` |
| **The `aka` field** | A **legitimately different** name for the same thing — the Arabic spelling of a company, a shop's own listing title. Not an error, so never "fixed". | the record's `aka` column |

The lexicon is an **exact lookup**, deliberately not another fuzzy heuristic.
A correction only happens for a pair a human already wrote into the file, so
it cannot quietly widen what counts as a confident match. A word that is
merely *close* to a known term produces a question, never a change.

Two rules stop it doing damage:

- **A word that is itself a correct term is never corrected.** `Hub` stays
  `Hub` however much it resembles `Hue`; `bridge` never becomes `fridge`.
- **Corrections are scoped to the column.** `meter` is a real device in a
  product name and a misspelling of `metre` in the `unit` column. Unit terms
  only ever apply to `unit`, city terms only to `city` and `area`, and
  `notes`, `specs`, `summary`, `needs` and `model` are never touched at all —
  a mangled note is worse than a typo in one.

The seed list leans on one fact about the people typing: **Arabic has no /p/
sound**, so p and b get swapped constantly. `lamb`/`lamp`, `blug`/`plug`,
`banel`/`panel`, `strib`/`strip`, `bulp`/`bulb`, `sbeaker`/`speaker`. Arabic
entries fix the written-form slips instead — final ة written as ه, final ي as
ى.

What was actually typed is never lost: `data/corrections.csv` records every
change with who made it and when. That file is also the raw material for
growing the lexicon.

`scripts/test_lexicon.py` has the corrections it must make and, more
importantly, the words it must leave alone — including every canonical term
checked against every other.

## Several people writing at once

The database is CSV files, and `insert()` finds the next id by scanning for
the highest one and then appends. Those are two steps, so two writers
arriving together used to be handed the same id — and worse, lose rows:
twelve simultaneous writers produced seven rows before this was fixed.

Every write now takes an exclusive lock (`data/.write.lock`, created with
`O_CREAT|O_EXCL`, which is atomic on Windows) around the whole read-then-write
window. If it cannot be had within 15 seconds the tool returns a plain
"database is busy" error rather than corrupting anything, and a lock left
behind by a killed process is broken after 30 seconds.

`scripts/test_concurrency.py` fires twelve real processes at the same instant
and checks for twelve rows with twelve distinct ids. It fails against the old
code, which is the point of it.

## Who did what

`data/audit.csv` records every add, update, removal, restore and refused tool
call: timestamp, actor, source, action, table, record id, detail. It is one
file, so none of the six tables needed a new column.

The actor comes from the `by` parameter, or `SH_ACTOR` in the environment, or
`set_actor()`. The Discord bridge additionally writes its own line per
message, naming the sender and every tool that ran — that one does not depend
on the model passing anything, so it is the record to trust.

`audit`, `corrections`, `lexicon` and `archive` are all queryable through
`run_query` and `db.py query`, alongside the six tables:

```
db.py query "select ts, actor, action, \"table\", record_id from audit order by ts desc limit 20"
db.py query "select typed, stored, count(*) n from corrections group by 1,2 order by n desc"
db.py query "select \"table\", record_id, reason from archive order by removed_at desc"
```

(`table` is a SQL keyword, hence the quotes.) The second one is how you grow
the lexicon from evidence: the misspellings people actually make, ranked.

## How the name matching works

Names arrive over the phone, typed by different people, in Arabic or Latin
letters. `find_supplier("nour")` finds `El Nour Electric`, `شركة النور` and
`Noor Elecric`.

Each name is reduced to a skeleton with the spelling variation folded out:
`oo`/`ou`/`u` become one vowel, `kh`/`gh`/`sh`/`th` become one letter each,
doubled letters collapse, the definite article is removed whether it is written
`El`, `Al` or glued on as in `النور`, and words that say nothing about identity
(`Company`, `Trading`, `Electric`, `شركة`, `للتجارة`) are dropped. Arabic
script is transliterated the way Egyptians do it — ج as `g`, ق as `k`.

Scores then fall into three bands, and the band is the whole point:

| Score | Meaning | What the server does |
|---|---|---|
| 80–100 | The same thing: same name, same key words, or the same letters once spelling is folded away | Resolves it and gets on with the job |
| 60–79 | Could be the same thing | Returns `needs_choice`. **Never acts alone** |
| under 60 | Different | Not offered |

The middle band exists because some pairs genuinely cannot be separated by
looking at the letters. `Hassan` and `Hussein` share every consonant.
`Youssef` and `Yusuf` differ only in a vowel Arabic does not write. Rather
than guess, the server shows both and lets a person decide — and once decided,
`add_alias` records it so the question is never asked twice.

A phone number that matches counts as near-certain identity (99), which is the
most reliable signal there is. `+20 100 000 0000`, `01000000000` and
`٠١٠٠٠٠٠٠٠٠٠` are all recognised as one number.

**One known limit:** Arabic writes no short vowels, so `محمد` and `محمود`
reduce to the same four consonants. If both spellings exist as records, a
lookup reports them as ambiguous and you choose. The risk only exists when one
of the two is missing. `scripts/test_matching.py` prints these cases under
"KNOWN LIMITS".

## Testing

```
python scripts/db.py test
```

Runs all six suites:

- `test_matching.py` — 62 real spelling pairs, each asserted into its band.
- `test_lexicon.py` — the corrections it must make, and the words it must
  leave alone.
- `test_export.py` — only the agreed columns can leave for the website.
- `test_concurrency.py` — twelve processes writing at the same instant.
- `mcp_server.py --selftest` — calls all 21 tools against the real files,
  checks bad input is refused, then removes what it wrote.
- `test_protocol.py` — launches the server as a separate process and talks raw
  JSON-RPC to it, the way an agent does.

Two more, outside the database itself:

```
python bridge/policy.py                  what the Discord agent may do
python bridge/discord_bot.py --selftest   the whole chain, no Discord needed
```

Run these after changing anything in `scripts/`. The matching tests are there
to stop a tweak that fixes one spelling from quietly merging two different
companies; the lexicon tests are there to stop automatic correction from
turning a real word into the wrong one.

Each suite is also a standalone script, so one can be run on its own —
`python scripts/test_matching.py` — there is no filter inside them. Two things
to know before running any of it: the self-test writes through every writing
tool against the real `data/` files and archives what it wrote, so `audit.csv`
and `_archive.csv` grow on every run; and `scripts/test_models.py`, which is
deliberately not part of `db.py test`, **clears the database**. The full
account is in [docs/architecture.md](docs/architecture.md).
