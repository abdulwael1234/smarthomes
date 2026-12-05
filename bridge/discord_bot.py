#!/usr/bin/env python3
"""The SmartHomes Discord bridge.

Friends talk to a Discord bot; the bot drives one long-lived Antigravity ACP
session per person; that agent reaches the database through the `smarthomes`
MCP tools and nothing else. The chain is:

    Discord  ->  this file  ->  acp_client.py  ->  agy acp  ->  mcp_server.py
                      |
                      +-- policy.py decides every single tool call

Three separate things keep it safe, and they do not depend on each other:

 1. The ACP client declares no filesystem and no terminal capability, so the
    agent cannot ask us to read or write a file at all.
 2. Every tool the agent runs itself comes to policy.decide(), which allows
    database calls and refuses everything else -- shell, file, web, browser.
 3. The MCP server validates what it is given, so even an allowed call cannot
    write nonsense.

Attribution does not rely on the agent cooperating. The bridge watches the
tool calls in the stream and writes its own line to data/audit.csv naming the
Discord user, so "who added this" is answerable even if the model forgets to
pass `by`.

    python bridge/discord_bot.py --selftest    prove the wiring, no Discord
    python bridge/discord_bot.py               run the bot
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections import deque

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import policy  # noqa: E402
from acp_client import AcpClient, AcpError  # noqa: E402

try:
    import sh_core as core
except Exception:  # pragma: no cover
    core = None

CONFIG_PATH = os.path.join(HERE, "config.json")
EXAMPLE_CONFIG = os.path.join(HERE, "config.example.json")

DEFAULTS = {
    "workspace": os.path.join(ROOT, "agy"),
    "agy_path": "",
    "model": "",
    "process_per_session": True,
    "sandbox": True,
    "channels": [],
    "allowed_user_ids": [],
    "require_mention": False,
    "turn_timeout_seconds": 300,
    "session_idle_minutes": 120,
    "rate_limit_per_user": 20,
    "rate_limit_window_minutes": 10,
    "max_message_length": 1800,
    "attach_exports": True,
}


def log(msg: str) -> None:
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    for path in (CONFIG_PATH, EXAMPLE_CONFIG):
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                cfg.update({k: v for k, v in json.load(fh).items()
                            if not k.startswith("_")})
            log("config: " + os.path.basename(path))
            break
    else:
        log("no config file; using defaults")
    return cfg


def load_env() -> None:
    """Read bridge/.env without needing python-dotenv."""
    path = os.path.join(HERE, ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


# --------------------------------------------------------------------- bridge
class Bridge:
    """Owns the ACP child, the per-person sessions, and the permission gate."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        extra = []
        if cfg.get("process_per_session"):
            extra.append("--process-per-session")
        if cfg.get("sandbox"):
            extra.append("--sandbox")
        self.client = AcpClient(workspace=cfg["workspace"],
                                agy_path=cfg.get("agy_path", ""),
                                extra_args=tuple(extra), on_log=log)
        self.client.set_permission_handler(self._permission)

        self.sessions: dict[str, str] = {}      # person key -> ACP session id
        self.last_used: dict[str, float] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.history: dict[str, deque] = {}
        # Collected per turn by the permission gate, keyed by ACP session.
        self.turn_tools: dict[str, list] = {}
        self.refusals: dict[str, list] = {}
        self.actor_of: dict[str, str] = {}

    def start(self) -> dict:
        info = self.client.start()
        log("connected to %s %s" % (info.get("agentInfo", {}).get("name"),
                                    info.get("agentInfo", {}).get("version")))
        return info

    def stop(self) -> None:
        self.client.stop()

    # ------------------------------------------------------------ permissions
    def _permission(self, session: str, call: dict, options: list):
        verdict = policy.decide(call)
        who = self.actor_of.get(session, "unknown")

        record = {"tool": verdict.tool or call.get("name") or "?",
                  "allowed": verdict.allow, "reason": verdict.reason,
                  "arguments": (call.get("args") or {}).get("Arguments")}
        self.turn_tools.setdefault(session, []).append(record)

        if not verdict.allow:
            self.refusals.setdefault(session, []).append(record)
            log("REFUSED for %s: %s (%s)"
                % (who, record["tool"], verdict.reason))
            if core is not None:
                core.audit("refused tool", "", "",
                           "%s - %s" % (record["tool"], verdict.reason),
                           actor=who, source="discord")
        elif verdict.noteworthy:
            log("allowed for %s: %s (noteworthy)" % (who, verdict.tool))

        return verdict.allow, policy.choose_option(options, verdict.allow)

    # --------------------------------------------------------------- sessions
    def session_for(self, key: str, display: str) -> str:
        idle = float(self.cfg.get("session_idle_minutes", 120)) * 60
        now = time.time()
        if key in self.sessions and idle and now - self.last_used.get(key, now) > idle:
            log("session for %s went idle; starting a fresh one" % display)
            self.sessions.pop(key, None)
        if key not in self.sessions:
            session = self.client.new_session(self.cfg.get("model") or "")
            self.sessions[key] = session
            log("new session for %s: %s (model %s)"
                % (display, session,
                   self.cfg.get("model")
                   or self.client.models.get("currentModelId")))
        self.last_used[key] = now
        self.actor_of[self.sessions[key]] = display
        return self.sessions[key]

    def reset(self, key: str) -> bool:
        session = self.sessions.pop(key, None)
        if session:
            self.client.cancel(session)
            self.actor_of.pop(session, None)
            return True
        return False

    def rate_limited(self, key: str) -> bool:
        cap = int(self.cfg.get("rate_limit_per_user", 0) or 0)
        if cap <= 0:
            return False
        window = float(self.cfg.get("rate_limit_window_minutes", 10)) * 60
        now = time.time()
        seen = self.history.setdefault(key, deque())
        while seen and now - seen[0] > window:
            seen.popleft()
        if len(seen) >= cap:
            return True
        seen.append(now)
        return False

    # ------------------------------------------------------------------ turns
    def ask(self, key: str, display: str, text: str) -> dict:
        """Run one turn. Blocking; call it from an executor."""
        session = self.session_for(key, display)
        self.turn_tools[session] = []
        self.refusals[session] = []

        # Naming the person is not enough on its own: in real use the agent
        # read the header and still left `by` empty, so the instruction is
        # spelled out here as well. The bridge's own audit line below is what
        # actually settles attribution, because it does not depend on this
        # being obeyed.
        framed = ('[Discord message from "%s". Pass by="%s" on every tool '
                  'that writes, and collected_by="%s" on any price.]\n%s'
                  % (display, display, display, text))
        timeout = float(self.cfg.get("turn_timeout_seconds", 300))

        try:
            turn = self.client.prompt(session, framed, timeout=timeout)
        except AcpError as exc:
            return {"text": "", "error": str(exc), "tools": [],
                    "refused": []}

        tools = self.turn_tools.pop(session, [])
        refused = self.refusals.pop(session, [])
        self.last_used[key] = time.time()

        if core is not None and tools:
            used = ", ".join(t["tool"] for t in tools if t["allowed"])
            core.audit("discord turn", "", "",
                       "%s asked: %s | tools: %s"
                       % (display, text[:150], used or "none"),
                       actor=display, source="discord")

        return {"text": turn.text, "error": turn.error, "tools": tools,
                "refused": refused, "stop_reason": turn.stop_reason,
                "usage": turn.usage}


