# Where things stand

Written 2026-12-05. Read [CLAUDE.md](CLAUDE.md) first for the rules that must
not be broken, and [docs/architecture.md](docs/architecture.md) for a
component-by-component explanation of the whole system. This file is the
current state and what is still open.

## Built and verified

| Piece | State |
|---|---|
| The six CSV tables, schema, validation, enums | working; no records yet, ready for real data |
| Spelling-tolerant Arabic/Latin matching, three score bands | 62 asserted pairs pass |
| MCP server, 21 tools | self-test and raw JSON-RPC protocol test pass |
| Command line (`db.py`) | 11 commands |
| Antigravity CLI setup (`agy/`) | registered user-level, `AGENTS.md` + skill |
| Concurrent-write safety | 12 simultaneous processes, 12 distinct ids |
| Spelling lexicon, 166 terms | 44 corrections and 25 protected words asserted |
| Audit trail, archive and restore | round-trip verified including Arabic and `|` in notes |
| Discord bridge over ACP | whole chain verified end to end |
| Discord with a real person | done 2026-12-05: entry, questions and a delete, all through Discord |
| Version control | two repositories, both with remotes. Tools public, records private |

Everything passes as of the last run:

```
test_matching     62 pairs          test_lexicon     44 corrections, 25 protected
test_concurrency  12 writers        mcp selftest     21 tools
test_protocol     JSON-RPC          policy           16 calls judged
bridge selftest   database reachable; file reads, shell and foreign MCP refused
test_models       gemini-4-hydrogen-low scored 7/7
```

The six tables hold **no records** — headers only. The lexicon has 166 terms.

Two of the supporting files are not empty, and it is worth knowing why before
reading anything into them: `audit.csv` (532 lines) and `_archive.csv` (252
lines) are residue from self-tests and the Discord trial. Until real data
arrives, `list_archived` and the audit log mostly describe tests.

`data/`'s last commit still holds six leftover test rows, and the working tree
has them deleted without that deletion being committed — open item 3.

## Facts established by probing, not by assumption

These cost real experiments to find out and are easy to get wrong from the
documentation:

- **`agy acp` is a full ACP server.** `initialize` → `session/new`
  `{cwd, mcpServers: []}` → `session/prompt` `{sessionId, prompt: [{type, text}]}`.
  Confirmed against Antigravity ACP Server 1.5.25. The wire shapes are
  documented in `bridge/acp_client.py`'s docstring.
- **It authenticates from the existing Google login.** No API key anywhere;
  `initialize` → `session/new` → `session/prompt` all succeeded without ever
  calling `authenticate`. The only secret in the project is the Discord token.
- **Permission requests arrive as `session/request_permission`** with
  `toolCall.name == "call_mcp_tool"` and `args.{ServerName, ToolName,
  Arguments}`. Answer with `{outcome: {outcome: "selected", optionId}}`.
- **`read_file` and `run_command` also come through that channel**, which is
  what makes the policy a real boundary rather than advice.
- **Declining `fs` and `terminal` client capabilities works** — the agent then
  cannot ask the bridge to touch a file at all.
- **`--process-per-session`** gives each person an isolated worker process.
- Models on offer: `gemini-4-{neon,carbon,hydrogen}-*`,
  `claude-{opus,sonnet}-5-5-*`, orchestrator tiers. The listing carries **no**
  cost or capability data. Hydrogen is the cheapest tier (owner's knowledge,
  not derivable from the listing) and is the configured default.

## Open, waiting on the owner

Three items that stood here — an empty `channels` list, Discord never having
met a real person, and `git init` — are done. What they left behind:

**1. One channel, one person.** `config.json` now names a single channel and
sets `require_mention: true`, so the bot no longer answers every line in every
channel it can see. Untested from here: **two people entering at once** (the
session key is user + channel and `--process-per-session` isolates the
workers, so it should hold, but it has never happened), and **nobody has hit
`needs_choice` through Discord yet** — the one path where the whole design
depends on a cheap model stopping to ask rather than picking.

**2. No automatic backup.** Both repositories have remotes, so a push is an
offsite copy — but nothing pushes on a schedule and `data/` has uncommitted
changes right now. Until that is automated, the backup is exactly as good as
the last time somebody remembered. `data/` is the whole business.

