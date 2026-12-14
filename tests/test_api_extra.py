# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""OpenAI Responses API (/v1/responses) and /v1/rerank (0.43.0)."""
import http.client
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
from dllm import oai_responses as R  # noqa: E402
from make_gguf import write_gguf  # noqa: E402
from test_ollama import TPL_TOOLS  # noqa: E402
from test_restore import Cluster, slow  # noqa: E402

GiB = 1 << 30


class Translation(unittest.TestCase):
    def test_text_instructions_and_parameters(self):
        c = R.to_chat({"model": "m", "instructions": "be brief", "input": "hello", "max_output_tokens": 50, "temperature": 0.3,
                       "top_p": 0.9, "store": True})
        self.assertEqual(c["messages"], [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hello"}])
        self.assertEqual((c["max_tokens"], c["temperature"], c["top_p"], c["stream"]), (50, 0.3, 0.9, False))

    def test_message_list_with_image_and_developer(self):
        c = R.to_chat({"model": "m", "input": [
            {"role": "developer", "content": "rules"},
            {"role": "user", "content": [{"type": "input_text", "text": "what do you see?"},
                                         {"type": "input_image", "image_url": "data:image/png;base64,AAAA"}]},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "a cat"}]}]})
        m = c["messages"]
        self.assertEqual((m[0]["role"], m[0]["content"]), ("system", "rules"))
        self.assertEqual(m[1]["content"], [{"type": "text", "text": "what do you see?"},
                                           {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}])
        self.assertEqual((m[2]["role"], m[2]["content"]), ("assistant", "a cat"))

    def test_tools_and_their_result(self):
        c = R.to_chat({"model": "m", "tools": [{"type": "function", "name": "weather", "description": "d",
                                                  "parameters": {"type": "object"}}],
                       "tool_choice": {"type": "function", "name": "weather"},
                       "input": [{"role": "user", "content": "weather?"},
                                 {"type": "function_call", "call_id": "c1", "name": "weather", "arguments": "{\"c\":\"Madrid\"}"},
                                 {"type": "function_call_output", "call_id": "c1", "output": "sunny"}]})
        self.assertEqual(c["tools"], [{"type": "function", "function": {"name": "weather", "description": "d",
                                                                         "parameters": {"type": "object"}}}])
        self.assertEqual(c["tool_choice"], {"type": "function", "function": {"name": "weather"}})
        self.assertEqual(c["messages"][1]["tool_calls"][0]["function"], {"name": "weather", "arguments": "{\"c\":\"Madrid\"}"})
        self.assertEqual(c["messages"][2], {"role": "tool", "tool_call_id": "c1", "content": "sunny"})

    def test_json_format_and_errors(self):
        c = R.to_chat({"model": "m", "input": "x", "text": {"format": {"type": "json_schema", "name": "n",
                                                                       "schema": {"type": "object"}, "strict": True}}})
        self.assertEqual(c["response_format"]["json_schema"]["name"], "n")
        for bad in ({"model": "m"}, {"model": "m", "input": 5}, {"model": "m", "input": "x", "previous_response_id": "r"},
                    {"model": "m", "input": "x", "tools": [{"type": "web_search"}]},
                    {"model": "m", "input": [{"type": "reasoning"}]},
                    {"model": "m", "input": [{"role": "user", "content": [{"type": "input_audio"}]}]}, []):
            with self.assertRaises(R.ResponsesError, msg=bad):
                R.to_chat(bad)

    def test_non_streaming_response(self):
        r = R.from_chat({"model": "m", "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "hello"}}],
                         "usage": {"prompt_tokens": 3, "completion_tokens": 2}}, {"model": "m"})
        self.assertEqual((r["object"], r["status"], r["output_text"]), ("response", "completed", "hello"))
        self.assertEqual(r["output"][0]["content"][0], {"type": "output_text", "text": "hello", "annotations": []})
        self.assertEqual(r["usage"], {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5})
        r = R.from_chat({"choices": [{"finish_reason": "length", "message": {"content": "sho"}}]}, {"model": "m"})
        self.assertEqual((r["status"], r["incomplete_details"]), ("incomplete", {"reason": "max_output_tokens"}))
        r = R.from_chat({"choices": [{"finish_reason": "tool_calls", "message": {"content": None, "tool_calls": [
            {"id": "c9", "type": "function", "function": {"name": "weather", "arguments": "{}"}}]}}]}, {"model": "m"})
        self.assertEqual([o["type"] for o in r["output"]], ["function_call"])
        self.assertEqual((r["output"][0]["call_id"], r["output"][0]["name"]), ("c9", "weather"))

    def test_streaming_chunked_at_any_point(self):
        sse = (b'data: {"choices":[{"delta":{"role":"assistant","content":null}}]}\n\n'
               b'data: {"choices":[{"delta":{"content":"He"}}]}\n\n'
               b'data: {"choices":[{"delta":{"content":"llo"}}]}\n\n'
               b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
               b'data: {"choices":[],"usage":{"prompt_tokens":4,"completion_tokens":2}}\n\n'
               b'data: [DONE]\n\n')
        for step in (1, 7, 64, len(sse)):
            conv, out = R.StreamConverter({"model": "m"}), b""
            for i in range(0, len(sse), step):
                out += conv.feed(sse[i:i + step])
            evs = [l[7:] for l in out.decode().split("\n") if l.startswith("event: ")]
            self.assertEqual(evs[:4], ["response.created", "response.in_progress", "response.output_item.added",
                                       "response.content_part.added"], step)
            self.assertEqual(evs[4:6], ["response.output_text.delta"] * 2)
            self.assertEqual(evs[-4:], ["response.output_text.done", "response.content_part.done",
                                        "response.output_item.done", "response.completed"], step)
            last = json.loads([l[6:] for l in out.decode().split("\n") if l.startswith("data: ")][-1])
            self.assertEqual(last["response"]["output_text"], "Hello")
            self.assertEqual(last["response"]["usage"]["total_tokens"], 6)
            seqs = [json.loads(l[6:])["sequence_number"] for l in out.decode().split("\n") if l.startswith("data: ")]
            self.assertEqual(seqs, list(range(1, len(seqs) + 1)))

    def test_streaming_with_a_tool_call(self):
        conv = R.StreamConverter({"model": "m"})
        out = conv.feed(b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1","function":{"name":"weather","arguments":"{\\"c\\""}}]}}]}\n\n'
                        b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":":1}"}}]},"finish_reason":"tool_calls"}]}\n\n'
                        b'data: [DONE]\n\n').decode()
        self.assertIn("response.function_call_arguments.done", out)
        last = json.loads([l[6:] for l in out.split("\n") if l.startswith("data: ")][-1])["response"]
        fc = [o for o in last["output"] if o["type"] == "function_call"][0]
        self.assertEqual((fc["call_id"], fc["name"], fc["arguments"]), ("c1", "weather", "{\"c\":1}"))


