# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Tool servers (MCP): the registry and a small MCP client over HTTP (Streamable HTTP transport, JSON-RPC 2.0).

This is the groundwork for letting the chats use tools (MCP servers, web search...): servers can be registered, enabled
and tested (initialize + tools/list), and `call_tool` is ready for the chat loop that will offer them to the models."""
import http.client
import json
import re
import secrets
import ssl
import urllib.parse

PROTOCOL = "2025-03-26"
MAX_SERVERS = 32
TIMEOUT = 20


class ToolError(Exception):
    pass


def public(s):
    """A server as shown by the API: the token is never returned."""
    return {"id": s["id"], "name": s["name"], "url": s["url"], "enabled": bool(s.get("enabled", True)), "has_token": bool(s.get("token"))}


def check_url(url):
    u = urllib.parse.urlparse(str(url or "").strip())
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("the URL must start with http:// or https://")
    return u.geturl()


def set_server(servers, req):
    """New list of servers after adding or editing one (`id` present = edit). Returns (list, server)."""
    servers = [dict(s) for s in servers or []]
    name = str(req.get("name") or "").strip()[:60]
    if not name:
        raise ValueError("a name is needed")
    url = check_url(req.get("url"))
    sid = req.get("id")
    cur = next((s for s in servers if s["id"] == sid), None) if sid else None
    if sid and not cur:
        raise ValueError("unknown server")
    if not cur and len(servers) >= MAX_SERVERS:
        raise ValueError(f"at most {MAX_SERVERS} servers")
    if any(s["name"].lower() == name.lower() and s is not cur and s["id"] != sid for s in servers):
        raise ValueError("there is already a server with that name")
    if not cur:
        cur = {"id": secrets.token_hex(4)}
        servers.append(cur)
    cur.update(name=name, url=url, enabled=bool(req.get("enabled", True)))
    if "token" in req and req["token"] is not None:
        tok = str(req["token"]).strip()
        if tok:
            cur["token"] = tok
        elif req.get("clear_token"):
            cur.pop("token", None)
    return servers, cur


class Client:
    def __init__(self, server, timeout=TIMEOUT):
        self.server = server
        self.u = urllib.parse.urlparse(server["url"])
        self.timeout = timeout
        self.session = None
        self.n = 0

    def _conn(self):
        port = self.u.port or (443 if self.u.scheme == "https" else 80)
        if self.u.scheme == "https":
            return http.client.HTTPSConnection(self.u.hostname, port, timeout=self.timeout, context=ssl.create_default_context())
        return http.client.HTTPConnection(self.u.hostname, port, timeout=self.timeout)

    def _post(self, body, want_id=None):
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": PROTOCOL}
        if self.server.get("token"):
            h["Authorization"] = "Bearer " + self.server["token"]
        if self.session:
            h["Mcp-Session-Id"] = self.session
        c = self._conn()
        try:
            c.request("POST", (self.u.path or "/") + (("?" + self.u.query) if self.u.query else ""), body=json.dumps(body), headers=h)
            r = c.getresponse()
            raw = r.read(4 << 20)
            if r.getheader("Mcp-Session-Id"):
                self.session = r.getheader("Mcp-Session-Id")
            ctype = (r.getheader("Content-Type") or "").lower()
            status = r.status
        except (OSError, http.client.HTTPException) as e:
            raise ToolError(f"could not reach the server: {e}")
        finally:
            c.close()
        if status in (401, 403):
            raise ToolError("the server refused the connection (check the token)")
        if status >= 400:
            raise ToolError(f"the server answered HTTP {status}")
        if want_id is None or status == 202 or not raw:
            return None
        msgs = []
        if "text/event-stream" in ctype:
            for ev in re.split(rb"\r?\n\r?\n", raw):
                data = b"\n".join(l[5:].strip() for l in ev.splitlines() if l.startswith(b"data:"))
                if data:
                    try:
                        msgs.append(json.loads(data))
                    except ValueError:
                        pass
        else:
            try:
                d = json.loads(raw)
            except ValueError:
                raise ToolError("the server did not answer with JSON-RPC (is that an MCP endpoint?)")
            msgs = d if isinstance(d, list) else [d]
        for m in msgs:
            if isinstance(m, dict) and m.get("id") == want_id:
                if m.get("error"):
                    raise ToolError(str((m["error"] or {}).get("message") or m["error"])[:200])
                return m.get("result")
        raise ToolError("the server gave no answer to the request")

    def rpc(self, method, params=None):
        self.n += 1
        return self._post({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}, want_id=self.n)

    def start(self):
        self.rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "dllm", "version": "1"}})
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return self

    def list_tools(self):
        out, cursor = [], None
        for _ in range(20):
            r = self.rpc("tools/list", {"cursor": cursor} if cursor else {}) or {}
            out += [{"name": t.get("name"), "description": (t.get("description") or "")[:300], "schema": t.get("inputSchema") or {}}
                    for t in r.get("tools") or [] if t.get("name")]
            cursor = r.get("nextCursor")
            if not cursor:
                break
        return out

    def call_tool(self, name, arguments):
        r = self.rpc("tools/call", {"name": name, "arguments": arguments or {}}) or {}
        text = "\n".join(c.get("text", "") for c in r.get("content") or [] if c.get("type") == "text")
        return {"is_error": bool(r.get("isError")), "text": text, "content": r.get("content") or []}


def test(server):
    """Connects, lists the tools. Returns {"ok", "tools": [{name, description}]} or raises ToolError."""
    cl = Client(server).start()
    tools = cl.list_tools()
    return {"ok": True, "tools": [{"name": t["name"], "description": t["description"]} for t in tools]}