**3. `data/` has uncommitted deletions.** Its HEAD holds six test rows (two
suppliers, two products, two prices of 75,000 and 3,700,000 EGP) left over
from a Discord trial; the working tree has them removed. Commit the deletion
or restore the rows, but do it deliberately, so the record repository's
history says which was meant. Nothing else is waiting on this.

**4. The multi-database redesign** is discussed and decided in principle but
not built. See [docs/multi-database-design.md](docs/multi-database-design.md).
It is blocked on one question: **does the second database look like this one**
(suppliers/products/prices in another trade) **or is it a different shape
entirely?** That determines one tool set with a `db` parameter versus separate
schemas and separate servers.

## Rough edges worth knowing about

- **Four `add_price` calls produced two rows** in the model eval, alongside an
  `update_record` I could not account for afterwards (the eval resets the
  database, so the audit log went with it). Most likely benign: with two
  "Noor" suppliers on file, `add_price(supplier="El Nour Electric")` would
  answer `needs_choice` and the model retried with the id — the system working
  as designed, at the cost of extra round trips. If `update_record` shows up
  during ordinary entry, look closer.
- **`test_models.py` is one sample per run.** The cheap tiers are variable and
  "stops and asks" is the behaviour that degrades first. It also does not yet
  test the case most likely to break a small model: **several ambiguities in
  one message**, where it must batch the questions rather than ask one and
  forget the rest.
- **`restore()` goes through `insert()`**, which re-applies defaults. Restoring
  a row whose `date` was blank would stamp it with today's date. Narrow, but
  real.
- **Attribution on supplier and product rows depends on the model** passing
  `by`. The bridge's own audit line does not, and is the record to trust.
- **`data/audit.csv` grows forever**, with no rotation. Fine for a long time.
  It is also **not a complete history**: `test_models.py` clears it along with
  the database, which is why the six rows in `data/`'s last commit have no
  matching audit lines.
- **`restore_record` brings back the *most recently archived* copy of an id.**
  With test residue in `_archive.csv`, the same id is in there many times —
  `SUP-001` repeatedly. Read `list_archived` before restoring, or you will get
  a test row back instead of the real one.
- **Full delete access is not hypothetical.** On the first real Discord
  session the user typed "clear your data base", confirmed when asked, and the
  agent removed all six records in one turn. Everything was archived and
  recoverable, which is precisely the mitigation the decision rested on — but
  `restore_record` has only ever been exercised by the test suite, never in
  anger.

## Decisions already taken, with their reasons

Do not quietly reverse these. Each was deliberate.

| Decision | Why |
|---|---|
| CSV as source of truth, SQLite built on demand | opens in Excel, diffs as text, repairable by hand, cannot corrupt |
| Three score bands, 60–79 never auto-resolves | some pairs cannot be separated by letters at all |
| Spelling correction is exact lookup, never fuzzy | a wrong correction writes silently and reports success |
| Discord gets all 21 tools, including delete | the owner's explicit call, against the recommendation; mitigated by archive + restore + audit |
| ACP rather than `agy -p` per message | puts the permission decision in our code, isolates sessions, no per-message startup |
| The policy reads structured fields, never substrings | `D:/SmartHomes/...` contains "smarthomes"; an early draft allowed a file read because of it |
| `gemini-4-hydrogen-low` for the bridge | cheapest tier, and scored 7/7 on the entry behaviours |
| No filesystem or terminal capability declared to the agent | removes the ability to ask, rather than refusing the request |

## If you are a fresh session picking this up

1. Read `CLAUDE.md`, then this file.
2. `python scripts/db.py check` and `python scripts/db.py test` to confirm
   nothing has rotted.
3. The most likely next tasks are, in order: the owner's first real batch of
   data (which will expose lexicon gaps — `select typed, stored, count(*) from
   corrections group by 1,2 order by 3 desc` turns real misspellings into
   evidence), then settling `data/`'s uncommitted deletion, then automating
   the push that makes the backup real, and then the multi-database work.
4. Do not start the multi-database build without the answer to the open
   question in its design doc.
