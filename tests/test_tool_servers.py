# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Tool servers (MCP): registry rules and the MCP client against a fake server (plain JSON and event-stream answers)."""
import http.server
import json
import threading
import unittest

from dllm import tool_servers as ts


class Mcp(http.server.BaseHTTPRequestHandler):
    sse = False
    seen = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Mcp.seen.append((body.get("method"), self.headers.get("Authorization"), self.headers.get("Mcp-Session-Id")))
        if self.headers.get("Authorization") != "Bearer good":
            self.send_response(401)
            self.end_headers()
            return
        m = body.get("method")
        if "id" not in body:                       # notification
            self.send_response(202)
            self.end_headers()
            return
        res = {"initialize": {"protocolVersion": ts.PROTOCOL, "capabilities": {}},
               "tools/list": {"tools": [{"name": "web_search", "description": "Search the web", "inputSchema": {"type": "object"}}]},
               "tools/call": {"content": [{"type": "text", "text": "result for " + json.dumps((body.get("params") or {}).get("arguments"))}]}}.get(m)
        out = {"jsonrpc": "2.0", "id": body["id"], **({"result": res} if res is not None else {"error": {"code": -32601, "message": "no such method"}})}
        self.send_response(200)
        self.send_header("Mcp-Session-Id", "s1")
        if Mcp.sse:
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(("event: message\ndata: " + json.dumps(out) + "\n\n").encode())
        else:
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(out).encode())


class ToolServers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Mcp)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}/mcp"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def test_registry_rules_and_the_token_is_never_shown(self):
        servers, one = ts.set_server([], {"name": "Search", "url": self.url, "token": "good"})
        self.assertEqual(len(servers), 1)
        self.assertNotIn("token", ts.public(one))
        self.assertTrue(ts.public(one)["has_token"])
        with self.assertRaises(ValueError):
            ts.set_server(servers, {"name": "search", "url": self.url})                # duplicate name
        with self.assertRaises(ValueError):
            ts.set_server(servers, {"name": "x", "url": "ftp://nope"})
        servers, again = ts.set_server(servers, {"id": one["id"], "name": "Search 2", "url": self.url, "enabled": False})
        self.assertEqual((len(servers), again["name"], again["enabled"], again["token"]), (1, "Search 2", False, "good"))   # token kept

    def test_lists_and_calls_tools_with_json_and_event_stream_answers(self):
        for sse in (False, True):
            Mcp.sse = sse
            Mcp.seen.clear()
            s = {"id": "a", "name": "n", "url": self.url, "token": "good"}
            r = ts.test(s)
            self.assertEqual([t["name"] for t in r["tools"]], ["web_search"])
            self.assertEqual([m[0] for m in Mcp.seen], ["initialize", "notifications/initialized", "tools/list"])
            self.assertEqual(Mcp.seen[-1][2], "s1")                                      # the session id is kept
            out = ts.Client(s).start().call_tool("web_search", {"q": "dllm"})
            self.assertFalse(out["is_error"])
            self.assertIn("dllm", out["text"])

    def test_wrong_token_and_unreachable_server_give_clear_errors(self):
        with self.assertRaises(ts.ToolError) as c:
            ts.test({"id": "a", "name": "n", "url": self.url, "token": "bad"})
        self.assertIn("token", str(c.exception))
        with self.assertRaises(ts.ToolError):
            ts.test({"id": "a", "name": "n", "url": "http://127.0.0.1:9/mcp"})


if __name__ == "__main__":
    unittest.main()
