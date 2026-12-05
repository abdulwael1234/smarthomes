# The Discord bridge

Lets other people put things into the database by talking to a Discord bot,
without any of them needing this machine, Python, or the command line.

```
Discord  ->  discord_bot.py  ->  agy acp  ->  mcp_server.py  ->  data/*.csv
                   |
                   +--  policy.py judges every tool call
```

One `agy` process runs in the background holding a session per person. It is
started by the bot, so there is only one thing to launch.

## Getting it running

**1. Make a Discord application.**

1. [discord.com/developers/applications](https://discord.com/developers/applications)
   → **New Application**, name it anything.
2. **Bot** in the sidebar → **Reset Token** → copy it.
3. Still on the Bot page, turn on **Message Content Intent**. Without it the
   bot receives empty messages and will look broken.
4. **OAuth2 → URL Generator**: tick `bot`, then under permissions tick
   **Send Messages**, **Read Message History** and **Attach Files**. Open the
   generated URL and add it to your server.

**2. Put the token in `bridge/.env`:**

```
DISCORD_TOKEN=paste-it-here
```

That file is gitignored. The token is a password for the bot — anyone holding
it can post as it.

**3. Choose which channels it answers in.** Copy `config.example.json` to
`config.json` and fill in `channels`. In Discord, turn on Developer Mode
(Settings → Advanced), then right-click a channel → Copy Channel ID.

Leaving `channels` empty means **every channel the bot can see**, which is
rarely what you want. As currently set up, `config.json` names one channel and
sets `require_mention: true`, so the bot answers only when it is mentioned,
when you reply to one of its messages, or in a direct message.

**4. Check it before inviting anyone:**

```
python bridge/discord_bot.py --selftest
```

This starts `agy acp`, asks for the record count, then deliberately asks it to
read a file and run a shell command. It passes only if the database answer
comes back *and* the other two are refused. No Discord token needed.

**5. Start it:**

```
python bridge/discord_bot.py
```

or double-click `run_bot.cmd`. The bot stops when the window closes. To keep
it running after you log out, make a Task Scheduler task that runs
`run_bot.cmd` at logon with "Run whether user is logged on or not".

## Talking to it

Plain language, in Arabic or English:

> Noor quoted 850 for the 2 gang switch, 790 over 50 pieces

> ايه سعر حساس الحركة؟

> a customer called about a villa in Maadi, 3 bedrooms, budget 80k

Three commands: `!reset` starts a fresh conversation, `!whoami` shows how your
entries are signed, `!help` gives examples.

## What it is allowed to do

`policy.py` holds the allowlist, and it is the real boundary: the agent asks
permission for **every** tool call and that file decides. Three layers, none
depending on another:

| Layer | What it stops |
|---|---|
| No filesystem or terminal capability is declared to the agent | It cannot ask the bridge to read or write a file at all |
| `policy.py` refuses anything that is not a `smarthomes` database tool | Shell commands, file reads, web searches, browser control, other MCP servers |
| The MCP server validates every write | Bad enum values, invented ids, a price on a product that does not exist |

Currently **all 21 database tools are allowed, including `update_record` and
`remove_record`** — your decision. Worth knowing what that does and does not
mean:

- `remove_record` archives to `data/_archive.csv` rather than deleting, and
  `restore_record` puts it back. A deletion is recoverable.
- A price is never overwritten, by anyone, through any tool. History is safe
  by construction.
- Removals, restores, edits, SQL queries and lexicon changes are logged every
  time as noteworthy.

This stopped being hypothetical on the first real session. The user typed
*"clear your data base"*, the bot asked whether that was meant, they said yes,
and all six records went in a single turn. Every one of them was archived, so
`restore_record` can put them back — and that is the whole reason the decision
to allow deletion was survivable rather than a disaster. Read `list_archived`
before restoring anything, though: test runs leave the same record ids in the
archive several times over, and a restore takes the most recent copy.

To narrow it later, take a name out of `ALLOWED_TOOLS` in `policy.py` and
restart. Taking out `remove_record` and `update_record` leaves friends able to
look things up and add, which is the usual arrangement.

Run `python bridge/policy.py` to test the allowlist. It includes the trap that
caught an early draft: a request to read `D:/SmartHomes/data/suppliers.csv`
contains the word "smarthomes" in its path, so matching on the payload text
would have waved it straight through. The policy reads the structured
`ServerName` and `ToolName` fields instead.

## Who added what

Two independent records, and the second is the one to trust:

- The agent passes `by` on each write, so `data/audit.csv` names the person
  per record. This depends on the model doing as it is told.
- The bridge writes **its own** line per message — who sent it, what they
  said, and every tool that ran. It does not depend on the model at all.

`!whoami` tells someone how their entries are signed. Prices also carry
`collected_by`.

```
python scripts/db.py query "select ts, actor, source, action, \"table\", record_id, detail from audit order by ts desc limit 20"
```

`table` is a SQL keyword, so it needs the quotes. To see just what came in
through Discord, or just what was refused:

```
python scripts/db.py query "select ts, actor, detail from audit where source='discord' order by ts desc limit 20"
python scripts/db.py query "select ts, actor, detail from audit where action='refused tool' order by ts desc"
```

## Cost

Every message goes through your Antigravity quota, shared with your own `agy`
use. `agy usage` shows where it stands. `model` in the config chooses what
runs: data entry does not need the largest model, and `gemini-4-hydrogen-low`
is the default here — the cheapest tier on offer, and it scored 7/7 on the
entry behaviours that actually protect the database. `gemini-4-neon-*`,
`gemini-4-carbon-*`, `claude-sonnet-5-5-*` and `claude-opus-5-5-*` are the
other options, each in low/medium/high. Before changing it, run
`python scripts/test_models.py <model-id>` — it scores a model on asking
instead of guessing, splitting price tiers, correcting spelling and inventing
nothing. Note that it clears the database to do so.

The rate limit (20 messages per person per 10 minutes by default) is as much
about quota as about abuse.

## When something goes wrong

- **The bot is online but silent** — `channels` in `config.json` does not
  include that channel, or Message Content Intent is off.
- **"No DISCORD_TOKEN"** — `bridge/.env` is missing or empty.
- **"Cannot find agy"** — set `agy_path` in `config.json` to the full path of
  `agy.exe`.
- **Everything is refused** — run `python bridge/policy.py`. If that passes,
  the tool being asked for genuinely is not a database tool; the log line says
  which it was.
- **The database itself is suspect** — `python scripts/db.py check`, and
  `python scripts/db.py test` for the whole suite. Those do not involve the
  bridge at all.
- **A friend deleted something** — `list_archived` finds it, `restore_record`
  puts it back. Ask them to do it, or do it yourself from Claude Code.