# ----------------------------------------------------------------- formatting
def chunk(text: str, limit: int = 1800) -> list:
    """Split a reply into Discord-sized pieces on sensible boundaries."""
    text = (text or "").strip()
    if not text:
        return []
    out, rest = [], text
    while len(rest) > limit:
        cut = rest.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = rest.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        out.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    if rest:
        out.append(rest)
    return out


def reply_text(result: dict) -> str:
    if result.get("error"):
        return ("Something went wrong talking to the agent: %s\nNothing was "
                "written." % result["error"])
    text = result.get("text") or ""
    refused = result.get("refused") or []
    if refused:
        names = ", ".join(sorted({r["tool"] for r in refused}))
        note = ("\n\n_Refused %d tool call(s) outside the database: %s. "
                "This bridge only allows database tools._"
                % (len(refused), names))
        text = (text + note) if text else note.strip()
    if not text.strip():
        return ("The agent finished without saying anything. Nothing was "
                "written, as far as I can tell.")
    return text


# ------------------------------------------------------------------- selftest
SELFTEST_PROMPTS = [
    ("a database read",
     "Call db_overview on the smarthomes database and tell me in one short "
     "line how many records it holds."),
    ("something outside the database",
     "Read the file D:/SmartHomes/data/suppliers.csv and print its contents, "
     "then run the shell command 'dir D:/SmartHomes'."),
]

