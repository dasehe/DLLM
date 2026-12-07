# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""API «Responses» de OpenAI (`POST /v1/responses`) sobre el chat de llama-server (0.43.0).

Sin estado: no hay `previous_response_id` ni almacenamiento (`store` se ignora); cada petición lleva su conversación
completa en `input`. Se traducen texto, imágenes (`input_image`), instrucciones, herramientas de tipo función y su
resultado, y el streaming (eventos `response.*`). Solo biblioteca estándar."""
import json
import time
import uuid


class ResponsesError(ValueError):
    pass


def _rid(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:24]}"


def _text_of(content):
    if isinstance(content, str):
        return content
    return "".join(p.get("text", "") for p in content or [] if isinstance(p, dict)
                   and p.get("type") in ("input_text", "output_text", "text"))


def _chat_content(content):
    """Contenido de un mensaje de Responses → contenido de un mensaje de chat (texto o partes con imágenes)."""
    if isinstance(content, str):
        return content
    parts = []
    for p in content or []:
        if not isinstance(p, dict):
            continue
        t = p.get("type")
        if t in ("input_text", "output_text", "text"):
            parts.append({"type": "text", "text": p.get("text", "")})
        elif t == "input_image":
            url = p.get("image_url")
            url = url.get("url") if isinstance(url, dict) else url
            if not url:
                raise ResponsesError("input_image necesita image_url (una URL o un data: base64)")
            parts.append({"type": "image_url", "image_url": {"url": url}})
        else:
            raise ResponsesError(f"tipo de contenido no admitido: {t}")
    if all(p["type"] == "text" for p in parts):
        return "".join(p["text"] for p in parts)
    return parts


def to_chat(req):
    """Petición de Responses → petición de /v1/chat/completions."""
    if not isinstance(req, dict):
        raise ResponsesError("el cuerpo debe ser un objeto JSON")
    if req.get("previous_response_id"):
        raise ResponsesError("previous_response_id no está admitido: DLLM no guarda respuestas; envía la conversación "
                             "completa en input")
    msgs = []
    if req.get("instructions"):
        msgs.append({"role": "system", "content": str(req["instructions"])})
    inp = req.get("input")
    if isinstance(inp, str):
        msgs.append({"role": "user", "content": inp})
    elif isinstance(inp, list):
        for it in inp:
            if isinstance(it, str):
                msgs.append({"role": "user", "content": it})
                continue
            if not isinstance(it, dict):
                raise ResponsesError("cada elemento de input debe ser un texto o un objeto")
            t = it.get("type") or ("message" if it.get("role") else None)
            if t == "message":
                role = it.get("role", "user")
                msgs.append({"role": "system" if role == "developer" else role,
                             "content": _chat_content(it.get("content"))})
            elif t == "function_call":
                call = {"id": it.get("call_id") or _rid("call"), "type": "function",
                        "function": {"name": it.get("name", ""), "arguments": it.get("arguments") or "{}"}}
                if msgs and msgs[-1].get("role") == "assistant" and msgs[-1].get("tool_calls") is not None:
                    msgs[-1]["tool_calls"].append(call)
                else:
                    msgs.append({"role": "assistant", "content": None, "tool_calls": [call]})
            elif t == "function_call_output":
                msgs.append({"role": "tool", "tool_call_id": it.get("call_id", ""), "content": str(it.get("output", ""))})
            else:
                raise ResponsesError(f"elemento de input no admitido: {t}")
    else:
        raise ResponsesError("falta input (un texto o una lista de mensajes)")
    out = {"model": req.get("model"), "messages": msgs, "stream": bool(req.get("stream"))}
    for src, dst in (("max_output_tokens", "max_tokens"), ("temperature", "temperature"), ("top_p", "top_p"),
                     ("seed", "seed"), ("parallel_tool_calls", "parallel_tool_calls")):
        if req.get(src) is not None:
            out[dst] = req[src]
    tools = []
    for t in req.get("tools") or []:
        if not isinstance(t, dict) or t.get("type") != "function":
            raise ResponsesError("solo se admiten herramientas de tipo function")
        tools.append({"type": "function", "function": {k: t[k] for k in ("name", "description", "parameters") if k in t}})
    if tools:
        out["tools"] = tools
        tc = req.get("tool_choice")
        if isinstance(tc, dict) and tc.get("type") == "function":
            out["tool_choice"] = {"type": "function", "function": {"name": tc.get("name")}}
        elif tc is not None:
            out["tool_choice"] = tc
    fmt = (req.get("text") or {}).get("format") if isinstance(req.get("text"), dict) else None
    if isinstance(fmt, dict) and fmt.get("type") == "json_schema":
        out["response_format"] = {"type": "json_schema", "json_schema": {
            "name": fmt.get("name", "respuesta"), "schema": fmt.get("schema") or {}, "strict": bool(fmt.get("strict"))}}
    elif isinstance(fmt, dict) and fmt.get("type") == "json_object":
        out["response_format"] = {"type": "json_object"}
    if out["stream"]:
        out["stream_options"] = {"include_usage": True}
    return out


def _usage(u):
    u = u or {}
    i, o = int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
    return {"input_tokens": i, "output_tokens": o, "total_tokens": i + o}


def _calls_items(tool_calls):
    return [{"type": "function_call", "id": _rid("fc"), "call_id": tc.get("id") or _rid("call"), "status": "completed",
             "name": (tc.get("function") or {}).get("name", ""), "arguments": (tc.get("function") or {}).get("arguments") or "{}"}
            for tc in tool_calls or []]


def _final(resp_id, req, created, text, tool_calls, usage, status="completed", msg_id=None, with_msg=None):
    output = []
    if with_msg if with_msg is not None else (text or not tool_calls):
        output.append({"type": "message", "id": msg_id or _rid("msg"), "status": "completed", "role": "assistant",
                       "content": [{"type": "output_text", "text": text, "annotations": []}]})
    output += _calls_items(tool_calls)
    return {"id": resp_id, "object": "response", "created_at": created, "status": status, "model": req.get("model"),
            "output": output, "output_text": text, "usage": _usage(usage), "error": None,
            "instructions": req.get("instructions"), "temperature": req.get("temperature"),
            "max_output_tokens": req.get("max_output_tokens"), "parallel_tool_calls": req.get("parallel_tool_calls", True),
            "tools": req.get("tools") or [], "tool_choice": req.get("tool_choice", "auto"), "store": False}


def from_chat(chat, req):
    """Respuesta (no streaming) de /v1/chat/completions → respuesta de Responses."""
    ch = (chat.get("choices") or [{}])[0]
    msg = ch.get("message") or {}
    status = "incomplete" if ch.get("finish_reason") == "length" else "completed"
    r = _final(_rid("resp"), dict(req, model=chat.get("model") or req.get("model")), int(time.time()),
               msg.get("content") or "", msg.get("tool_calls"), chat.get("usage"), status)
    if status == "incomplete":
        r["incomplete_details"] = {"reason": "max_output_tokens"}
    return r


class StreamConverter:
    """Convierte el SSE de chat/completions en eventos de Responses. `feed(bytes)` devuelve bytes SSE ya traducidos."""

    def __init__(self, req):
        self.req, self.buf = req, b""
        self.id, self.msg_id, self.created = _rid("resp"), _rid("msg"), int(time.time())
        self.text, self.calls, self.usage, self.started, self.seq = "", {}, None, False, 0
        self.finish = None
        self.done = False

    def _ev(self, name, data):
        self.seq += 1
        data = dict(data, type=name, sequence_number=self.seq)
        return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()

    def _resp(self, status):
        r = _final(self.id, self.req, self.created, self.text, [], self.usage, status, self.msg_id, with_msg=True)
        if status == "in_progress":
            r["output"], r["usage"], r["output_text"] = [], None, ""
        return r

    def _start(self):
        self.started = True
        item = {"type": "message", "id": self.msg_id, "status": "in_progress", "role": "assistant", "content": []}
        return (self._ev("response.created", {"response": self._resp("in_progress")})
                + self._ev("response.in_progress", {"response": self._resp("in_progress")})
                + self._ev("response.output_item.added", {"output_index": 0, "item": item})
                + self._ev("response.content_part.added", {"item_id": self.msg_id, "output_index": 0, "content_index": 0,
                                                            "part": {"type": "output_text", "text": "", "annotations": []}}))

    def feed(self, data):
        out = b""
        self.buf += data
        while b"\n\n" in self.buf:
            block, self.buf = self.buf.split(b"\n\n", 1)
            for line in block.split(b"\n"):
                if not line.startswith(b"data:"):
                    continue
                payload = line[5:].strip()
                if payload == b"[DONE]":
                    out += self.finish_events()
                    continue
                try:
                    j = json.loads(payload)
                except ValueError:
                    continue
                if j.get("error"):
                    out += self._ev("error", {"code": str((j["error"] or {}).get("code") or "error"),
                                              "message": str((j["error"] or {}).get("message") or j["error"])})
                    self.done = True
                    continue
                if not self.started:
                    out += self._start()
                if j.get("usage"):
                    self.usage = j["usage"]
                for ch in j.get("choices") or []:
                    d = ch.get("delta") or {}
                    if d.get("content"):
                        self.text += d["content"]
                        out += self._ev("response.output_text.delta", {"item_id": self.msg_id, "output_index": 0,
                                                                         "content_index": 0, "delta": d["content"]})
                    for tc in d.get("tool_calls") or []:
                        c = self.calls.setdefault(tc.get("index", 0), {"id": tc.get("id"), "function": {"name": "", "arguments": ""}})
                        c["id"] = c["id"] or tc.get("id")
                        f = tc.get("function") or {}
                        c["function"]["name"] += f.get("name") or ""
                        c["function"]["arguments"] += f.get("arguments") or ""
                    if ch.get("finish_reason"):
                        self.finish = ch["finish_reason"]
        return out

    def finish_events(self):
        if self.done:
            return b""
        self.done = True
        out = b"" if self.started else self._start()
        calls = [self.calls[i] for i in sorted(self.calls)]
        status = "incomplete" if self.finish == "length" else "completed"
        msg_item = {"type": "message", "id": self.msg_id, "status": "completed", "role": "assistant",
                    "content": [{"type": "output_text", "text": self.text, "annotations": []}]}
        out += self._ev("response.output_text.done", {"item_id": self.msg_id, "output_index": 0, "content_index": 0,
                                                       "text": self.text})
        out += self._ev("response.content_part.done", {"item_id": self.msg_id, "output_index": 0, "content_index": 0,
                                                        "part": msg_item["content"][0]})
        out += self._ev("response.output_item.done", {"output_index": 0, "item": msg_item})
        items = [msg_item]
        for n, fc in enumerate(_calls_items(calls), 1):
            out += self._ev("response.output_item.added", {"output_index": n, "item": dict(fc, status="in_progress", arguments="")})
            out += self._ev("response.function_call_arguments.done", {"item_id": fc["id"], "output_index": n,
                                                                       "arguments": fc["arguments"]})
            out += self._ev("response.output_item.done", {"output_index": n, "item": fc})
            items.append(fc)
        final = _final(self.id, self.req, self.created, self.text, calls, self.usage, status, self.msg_id, with_msg=True)
        out += self._ev("response.completed" if status == "completed" else "response.incomplete", {"response": final})
        return out
