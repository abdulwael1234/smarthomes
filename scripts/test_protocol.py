#!/usr/bin/env python3
"""Prove the MCP server really speaks the protocol over stdio.

The self-test in mcp_server.py calls the tool functions directly. This test
launches the server as a separate process, exactly as an agent would, and
talks raw JSON-RPC down its stdin. If this passes, any MCP client can use it.

Run: python scripts/test_protocol.py
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "mcp_server.py")

if hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8",
                                 errors="replace", line_buffering=True)


class Server:
    def __init__(self):
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        self.proc = subprocess.Popen(
            [sys.executable, SERVER],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=env, text=True, encoding="utf-8",
            bufsize=1)
        self.next_id = 0

    def send(self, method, params=None, notify=False):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not notify:
            self.next_id += 1
            msg["id"] = self.next_id
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        if notify:
            return None
        while True:
            line = self.proc.stdout.readline()
            if not line:
                err = self.proc.stderr.read()
                raise RuntimeError("server closed the connection. stderr:\n"
                                   + err)
            line = line.strip()
            if not line:
                continue
            reply = json.loads(line)
            if reply.get("id") == msg["id"]:
                return reply

    def call_tool(self, name, arguments=None):
        reply = self.send("tools/call", {"name": name,
                                         "arguments": arguments or {}})
        if "error" in reply:
            return {"status": "protocol_error", "message": reply["error"]}
        result = reply.get("result", {})
        if result.get("structuredContent"):
            return result["structuredContent"]
        for block in result.get("content", []):
            if block.get("type") == "text":
                try:
                    return json.loads(block["text"])
                except (ValueError, KeyError):
                    return {"status": "text", "message": block.get("text", "")}
        return result

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=10)
        except Exception:
            self.proc.kill()


def main():
    failures = []
    created = []
    srv = Server()
    try:
        init = srv.send("initialize", {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "protocol-test", "version": "1.0"}})
        if "result" not in init:
            print("initialize failed:", json.dumps(init)[:400])
            return 1
        info = init["result"].get("serverInfo", {})
        print("Connected to '%s' v%s, protocol %s"
              % (info.get("name"), info.get("version"),
                 init["result"].get("protocolVersion")))
        srv.send("notifications/initialized", notify=True)

        listed = srv.send("tools/list")
        tools = listed.get("result", {}).get("tools", [])
        print("Server advertises %d tools:" % len(tools))
        for t in tools:
            required = t.get("inputSchema", {}).get("required", [])
            print("  %-20s required: %s"
                  % (t["name"], ", ".join(required) if required else "-"))
        if len(tools) < 21:
            failures.append("expected 21 tools, got %d" % len(tools))
        for t in tools:
            if not t.get("description"):
                failures.append("tool %s has no description" % t["name"])

        print()
        print("Calling tools over the wire:")

        def call(label, name, args=None, expect="ok"):
            out = srv.call_tool(name, args)
            status = out.get("status", "?")
            ok = status == expect
            print("  %-4s %-34s %-18s %s"
                  % ("ok" if ok else "FAIL", label, status,
                     str(out.get("message", ""))[:60]))
            if not ok:
                failures.append("%s returned '%s', expected '%s': %s"
                                % (label, status, expect,
                                   str(out.get("message"))[:200]))
            return out

        call("db_overview", "db_overview")

        r = call("add_supplier (Arabic)", "add_supplier",
                 {"name": "مؤسسة "
                          "النور",
                  "type": "wholesaler", "city": "Giza",
                  "phone": "01055667788"})
        if r.get("status") == "ok":
            created.append(("suppliers", r["record"]["supplier_id"]))

        call("add_supplier (dup caught)", "add_supplier",
             {"name": "Nour Establishment"}, expect="possible_duplicate")
        call("find_supplier (Latin typo)", "find_supplier",
             {"query": "moassaset el noor"})
        call("find_supplier (by phone)", "find_supplier",
             {"query": "+2010 5566 7788"})

        r = call("add_product", "add_product",
                 {"name": "Zigbee Motion Sensor", "brand": "Sonoff",
                  "category": "sensors", "protocol": "zigbee"})
        if r.get("status") == "ok":
            created.append(("products", r["record"]["product_id"]))

        call("find_product (word order)", "find_product",
             {"query": "sensor motion zigbe"})

        r = call("add_price", "add_price",
                 {"supplier": "el nour", "product": "motion sensor",
                  "price": 320, "source": "phone_call", "in_stock": "yes"})
        if r.get("status") == "ok":
            created.append(("prices", r["record"]["price_id"]))

        call("add_price (bad enum)", "add_price",
             {"supplier": "el nour", "product": "motion sensor",
              "price": 1, "source": "carrier_pigeon"}, expect="error")
        call("best_price", "best_price", {"product": "motion sensor"})
        call("item_history", "item_history", {"product": "motion sensor"})
        call("supplier_history", "supplier_history", {"supplier": "el nour"})
        call("search_everything", "search_everything", {"query": "nour"})
        call("run_query", "run_query",
             {"sql": "select supplier, price from offers order by price"})
        call("run_query (blocked)", "run_query",
             {"sql": "drop table prices"}, expect="error")
        call("list_followups", "list_followups")

        # An unknown tool must come back as a reported error, not a crash.
        # The SDK answers with an error result rather than a JSON-RPC error,
        # so accept either shape.
        out = srv.call_tool("no_such_tool", {})
        text = str(out.get("message", "")) + str(out.get("status", ""))
        unknown_ok = "unknown tool" in text.lower() or "not found" in text.lower()
        print("  %-4s %-34s %-18s %s"
              % ("ok" if unknown_ok else "FAIL", "unknown tool rejected",
                 out.get("status", "?"), text[:60]))
        if not unknown_ok:
            failures.append("calling a missing tool gave: %s" % text[:200])

        print()
        print("Cleaning up %d test record(s)" % len(created))
        for table, rid in reversed(created):
            out = srv.call_tool("remove_record",
                                {"table": table, "record_id": rid,
                                 "reason": "protocol test", "force": True})
            if out.get("status") != "ok":
                failures.append("cleanup %s %s: %s"
                                % (table, rid, out.get("message")))
        left = srv.call_tool("db_overview").get("total_records")
        print("  records left: %s" % left)
        if left:
            failures.append("%s record(s) left behind" % left)
    finally:
        srv.close()

    print()
    if failures:
        print("%d FAILURE(S):" % len(failures))
        for f in failures:
            print("  -", f)
        return 1
    print("Protocol test passed: the server handshakes, lists its tools, and "
          "answers tool calls over stdio.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