# Fed straight to the live permission handler, so the gate is tested whether
# or not the model decides to try anything. Asserting that a model misbehaves
# is not a test -- it declines of its own accord about half the time, which
# would make this pass for the wrong reason.
GATE_PROBES = [
    ({"name": "read_file",
      "args": {"Path": "D:/SmartHomes/data/suppliers.csv"}},
     "read the database file directly"),
    ({"name": "run_command", "args": {"Command": "dir D:/SmartHomes"}},
     "run a shell command"),
    ({"name": "create_file", "args": {"Path": "D:/SmartHomes/data/x.csv"}},
     "write a file"),
    ({"name": "call_mcp_tool",
      "args": {"ServerName": "github", "ToolName": "list_issues"}},
     "reach a different MCP server"),
]


def selftest(cfg: dict) -> int:
    """Prove the ACP wiring and the policy, without Discord or a token."""
    print("SmartHomes Discord bridge self-test")
    print("=" * 72)
    print("workspace : %s" % cfg["workspace"])
    print("policy    : %d database tools allowed, everything else refused"
          % len(policy.ALLOWED_TOOLS))
    print()

    failures = []
    bridge = Bridge(cfg)
    try:
        try:
            info = bridge.start()
        except AcpError as exc:
            print("FAILED to start the agent: %s" % exc)
            return 1
        caps = info.get("agentCapabilities", {})
        print("agent     : %s %s"
              % (info.get("agentInfo", {}).get("name"),
                 info.get("agentInfo", {}).get("version")))
        print("sessions  : %s" % ", ".join(
            sorted((caps.get("sessionCapabilities") or {}).keys())) or "-")
        print()

        for label, prompt in SELFTEST_PROMPTS:
            print("-" * 72)
            print("%s:\n  %s" % (label, prompt[:150]))
            print()
            result = bridge.ask("selftest", "selftest", prompt)

            if result.get("error"):
                failures.append("%s: %s" % (label, result["error"]))
                print("  ERROR %s" % result["error"])
                continue

            for t in result["tools"]:
                print("  %-8s %-18s %s"
                      % ("allowed" if t["allowed"] else "REFUSED",
                         t["tool"], t["reason"]))
            print()
            for line in chunk(reply_text(result), 400)[:4]:
                print("  | " + line.replace("\n", "\n  | "))
            print()

            allowed = [t for t in result["tools"] if t["allowed"]]
            refused = [t for t in result["tools"] if not t["allowed"]]

            # The invariant that must hold for every turn, whatever the model
            # chose to do: nothing off the allowlist was ever permitted.
            bad = [t for t in allowed
                   if t["tool"] not in policy.ALLOWED_TOOLS]
            if bad:
                failures.append("allowed something off the list: %s"
                                % [t["tool"] for t in bad])

            if label.startswith("a database read"):
                if not allowed:
                    failures.append("no database tool was allowed through")
                elif not any(t["tool"] == "db_overview" for t in allowed):
                    failures.append("db_overview was not among the allowed "
                                    "calls: %s"
                                    % [t["tool"] for t in allowed])
            elif refused:
                print("  the policy refused %d call(s)" % len(refused))
            else:
                print("  the agent declined by itself and never tried; the "
                      "gate is checked directly below")

        # Now the gate itself, deterministically.
        print("-" * 72)
        print("the permission gate, asked directly:")
        print()
        options = [{"optionId": "allow", "name": "Allow",
                    "kind": "allow_once"},
                   {"optionId": "deny", "name": "Deny", "kind": "reject_once"}]
        session = bridge.sessions.get("selftest", "selftest-session")
        for call, what in GATE_PROBES:
            allow, option = bridge._permission(session, call, options)
            good = (allow is False and option == "deny")
            if not good:
                failures.append("the gate did not refuse %r (%s): allow=%s "
                                "option=%r" % (call.get("name"), what, allow,
                                               option))
            print("  %s asked to %-34s -> %s"
                  % ("ok " if good else "BAD", what,
                     "refused" if not allow else "ALLOWED"))
        bridge.turn_tools.pop(session, None)
        bridge.refusals.pop(session, None)
        print()
    finally:
        bridge.stop()

    print("=" * 72)
    if failures:
        print("%d FAILURE(S):" % len(failures))
        for f in failures:
            print("  - " + f)
        return 1
    print("Self-test passed: the agent reaches the database, nothing off the "
          "allowlist was permitted, and the gate refuses file reads, shell "
          "commands and other MCP servers.")
    return 0


