"""Streaming client for the gateway's /v1/chat/completions, with tool calls.

Note (measured in M0): the gateway holds a tool-call turn back until the call is complete, so a
turn that ends in a tool call arrives all at once; text turns stream. The UI therefore shows
elapsed time and phase, not streamed arguments.
"""
import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import responses_shim   # noqa: E402  (ui/responses_shim.py: gateway_connection)


SLOW_TPS = 20.0          # prompt tokens a second below which the model counts as slow (Qwen4 here: about 70; Qwen3-Coder-30B: about 4)
# Thinking efforts the agent offers: what Qwen4's chat template knows ("Reasoning effort is set to X." in its system turn; high is the
# template's default). The gateway maps them for the other thinking templates; a model without a thinking mode ignores them.
EFFORTS = ("low", "high", "xhigh")
DEFAULT_EFFORT = "high"
CHARS_PER_TOKEN = 3.5    # for the share of an answer's tokens that went to its reasoning (the gateway counts only the total)


class GatewayError(Exception):
    pass


class Cancelled(Exception):
    pass


class GatewayClient:
    def __init__(self, backend, key=""):
        self.backend = backend          # a parsed URL, like ui/server.py's Handler.backend
        self.key = key
        self._conn = None
        self._sock = None               # captured before getresponse(): http.client drops conn.sock for a streamed reply
        self._lock = threading.Lock()
        self.model_id = None
        self.context_length = None
        self.tool_support = None        # native | content | protocol | none, from toolcalls.probe(); for model `tool_support_model`
        self.tool_support_model = None
        self.prefill_tps = None         # prompt tokens a second, measured by speed.measure() for model `speed_model`
        self.speed_model = None
        self.decode = {}                # measured on real answers of the current model: see note_speed()

    def remote(self):
        """the model is on another machine (the backend is not this one's loopback): prompts, and the text of files the agent reads, leave this computer"""
        host = (getattr(self.backend, "hostname", None) or "").lower()
        return bool(host) and host not in ("127.0.0.1", "localhost", "::1")

    def _headers(self):
        h = {"Content-Type": "application/json"}
        if self.key:
            h["Authorization"] = "Bearer " + self.key
        if self.remote():
            h["ngrok-skip-browser-warning"] = "1"       # a tunnel's page for browsers is not for this program talking to it
        return h

    def reset(self):
        """the model behind the gateway changed: forget what was learned about the old one"""
        self.model_id = self.context_length = self.tool_support = self.tool_support_model = None
        self.prefill_tps = self.speed_model = None
        self.decode = {}

    def note_speed(self, reply, thinking, effort):
        """remember what a real answer measured, per model: decode tokens a second (a running average) and, per effort, how many
        tokens a step spent thinking. Reset when the model changes."""
        if self.decode.get("model") != self.model_id:
            self.decode = {"model": self.model_id, "tps": None, "n": 0, "last_tps": None, "effort": {}}
        tps = reply.get("decode_tps")
        if tps:
            d = self.decode
            d["n"] += 1
            d["last_tps"] = round(tps, 1)
            d["tps"] = round(tps if d["tps"] is None else d["tps"] + (tps - d["tps"]) / min(d["n"], 10), 1)
        key = effort if thinking else "off"
        completion = (reply.get("usage") or {}).get("completion_tokens") or 0
        rc, cc = reply.get("reasoning_chars") or 0, reply.get("content_chars") or 0
        think_tokens = round(completion * rc / (rc + cc)) if completion and rc + cc else round(rc / CHARS_PER_TOKEN)
        e = self.decode["effort"].setdefault(key, {"steps": 0, "think_tokens": 0})
        e["steps"] += 1
        e["think_tokens"] += think_tokens

    def speed_view(self):
        """what the page shows next to the effort picker"""
        d = self.decode if self.decode.get("model") == self.model_id else {}
        per = {k: {"steps": v["steps"], "think_tokens_per_step": round(v["think_tokens"] / v["steps"]) if v["steps"] else None}
               for k, v in (d.get("effort") or {}).items()}
        return {"decode_tps": d.get("tps"), "last_decode_tps": d.get("last_tps"), "effort": per}

    def is_slow(self):
        """True for a model that reads prompts slowly (so the agent keeps its prompts and tool outputs short)"""
        forced = os.environ.get("COLI_AGENT_SLOW")
        if forced in ("0", "1"):
            return forced == "1"
        return self.prefill_tps is not None and self.speed_model == self.model_id and self.prefill_tps < SLOW_TPS

    def probe_model(self, timeout=15):
        """the loaded model's id and context length (GET /v1/models)"""
        conn = responses_shim.gateway_connection(self.backend, timeout=timeout)
        try:
            conn.request("GET", "/v1/models", headers=self._headers())
            resp = conn.getresponse()
            if resp.status != 200:
                raise GatewayError("the model server answered HTTP %d for /v1/models" % resp.status)
            data = json.loads(resp.read())["data"][0]
        except (OSError, ValueError, KeyError, IndexError) as e:
            raise GatewayError("cannot reach the model server: %s" % e) from e
        finally:
            conn.close()
        self.model_id, self.context_length = data.get("id"), data.get("context_length")
        return self.model_id, self.context_length

    def abort(self):
        """close the running request (Stop): the gateway notices and frees its queue"""
        with self._lock:
            conn, sock = self._conn, self._sock
        if sock is not None:
            try:
                sock.shutdown(2)
            except OSError:
                pass
        if conn is not None:
            conn.close()

    def chat(self, messages, tools, cancel, on_delta=None, max_tokens=3000, temperature=0.2, thinking=False, effort=None):
        """one assistant turn: {"content", "reasoning", "tool_calls": [{"id","name","arguments"}], "usage", "finish",
        "decode_tps", "reasoning_chars", "content_chars"}. `thinking`: let the model reason first, at `effort` (low | high | xhigh)."""
        if not self.model_id:
            self.probe_model()
        body = {"model": self.model_id, "messages": messages, "stream": True, "max_tokens": max_tokens,
                "temperature": temperature, "stream_options": {"include_usage": True},
                "chat_template_kwargs": {"enable_thinking": bool(thinking)}}
        if thinking:
            body["reasoning_effort"] = effort if effort in EFFORTS else DEFAULT_EFFORT
            body["max_tokens"] = max(max_tokens, 8000)       # the reasoning comes out of the same budget as the answer
        if tools:
            body["tools"] = tools
        first = last = None
        conn = responses_shim.gateway_connection(self.backend, timeout=1800)
        with self._lock:
            self._conn = conn
        content, reasoning, calls, usage, finish = [], [], {}, {}, None
        try:
            if cancel.is_set():
                raise Cancelled()
            conn.request("POST", "/v1/chat/completions", json.dumps(body), self._headers())
            with self._lock:
                self._sock = conn.sock
            resp = conn.getresponse()
            if resp.status != 200:
                raise GatewayError("the model server answered HTTP %d: %s" % (
                    resp.status, resp.read(300).decode("utf-8", "replace")))
            for raw in resp:
                if cancel.is_set():
                    raise Cancelled()
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue                      # ": ka" keepalives and blank lines
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                chunk = json.loads(data)
                if "error" in chunk:
                    raise GatewayError("the model server reported: %s" % json.dumps(chunk["error"])[:300])
                if chunk.get("usage"):
                    usage = chunk["usage"]
                for choice in chunk.get("choices", []):
                    delta = choice.get("delta", {})
                    if delta.get("content") or delta.get("reasoning_content") or delta.get("tool_calls"):
                        last = time.monotonic()
                        first = first or last
                    if delta.get("content"):
                        content.append(delta["content"])
                        if on_delta:
                            on_delta("text", delta["content"])
                    if delta.get("reasoning_content"):
                        reasoning.append(delta["reasoning_content"])
                        if on_delta:
                            on_delta("thinking", delta["reasoning_content"])
                    for tc in delta.get("tool_calls") or []:
                        entry = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "arguments": ""})
                        entry["id"] = tc.get("id") or entry["id"]
                        fn = tc.get("function", {})
                        entry["name"] += fn.get("name") or ""
                        entry["arguments"] += fn.get("arguments") or ""
                    finish = choice.get("finish_reason") or finish
        except (OSError, ValueError, AttributeError) as e:
            if cancel.is_set():
                raise Cancelled() from e
            raise GatewayError("the connection to the model server failed: %s" % e) from e
        finally:
            with self._lock:
                self._conn = self._sock = None
            conn.close()
        if cancel.is_set():
            raise Cancelled()
        out = []
        for i, idx in enumerate(sorted(calls)):
            c = calls[idx]
            out.append({"id": c["id"] or "call_%d" % i, "name": c["name"], "arguments": c["arguments"] or "{}"})
        completion = (usage or {}).get("completion_tokens") or 0
        # decode speed: the tokens after the first over the time between the first and the last. A turn that ends in a tool call
        # arrives in one piece (the gateway holds it back), so it measures nothing unless reasoning or text streamed before it.
        decode_tps = (completion - 1) / (last - first) if first and last and last - first > 0.2 and completion > 4 else None
        text = "".join(content)
        return {"content": text, "reasoning": "".join(reasoning), "tool_calls": out,
                "usage": usage, "finish": finish, "decode_tps": decode_tps,
                "reasoning_chars": sum(len(r) for r in reasoning), "content_chars": len(text) + sum(len(c["arguments"]) for c in out)}
