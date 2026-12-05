# Several databases, one orchestrator

Discussed 2026-12-05. **Decided in principle, not built.** Blocked on one
question, at the end.

The owner's proposal was four ideas at once. Two are right, one is right with
a change, and one should not be done. They are separable, and two of them
directly conflict.

---

## 1. Move the database to Google Drive — no

The efficiency cost the owner anticipated is not the problem. **Correctness
is.**

Concurrent writing is currently safe because of a lock file created with
`O_CREAT|O_EXCL`, which is atomic on a real filesystem. A synced folder gives
no such guarantee across machines: the lock file itself syncs *eventually*, so
two machines can both believe they hold it. That returns the database to the
measured failure — twelve writers, seven rows — except silently and
intermittently rather than reproducibly.

And it buys nothing. **The bot is the only writer.** Friends never touch the
files; they talk to Discord. Putting the files on Drive gives nobody access
they do not already have, and adds a sync race to every write.

What the idea is really reaching for is *not losing the data*. Better answers:

- **A private Git repo** — offsite copy *and* "what did this look like on
  Tuesday", which a sync service cannot give you for text. **Done since this
  was written:** the records are their own private repository and the tools a
  separate public one. Nothing pushes on a schedule yet, so the offsite part
  is only as current as the last push.
- **Or** keep the live database local and copy it to Drive on a schedule. A
  backup destination, not a working directory.

## 2. A channel per database — yes, and the channel is the boundary

The strongest part of the proposal, and the instinct behind "I still don't
want one agent to have tools to add, read and modify all" is exactly right.

Half of the mechanism already exists: `bridge/policy.py` decides every tool
call by reading `ServerName` and `ToolName`. It needs one more input — which
channel the message came from.

```
#smarthomes     smarthomes tools      read + write
#cars           cars tools            read + write
#orchestrator   every database        READ ONLY
```

The policy becomes a channel → scope map, so an agent answering in `#cars`
**cannot** call a smarthomes tool: it is refused down the same path that
already refuses `run_command`. Not instructions asking it not to — a refusal
it cannot route around.

**Consequence to plan for:** ACP sessions are currently per *person*. They
must become per person **per channel**, or a `#cars` conversation carries
context into `#smarthomes`. The session boundary has to match the
authorisation boundary.

## 3. An orchestrator channel — yes, read-everything and write-nothing

A natural scope, and the one place a stronger model earns its cost: that is
where comparison and analysis happen, and the only channel where a mistake
cannot corrupt anything, because it holds no write tools at all.

## 4. All databases in one SQLite file — right direction, wrong number of files

**SQLite as the source of truth is genuinely better** than CSV for what is
coming. Real transactions and WAL mode give proper reader/writer concurrency —
a correct version of what the lock file currently imitates crudely.

Two costs to accept going in:

- **Excel stops being a way in.** It is one of four documented entry paths
  today. It becomes CSV export instead of editing in place.
- **Git diffs stop being readable.** A binary file in version control tells
  you *that* it changed, not *which price* changed.

But **one file per database, `ATTACH`-ed together for the orchestrator's
read-only queries** — not one file for all of them. That gives isolation by
default: a bug in a `db` parameter cannot cross a boundary enforced by which
file is open. Cross-database joins are still available where they are actually
wanted. A single shared file means the separation exists only in code, which
is precisely what the owner said they did not want.

## The conflict

**SQLite on a synced folder is the one combination to avoid outright.** WAL
files, hot journals and partial syncs are how SQLite databases get corrupted,
and SQLite's own documentation warns against network and synced filesystems.

So ideas 1 and 4 cannot both happen. Given the choice: **SQLite locally, every
time, over CSV on Drive.**

---

## Sketch of the work

Roughly in dependency order. Not a plan yet — see the blocking question.

1. **Scope the policy by channel.** `policy.decide(tool_call, scope)`, with
   scope resolved from the Discord channel id. Extend `bridge/policy.py`'s
   test table with cross-channel attempts: a `#cars` message reaching for a
   smarthomes tool must be refused.
2. **Session per person per channel** in `bridge/discord_bot.py` — the key is
   already a string, so this is mostly a key change plus eviction.
3. **Generalise the engine.** `sh_core.py` currently hardcodes one `DATA`
   directory and one table registry. It needs a database identity: either a
   `db` parameter throughout or one engine instance per database.
4. **One MCP server per database**, so `ServerName` stays the outer boundary
   and the policy keeps working unchanged in shape.
5. **The orchestrator scope** — read tools across all servers, no write tools,
   `ATTACH` for cross-database SQL.
6. **Only then**, if wanted, migrate storage from CSV to SQLite. It is
   independent of the above and should not be mixed into the same change.

## The blocking question

**Does the second database look like this one?**

- **Same shape** — suppliers, products, prices in a different trade: one set
  of tools with a `db` parameter, one shared schema, much less work.
- **A different shape** — a car inventory, a reading list, a client roster:
  separate schemas and separate tool sets. More work, but the isolation falls
  out naturally rather than being enforced by a parameter.

Nothing should be built until this is answered. Everything from step 3 onward
depends on it, and guessing wrong means rewriting the engine twice.