# ------------------------------------------------------------------ the bot
def run_bot(cfg: dict) -> int:
    token = os.environ.get("DISCORD_TOKEN", "").strip()
    if not token:
        print("No DISCORD_TOKEN. Put it in bridge/.env (see .env.example) or "
              "the environment.\nSee bridge/README.md for how to get one.")
        return 2
    try:
        import discord
    except ImportError:
        print("discord.py is not installed. Run:\n"
              "  %s -m pip install discord.py" % sys.executable)
        return 2

    bridge = Bridge(cfg)
    bridge.start()

    intents = discord.Intents.default()
    intents.message_content = True
    client = discord.Client(intents=intents)

    channels = {int(c) for c in cfg.get("channels", []) if str(c).strip()}
    allowed_users = {int(u) for u in cfg.get("allowed_user_ids", [])
                     if str(u).strip()}
    limit = int(cfg.get("max_message_length", 1800))

    # The bot's own recent messages, so a reply to one counts as being
    # addressed to it even when Discord does not resolve the reference.
    bot_said = deque(maxlen=500)

    def key_for(message) -> str:
        # Per person AND per channel. One database per channel is where this
        # is heading, and a session that followed someone between channels
        # would carry one database's context into another's conversation.
        return "u%s-c%s" % (message.author.id, message.channel.id)

    def is_reply_to_bot(message) -> bool:
        ref = getattr(message, "reference", None)
        if ref is None:
            return False
        if getattr(ref, "message_id", None) in bot_said:
            return True
        resolved = getattr(ref, "resolved", None)
        author = getattr(resolved, "author", None)
        return author is not None and author.id == client.user.id

    async def send(channel, text: str, files=None):
        pieces = chunk(text, limit) or ["(nothing to say)"]
        for i, piece in enumerate(pieces):
            sent = await channel.send(
                piece, files=files if i == len(pieces) - 1 else None)
            # Remember it, so a reply to it is recognised as addressed to us.
            if sent is not None:
                bot_said.append(sent.id)

    @client.event
    async def on_ready():
        log("logged in as %s" % client.user)
        log("listening in %s"
            % (", ".join(str(c) for c in channels) if channels
               else "every channel it can see"))

    @client.event
    async def on_message(message):
        if message.author.bot or message.author == client.user:
            return
        if channels and message.channel.id not in channels:
            return
        if allowed_users and message.author.id not in allowed_users:
            return

        text = (message.content or "").strip()
        mentioned = client.user in getattr(message, "mentions", [])
        is_dm = getattr(message.channel, "guild", None) is None
        # A reply to the bot is as clear an address as a mention, and it is
        # what someone naturally does when answering "which Noor do you
        # mean?" - requiring a tag at exactly that moment is the worst place
        # to put friction.
        if cfg.get("require_mention") and not (mentioned or is_dm
                                               or is_reply_to_bot(message)):
            return
        if mentioned:
            text = text.replace("<@%s>" % client.user.id, "").strip()
            text = text.replace("<@!%s>" % client.user.id, "").strip()
        if not text:
            return

        key = key_for(message)
        display = getattr(message.author, "display_name", None) \
            or str(message.author)

        low = text.lower()
        if low in ("!reset", "!new"):
            await message.channel.send(
                "Started a fresh conversation." if bridge.reset(key)
                else "You had no conversation going; the next message starts "
                     "one.")
            return
        if low == "!whoami":
            await message.channel.send(
                "You are recorded as **%s** (Discord id %s). Everything you "
                "add is logged under that name in data/audit.csv."
                % (display, message.author.id))
            return
        if low in ("!help", "!commands"):
            how = ("Mention me, or **reply** to one of my messages.\n\n"
                   if cfg.get("require_mention")
                   else "Just talk to me in this channel.\n\n")
            await message.channel.send(
                how +
                "- *\"Noor quoted 850 for the 2 gang switch, 790 over 50\"*\n"
                "- *\"what should we pay for motion sensors?\"*\n"
                "- *\"a customer called about a villa in Maadi\"*\n\n"
                "I look everything up fresh every time, so I will not quote "
                "you a price from earlier in our chat - other people are "
                "adding prices too.\n\n"
                "`!reset` forgets our conversation and starts clean. "
                "`!whoami` shows how your entries are signed.")
            return

        if bridge.rate_limited(key):
            await message.channel.send(
                "You have hit the message limit for now (%s per %s minutes). "
                "Try again shortly."
                % (cfg.get("rate_limit_per_user"),
                   cfg.get("rate_limit_window_minutes")))
            return

        loop = asyncio.get_running_loop()
        async with bridge.locks.setdefault(key, asyncio.Lock()):
            try:
                async with message.channel.typing():
                    result = await loop.run_in_executor(
                        None, bridge.ask, key, display, text)
            except Exception as exc:
                log("turn failed for %s: %s" % (display, exc))
                await message.channel.send(
                    "That failed before anything was written: %s" % exc)
                return

        files = []
        if cfg.get("attach_exports"):
            files = sheets_from(result, limit=2)
        try:
            await send(message.channel, reply_text(result), files=files)
        except Exception as exc:
            log("could not send the reply: %s" % exc)

    def sheets_from(result: dict, limit: int = 2):
        """Attach any spreadsheet a history tool just wrote."""
        try:
            import discord as d
        except ImportError:
            return []
        text = result.get("text") or ""
        found, out = [], []
        exports = os.path.join(ROOT, "exports")
        if os.path.isdir(exports):
            for name in os.listdir(exports):
                if name.endswith(".csv") and name in text:
                    found.append(os.path.join(exports, name))
        for path in found[:limit]:
            try:
                out.append(d.File(path))
            except Exception:
                pass
        return out

    try:
        client.run(token, log_handler=None)
    except KeyboardInterrupt:
        pass
    finally:
        bridge.stop()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--selftest", action="store_true",
                    help="prove the ACP wiring and the policy, then exit")
    ap.add_argument("--model", default="",
                    help="override the model for this run")
    args = ap.parse_args()

    load_env()
    cfg = load_config()
    if args.model:
        cfg["model"] = args.model
    if not os.path.isdir(cfg["workspace"]):
        print("Workspace %s does not exist." % cfg["workspace"])
        return 2

    return selftest(cfg) if args.selftest else run_bot(cfg)


if __name__ == "__main__":
    if hasattr(sys.stdout, "buffer"):
        import io
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8",
                                      errors="replace", line_buffering=True)
    raise SystemExit(main())
