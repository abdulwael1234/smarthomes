# Where things stand

Written 2026-12-05. Read [CLAUDE.md](CLAUDE.md) first for the rules that must
not be broken, and [docs/architecture.md](docs/architecture.md) for a
component-by-component explanation of the whole system. This file is the
current state and what is still open.

## Built and verified

| Piece | State |
|---|---|
| The six CSV tables, schema, validation, enums | working, empty, ready for real data |
| Spelling-tolerant Arabic/Latin matching, three score bands | 62 asserted pairs pass |
| MCP server, 21 tools | self-test and raw JSON-RPC protocol test pass |
| Command line (`db.py`) | 11 commands |
| Antigravity CLI setup (`agy/`) | registered user-level, `AGENTS.md` + skill |
| Concurrent-write safety | 12 simultaneous processes, 12 distinct ids |
| Spelling lexicon, 166 terms | 44 corrections and 25 protected words asserted |
| Audit trail, archive and restore | round-trip verified including Arabic and `|` in notes |
| Discord bridge over ACP | whole chain verified end to end |

Everything passes as of the last run:

```
test_matching     62 pairs          test_lexicon     44 corrections, 25 protected
test_concurrency  12 writers        mcp selftest     21 tools
test_protocol     JSON-RPC          policy           16 calls judged
bridge selftest   database reachable; file reads, shell and foreign MCP refused
test_models       gemini-4-hydrogen-low scored 7/7
```

The database is **empty** — headers only. The lexicon has 166 terms.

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

**1. `channels` in `bridge/config.json` is still `[]`.** The bot therefore
answers *every* message in *every* channel it can see, and each one costs a
full agent turn. Deliberate, for solo testing. Before anyone else joins:
either set the channel ids, or set `"require_mention": true` (which keeps all
channels but answers only when `@`-mentioned — direct messages always work,
and DMs are probably the nicest way for friends to do entry).

**2. Discord has never been tested with a real person.** The token and intents
are verified — the bot logs in and reports its own name — but no
message has gone through Discord itself. The test script is at the end of
`bridge/README.md`; the sequence worth running is in the conversation: a real
entry with a typo, then a deliberately ambiguous supplier name, then a
question, then `!whoami`, then an attempt to make it read a file.

**3. `git init` has been offered three times and never answered.** Nothing
currently protects against a bad Excel save or a messy bulk edit. Single
deletes are archived and restorable; edits now record their old value in the
audit log but are not automatically reversible. This is the last real gap in
the safety story and takes a minute.

**4. No offsite backup.** `data/` is the whole business.

**5. The multi-database redesign** is discussed and decided in principle but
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
- **`data/audit.csv` grows forever.** Fine for a long time; no rotation.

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
   evidence), `git init`, and then the multi-database work.
4. Do not start the multi-database build without the answer to the open
   question in its design doc.