@slow
@unittest.skipIf(os.name == "nt", "uses POSIX process groups and mocks with a shebang")
class ApiExtra(Cluster):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        write_gguf(os.path.join(cls.models, "tools.gguf"), 1 * GiB, chat_template=TPL_TOOLS)
        write_gguf(os.path.join(cls.models, "rank.gguf"), GiB // 4)
        cls.api("POST", "/api/models/settings", {"model": "rank.gguf", "settings": {"reranking": True}})
        for model, slot in (("tools.gguf", 0), ("rank.gguf", "new")):
            st, r = cls.api("POST", "/api/load", {"model": model, "ctx": 2048, "slot": slot})
            assert st == 202, r
            cls.wait(lambda: any(s["model"] == model and s["state"] == "READY" for s in cls.api("GET", "/api/state")[1]["slots"]),
                     60, "load " + model)

    def raw(self, path, body, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.op, timeout=60)
        c.request("POST", path, body=json.dumps(body), headers=dict({"Content-Type": "application/json"}, **(headers or {})))
        r = c.getresponse()
        data = r.read().decode()
        c.close()
        return r.status, data

    def test_1_responses_without_streaming(self):
        st, d = self.raw("/v1/responses", {"model": "tools.gguf", "input": "hello", "instructions": "brief"})
        self.assertEqual(st, 200, d)
        r = json.loads(d)
        self.assertEqual((r["object"], r["status"], r["output_text"]), ("response", "completed", "mock"))
        self.assertEqual(r["output"][0]["content"][0]["text"], "mock")
        self.assertTrue(r["id"].startswith("resp_"))

    def test_2_responses_with_streaming(self):
        st, d = self.raw("/v1/responses", {"model": "tools.gguf", "input": "hello", "stream": True})
        self.assertEqual(st, 200, d)
        evs = [l[7:] for l in d.split("\n") if l.startswith("event: ")]
        self.assertEqual(evs[0], "response.created")
        self.assertEqual(evs[-1], "response.completed")
        deltas = [json.loads(l[6:])["delta"] for l in d.split("\n") if l.startswith("data: ") and "output_text.delta" in l]
        self.assertEqual("".join(deltas), "tok0 tok1 tok2 ")

    def test_3_responses_with_tools(self):
        st, d = self.raw("/v1/responses", {"model": "tools.gguf", "input": "weather?", "tools": [
            {"type": "function", "name": "weather", "parameters": {"type": "object"}}]})
        self.assertEqual(st, 200, d)
        fc = [o for o in json.loads(d)["output"] if o["type"] == "function_call"]
        self.assertEqual((fc[0]["name"], json.loads(fc[0]["arguments"])), ("weather", {"city": "Madrid"}))

    def test_4_responses_rejects_what_is_not_supported(self):
        for body in ({"model": "tools.gguf", "input": "x", "previous_response_id": "resp_1"}, {"model": "tools.gguf"},
                     {"model": "tools.gguf", "input": "x", "tools": [{"type": "web_search"}]}):
            st, d = self.raw("/v1/responses", body)
            self.assertEqual(st, 400, d)
            self.assertIn("error", json.loads(d))
        self.assertEqual(self.raw("/v1/responses", {"model": "rank.gguf", "input": "x"})[0], 400)   # it is not a chat model

    def test_5_rerank(self):
        st, d = self.raw("/v1/rerank", {"model": "rank.gguf", "query": "capital?", "documents": ["a", "b", "c"], "top_n": 2})
        self.assertEqual(st, 200, d)
        r = json.loads(d)
        self.assertEqual([x["index"] for x in r["results"]], [0, 1, 2])
        self.assertIn("--reranking", r["mock"]["argv"])
        self.assertNotIn("--embeddings", r["mock"]["argv"])
        caps = {m["id"]: m["dllm"]["capabilities"] for m in self.api("GET", "/v1/models")[1]["data"]}
        self.assertIn("rerank", caps["rank.gguf"])
        self.assertNotIn("rerank", caps["tools.gguf"])
        self.assertEqual(self.raw("/v1/rerank", {"model": "tools.gguf", "query": "q", "documents": ["a"]})[0], 400)
        self.assertEqual(self.raw("/v1/chat/completions", {"model": "rank.gguf", "messages": []})[0], 400)


if __name__ == "__main__":
    unittest.main()
