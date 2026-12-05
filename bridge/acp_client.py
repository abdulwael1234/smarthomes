#!/usr/bin/env python3
"""A small Agent Client Protocol client for driving `agy acp` over stdio.

Antigravity can run as an ACP server: one long-lived process that holds
sessions, and asks its client for permission before every tool call. That is
why this bridge talks ACP instead of spawning `agy -p` per message --

  * the permission decision lands in our code (see policy.py) rather than in
    a settings file,
  * each person gets their own session, so two people's conversations cannot
    bleed into each other,
  * and nothing starts up per message.

Verified against Antigravity ACP Server 1.5.25:

    -> initialize {protocolVersion: 1, clientCapabilities: {...}}
    <- {protocolVersion, agentCapabilities, agentInfo, authMethods}
    -> session/new {cwd, mcpServers: []}
    <- {sessionId, models: {currentModelId, availableModels}}
    -> session/prompt {sessionId, prompt: [{type: "text", text}]}
    <- {stopReason, usage}                      (after the turn finishes)
    <- session/update notifications throughout
    <- session/request_permission  -> {outcome: {outcome, optionId}}

This client declares **no filesystem and no terminal capability**, which is
load-bearing: an ACP agent can only read or write files through its client,
so declining those means the request cannot even be made. The permission
policy is then the second line of defence, for the tools the agent runs
itself.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid

DEFAULT_AGY = os.path.join(os.environ.get("LOCALAPPDATA", ""),
                           "agy", "bin", "agy.exe")


class AcpError(RuntimeError):
    pass


class ToolEvent:
    """One tool the agent ran during a turn, as the bridge saw it."""

    def __init__(self, name: str, server: str = "", tool: str = "",
                 arguments=None, allowed: bool | None = None,
                 reason: str = ""):
        self.name = name
        self.server = server
        self.tool = tool
        self.arguments = arguments
        self.allowed = allowed
        self.reason = reason

    def describe(self) -> str:
        what = self.tool or self.name
        if self.allowed is False:
            return "REFUSED %s (%s)" % (what, self.reason)
        return what

    def __repr__(self) -> str:
        return "<ToolEvent %s>" % self.describe()


class Turn:
    """What came back from one prompt."""

    def __init__(self):
        self.text_parts: list[str] = []
        self.tools: list[ToolEvent] = []
        self.refusals: list[ToolEvent] = []
        self.stop_reason = ""
        self.usage: dict = {}
        self.error = ""

    @property
    def text(self) -> str:
        return "".join(self.text_parts).strip()


class AcpClient:
    """Speaks ACP to an `agy acp` child process.

    One client, one child, many sessions. Requests block the calling thread
    until the agent replies, so callers on an event loop should hand them to
    an executor.
    """

    def __init__(self, workspace: str, agy_path: str = "",
                 extra_args: tuple = (), on_log=None):
        self.workspace = workspace
        self.agy_path = agy_path or DEFAULT_AGY
        self.extra_args = tuple(extra_args)
        self.on_log = on_log or (lambda msg: None)

        self.proc: subprocess.Popen | None = None
        self.agent_info: dict = {}
        self.models: dict = {}

        self._next_id = 0
        self._send_lock = threading.Lock()
        self._replies: dict[int, dict] = {}
        self._reply_ready = threading.Condition()
        self._turns: dict[str, Turn] = {}        # sessionId -> live turn
        self._permission_cb = None
        self._stopping = False

    # ---------------------------------------------------------------- process
    def start(self, timeout: float = 60.0) -> dict:
        if not os.path.exists(self.agy_path):
            raise AcpError("Cannot find agy at %s. Set agy_path in the "
                           "config." % self.agy_path)
        if not os.path.isdir(self.workspace):
            raise AcpError("Workspace %s does not exist" % self.workspace)

        args = [self.agy_path, "acp", "--stdio"] + list(self.extra_args)
        self.proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8",
            errors="replace", bufsize=1, cwd=self.workspace)

        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

        reply = self._request("initialize", {
            "protocolVersion": 1,
            # Declining both is the point: an agent cannot touch the
            # filesystem or a terminal through a client that offers neither.
            "clientCapabilities": {
                "fs": {"readTextFile": False, "writeTextFile": False},
                "terminal": False,
            },
            "clientInfo": {"name": "smarthomes-bridge", "version": "1.0.0"},
        }, timeout=timeout)
        result = reply.get("result", {})
        self.agent_info = result.get("agentInfo", {})
        return result

    def stop(self) -> None:
        self._stopping = True
        if not self.proc:
            return
        try:
            self.proc.terminate()
            self.proc.wait(timeout=10)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass

    @property
    def alive(self) -> bool:
        return bool(self.proc) and self.proc.poll() is None

    def set_permission_handler(self, fn) -> None:
        """fn(session_id, tool_call, options) -> (allow: bool, option_id)."""
        self._permission_cb = fn

    # ----------------------------------------------------------------- wire
    def _write(self, obj: dict) -> None:
        if not self.proc or not self.proc.stdin:
            raise AcpError("the agent process is not running")
        raw = json.dumps(obj, ensure_ascii=False)
        with self._send_lock:
            try:
                self.proc.stdin.write(raw + "\n")
                self.proc.stdin.flush()
            except (OSError, ValueError) as exc:
                raise AcpError("lost the agent process: %s" % exc)

    def _request(self, method: str, params: dict,
                 timeout: float = 600.0) -> dict:
        with self._reply_ready:
            self._next_id += 1
            mid = self._next_id
        self._write({"jsonrpc": "2.0", "id": mid, "method": method,
                     "params": params})

        deadline = time.monotonic() + timeout
        with self._reply_ready:
            while mid not in self._replies:
                if not self.alive:
                    raise AcpError("the agent stopped before replying to %s"
                                   % method)
                left = deadline - time.monotonic()
                if left <= 0:
                    raise AcpError("%s timed out after %.0fs"
                                   % (method, timeout))
                self._reply_ready.wait(min(left, 1.0))
            reply = self._replies.pop(mid)

        if "error" in reply:
            err = reply["error"]
            raise AcpError("%s failed: %s"
                           % (method, err.get("message") or json.dumps(err)))
        return reply

    def _read_stdout(self) -> None:
        assert self.proc and self.proc.stdout
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                self.on_log("agent sent something that is not JSON: %s"
                            % line[:200])
                continue
            try:
                self._handle(msg)
            except Exception as exc:
                self.on_log("error handling an agent message: %s" % exc)
        with self._reply_ready:
            self._reply_ready.notify_all()

    def _read_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        for line in self.proc.stderr:
            line = line.rstrip()
            if line and not self._stopping:
                self.on_log("agy: " + line[:300])

    def _handle(self, msg: dict) -> None:
        if "id" in msg and ("result" in msg or "error" in msg):
            with self._reply_ready:
                self._replies[msg["id"]] = msg
                self._reply_ready.notify_all()
            return

        method = msg.get("method", "")
        params = msg.get("params") or {}

        if method == "session/request_permission":
            self._on_permission(msg.get("id"), params)
            return
        if method == "session/update":
            self._on_update(params)
            return

        # The agent should not be asking for these at all: we said we cannot
        # do them. Refuse clearly rather than silently, and say so in the log.
        if method.startswith("fs/") or method.startswith("terminal/"):
            self.on_log("REFUSED %s - this client offers no filesystem or "
                        "terminal access" % method)
            if msg.get("id") is not None:
                self._write({"jsonrpc": "2.0", "id": msg["id"],
                             "error": {"code": -32601,
                                       "message": "not supported by this "
                                                  "client"}})
            return

        if msg.get("id") is not None:
            self._write({"jsonrpc": "2.0", "id": msg["id"],
                         "error": {"code": -32601,
                                   "message": "method not supported"}})

    def _on_permission(self, mid, params: dict) -> None:
        session = params.get("sessionId", "")
        call = params.get("toolCall") or {}
        options = params.get("options") or []

        allow, option_id = False, None
        if self._permission_cb:
            try:
                allow, option_id = self._permission_cb(session, call, options)
            except Exception as exc:
                self.on_log("permission handler failed, refusing: %s" % exc)
                allow, option_id = False, None

        if option_id is None:
            # Nothing usable to answer with. Cancel rather than guess.
            self._write({"jsonrpc": "2.0", "id": mid,
                         "result": {"outcome": {"outcome": "cancelled"}}})
            return
        self._write({"jsonrpc": "2.0", "id": mid,
                     "result": {"outcome": {"outcome": "selected",
                                            "optionId": option_id}}})

    def _on_update(self, params: dict) -> None:
        session = params.get("sessionId", "")
        update = params.get("update") or {}
        kind = update.get("sessionUpdate", "")
        turn = self._turns.get(session)
        if turn is None:
            return

        if kind == "agent_message_chunk":
            text = (update.get("content") or {}).get("text") or ""
            if text:
                turn.text_parts.append(text)
        elif kind == "tool_call":
            raw = update.get("rawInput") or update.get("args") or {}
            turn.tools.append(ToolEvent(
                name=str(update.get("name") or update.get("title") or ""),
                server=str(raw.get("ServerName") or ""),
                tool=str(raw.get("ToolName") or ""),
                arguments=raw.get("Arguments")))

    # -------------------------------------------------------------- sessions
    def new_session(self, model: str = "") -> str:
        reply = self._request("session/new",
                              {"cwd": self.workspace, "mcpServers": []},
                              timeout=120.0)
        result = reply.get("result", {})
        session = result.get("sessionId")
        if not session:
            raise AcpError("the agent did not return a session id")
        self.models = result.get("models", {}) or {}
        if model:
            self.set_model(session, model)
        return session

    def set_model(self, session: str, model: str) -> bool:
        available = [m.get("modelId")
                     for m in self.models.get("availableModels", [])]
        if available and model not in available:
            self.on_log("model %r is not offered; staying on %s. Available: %s"
                        % (model, self.models.get("currentModelId"),
                           ", ".join(str(a) for a in available)))
            return False
        try:
            self._request("session/set_model",
                          {"sessionId": session, "modelId": model},
                          timeout=60.0)
            return True
        except AcpError as exc:
            self.on_log("could not set the model: %s" % exc)
            return False

    def prompt(self, session: str, text: str, timeout: float = 300.0) -> Turn:
        """Send one message and wait for the whole turn."""
        turn = Turn()
        self._turns[session] = turn
        try:
            reply = self._request(
                "session/prompt",
                {"sessionId": session,
                 "prompt": [{"type": "text", "text": text}]},
                timeout=timeout)
            result = reply.get("result", {})
            turn.stop_reason = str(result.get("stopReason") or "")
            turn.usage = result.get("usage") or {}
        except AcpError as exc:
            turn.error = str(exc)
        finally:
            self._turns.pop(session, None)
        return turn

    def cancel(self, session: str) -> None:
        try:
            self._write({"jsonrpc": "2.0", "method": "session/cancel",
                         "params": {"sessionId": session}})
        except AcpError:
            pass
