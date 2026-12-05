# The agy workspace

This is where the Antigravity CLI (`agy`) runs when it is doing data entry for
the SmartHomes database.

```
cd D:\SmartHomes\agy
agy
```

Then just talk to it: *"Noor quoted 850 for the 2 gang switch, 790 over 50
pieces"*. It finds the supplier, finds the product, logs the call and records
both price tiers.

## What is set up

| Piece | Where | What it does |
|---|---|---|
| MCP server | `~/.gemini/config/mcp_config.json` | Registered as `smarthomes`, **user-level** — `agy` sees it from any folder, not just this one |
| Instructions | `AGENTS.md` in this folder | The standing contract: search before adding, never guess an id, never overwrite a price |
| Skill | `.gemini/skills/smarthomes-entry/SKILL.md` | The procedure for recording things: how to ask when a name is ambiguous instead of guessing, how to report a corrected spelling, how to sign entries. Loads itself when it is relevant. |

The same folder is the workspace the [Discord bridge](../bridge/README.md)
points `agy acp` at, so the instructions and the skill apply to everyone who
reaches the database that way too.

Check the server is registered:

```
agy mcp list
```

It should show `smarthomes  stdio  enabled`.

## Permissions — the one thing left to decide

`agy` asks before letting an agent call an MCP tool. **Interactively that is
all you need**: run `agy`, and approve the prompt the first time it reaches for
the database.

Headless runs (`agy -p "..."`) cannot show a prompt, so they fail with:

> a tool required the "mcp" permission that headless mode cannot prompt for

If you want unattended runs, add an allow-rule to
`~/.gemini/antigravity-cli/settings.json`:

```json
{
  "model": "Gemini 4 Argon (High)",
  "permissions": {
    "allow": ["mcp(smarthomes)"]
  },
  "trustedWorkspaces": [
    "D:\\SmartHomes\\agy"
  ]
}
```

Keep whatever is already in that file and add the two new keys.

**The Discord bridge does not need this.** It talks ACP, where the agent asks
*it* for permission before every tool call, and `bridge/policy.py` answers.
That is a better arrangement than a settings file — it allows the database
tools and refuses everything else in code, and no edit to `settings.json` can
widen it.

**What that trades away:** the agent can then read *and write* the database
without asking each time — adding suppliers, prices and calls on its own. The
guard rails are still there (it cannot create a duplicate supplier without
confirming, cannot overwrite a price, and `remove_record` archives rather than
deletes), but nobody is checking each write as it happens. Scope the rule to
`mcp(smarthomes)` and nothing else, so it only covers this database.

Prefer `--dangerously-skip-permissions` only for a one-off test. It
auto-approves *every* tool, including the shell.

## If something goes wrong

- **"No MCP servers configured"** — re-run:
  `agy mcp add -e PYTHONIOENCODING=utf-8 smarthomes "D:\programs\python\python.exe" "D:\SmartHomes\scripts\mcp_server.py"`
- **Tools listed but failing** — test the server on its own, outside `agy`:
  `python D:\SmartHomes\scripts\test_protocol.py`. If that passes, the problem
  is in `agy`'s config or permissions, not the database.
- **Arabic text looks like `???`** — the `PYTHONIOENCODING=utf-8` env var is
  missing from the server config.

## A rule of thumb

This agent is for volume: logging calls, copying prices off store pages,
adding suppliers one at a time. Anything that needs judgement — deciding who to
buy from, reading a price trend, changing how the database works — is worth
doing in Claude Code from `D:\SmartHomes` instead.
