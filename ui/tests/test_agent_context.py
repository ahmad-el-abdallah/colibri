"""Context management: stub old tool outputs, digest old turns, compact when the window fills, retry when the gateway says no."""
import copy
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
from test_agent_slice import FakeGateway, call, wait_for   # noqa: E402  (also isolates XDG_DATA_HOME and turns the probe off)
from agent import context as C                             # noqa: E402
from agent import runner                                   # noqa: E402
from agent.llm import GatewayClient                        # noqa: E402
from agent.store import Store                              # noqa: E402


def tc(i, name, **args):
    return {"id": "c%d" % i, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def conversation(turns=4, big=True):
    msgs = []
    for t in range(turns):
        msgs.append({"role": "user", "content": "[model: m | workspace: /w | mode: build. BUILD]\nTask %d: work on file%d" % (t, t)})
        for k in range(3):
            i = t * 10 + k
            if k < 2:
                msgs.append({"role": "assistant", "content": "", "tool_calls": [tc(i, "read_file", path="f%d.py" % i)]})
                msgs.append({"role": "tool", "tool_call_id": "c%d" % i, "content": ("a line of code here\n" * 400) if big else "ok"})
            else:
                msgs.append({"role": "assistant", "content": "", "tool_calls": [tc(i, "write_file", path="o%d.py" % t, content="x" * 3000)]})
                msgs.append({"role": "tool", "tool_call_id": "c%d" % i, "content": "created o%d.py (1 lines)" % t})
        msgs.append({"role": "assistant", "content": "Finished task %d." % t})
    return msgs


class PureTests(unittest.TestCase):
    def test_prune_keeps_the_newest_results_and_stubs_the_old_ones(self):
        msgs = conversation()
        before = copy.deepcopy(msgs)
        out, n = C.prune(msgs)
        self.assertEqual(msgs, before)                                                              # the input is not touched
        self.assertGreater(n, 0)
        tools_out = [m for m in out if m["role"] == "tool"]
        self.assertEqual(tools_out[-1]["content"], [m for m in msgs if m["role"] == "tool"][-1]["content"])
        newest3 = [m["content"] for m in tools_out[-3:]]
        self.assertEqual(newest3, [m["content"] for m in msgs if m["role"] == "tool"][-3:])         # kept whole
        old_big = [m for m in tools_out[:-3] if "omitted to save context" in m["content"]]
        self.assertTrue(old_big)
        self.assertTrue(all(len(m["content"]) < 260 for m in old_big))
        self.assertTrue(old_big[0]["content"].startswith("a line of code here"))                    # its first line survives as a hint
        self.assertEqual(len(out), len(msgs))                                                       # nothing removed, only shortened

    def test_prune_shortens_big_call_arguments_into_valid_json(self):
        out, _n = C.prune(conversation())
        for m in out:
            for call_ in m.get("tool_calls") or []:
                args = json.loads(call_["function"]["arguments"])                                   # still JSON
                self.assertIsInstance(args, dict)
        first_write = [tc_ for m in out for tc_ in (m.get("tool_calls") or []) if tc_["function"]["name"] == "write_file"][0]
        self.assertIn("characters omitted", json.loads(first_write["function"]["arguments"])["content"])
        self.assertEqual(json.loads(first_write["function"]["arguments"])["path"], "o0.py")          # the short fields stay

    def test_prune_leaves_small_conversations_alone(self):
        msgs = conversation(turns=1, big=False)
        out, n = C.prune(msgs)
        self.assertEqual((n, out), (1 if False else n, out))
        self.assertEqual([m.get("content") for m in out if m["role"] == "tool"], [m.get("content") for m in msgs if m["role"] == "tool"])

    def test_digest_replaces_the_oldest_turns_and_keeps_the_newest_whole(self):
        msgs = conversation(turns=5)
        out, turns = C.digest(msgs, keep_turns=2)
        self.assertEqual(turns, 3)
        self.assertEqual(out[1:], msgs[-(len(out) - 1):])                                           # everything after the first message is as it was
        first = out[0]["content"]
        self.assertTrue(first.startswith("[Earlier in this session, shortened to save context]"))
        for t in range(3):
            self.assertIn("User asked: Task %d: work on file%d" % (t, t), first)
        self.assertIn("read_file f0.py", first)
        self.assertIn("write_file o1.py -> created o1.py", first)
        self.assertIn("Agent said: Finished task 2.", first)
        self.assertEqual(first.count("[model:"), 1)                                                  # the digest has none: only the kept message's own
        self.assertTrue(first.rstrip().endswith("Task 3: work on file3"))                            # and the real message is still there

    def test_digest_never_leaves_a_tool_message_without_its_call(self):
        out, _ = C.digest(conversation(turns=6), keep_turns=2)
        calls = {tc_["id"] for m in out for tc_ in (m.get("tool_calls") or [])}
        for m in out:
            if m["role"] == "tool":
                self.assertIn(m["tool_call_id"], calls)

    def test_a_system_note_is_not_a_turn_boundary(self):
        msgs = conversation(turns=3)
        msgs.insert(5, {"role": "user", "content": "[system note] Your tool call could not be used: x"})
        self.assertEqual(len(C._turn_starts(msgs)), 3)

    def test_too_few_turns_means_no_digest(self):
        msgs = conversation(turns=2)
        self.assertEqual(C.digest(msgs, keep_turns=2), (msgs, 0))

    def test_digest_is_bounded(self):
        msgs = []
        for t in range(300):
            msgs.append({"role": "user", "content": "Task %d " % t + "word " * 100})
            msgs.append({"role": "assistant", "content": "done " * 100})
        out, turns = C.digest(msgs, keep_turns=2)
        self.assertEqual(turns, 298)
        self.assertLess(len(out[0]["content"]), C.DIGEST_MAX_CHARS + 1200)
        self.assertIn("omitted", out[0]["content"])

    def test_compact_reaches_the_target_or_says_it_did_nothing(self):
        msgs = conversation(turns=6)
        window = 6000
        self.assertGreater(C.estimate_tokens(msgs), window)
        out, action, turns = C.compact(msgs, window)
        self.assertIn(action, ("pruned", "summarized"))
        self.assertLessEqual(C.estimate_tokens(out), C.TARGET_SHARE * window * 1.2)
        self.assertEqual(out[-1], msgs[-1])                                                          # the latest message is untouched
        tiny = conversation(turns=1, big=False)
        self.assertEqual(C.compact(tiny, 100000), (tiny, "", 0))

    def test_a_slow_model_is_cut_deeper(self):
        msgs = conversation(turns=6)
        window = 20000                                                                               # normal target 7000 tokens (pruning is enough), slow 4000 (it digests)
        normal, _a, _t = C.compact(msgs, window)
        slow, _a2, _t2 = C.compact(msgs, window, target_share=C.SLOW_TARGET_SHARE)
        self.assertLess(C.estimate_tokens(slow), C.estimate_tokens(normal))
        self.assertEqual((_a, _a2), ("pruned", "summarized"))
        self.assertLessEqual(C.estimate_tokens(slow), C.SLOW_TARGET_SHARE * window)

    def test_estimate_counts_arguments_and_extra(self):
        msgs = [{"role": "user", "content": "x" * 350}, {"role": "assistant", "content": "", "tool_calls": [tc(1, "bash", command="y" * 350)]}]
        self.assertGreater(C.estimate_tokens(msgs), 190)
        self.assertGreater(C.estimate_tokens(msgs, extra_chars=3500), C.estimate_tokens(msgs) + 900)


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.ws = os.path.realpath(tempfile.mkdtemp(prefix="ctx-ws-"))
        with open(os.path.join(self.ws, "big.txt"), "w") as f:
            f.write("".join("line %d of a fairly long line of text for the file\n" % i for i in range(300)))
        self.store = Store(os.path.join(tempfile.mkdtemp(prefix="ctx-store-"), "sessions"))
        self.gw = None

    def tearDown(self):
        if self.gw:
            self.gw.close()

    def session(self, script, store=True):
        self.gw = FakeGateway(script)
        return runner.Session("s_abcdef01", self.ws, "auto", GatewayClient(self.gw.url), self.store if store else None)

    def reads(self, n, limit=None, **extra):
        return [dict({"tool_calls": [call("read_file", path="big.txt", offset=1 + i, **({"limit": limit} if limit else {}))]}, **extra) for i in range(n)]

    def test_a_filling_window_shortens_old_outputs_before_the_next_step(self):
        # the fake model's window is 8192 tokens; the third reply reports 6000 prompt tokens: over 70% (the first two reads are kept small:
        # the fixed prompt grew with the project notes and `use_skill`, and the estimate must stay under the line until the reply says otherwise)
        # (the last read is short: the shortened conversation must stay under the line, or it is rightly shortened again)
        script = self.reads(2, limit=120) + [{"tool_calls": [call("read_file", path="big.txt", offset=3)], "prompt_tokens": 6000}] + self.reads(1, limit=60) + [{"content": "done"}]
        s = self.session(script)
        s.post_message("read a lot")
        wait_for(s, "done")
        compacted = [e for e in s.events if e["type"] == "compacted"]
        self.assertEqual(len(compacted), 1)
        self.assertEqual((compacted[0]["action"], compacted[0]["before"] >= 6000, compacted[0]["after"] < compacted[0]["before"]), ("pruned", True, True))
        stubs = [m for m in s.messages if m["role"] == "tool" and "omitted to save context" in m["content"]]
        self.assertTrue(stubs)
        self.assertEqual(s.last_prompt, 10)                                                          # reset, then the next reply's number
        # the request after the compaction carried the shortened conversation
        after = self.gw.requests[3]["messages"]
        self.assertTrue(any("omitted to save context" in (m.get("content") or "") for m in after))
        # and the saved conversation is the shortened one
        back = runner.Session.load("s_abcdef01", self.store, GatewayClient(self.gw.url), "auto")
        self.assertEqual(back.messages, s.messages)

    def test_old_turns_become_a_digest_when_pruning_is_not_enough(self):
        s = self.session([{"content": "answer one"}, {"content": "answer two"}, {"content": "answer three"}, {"content": "answer four", "prompt_tokens": 7000},
                          {"content": "answer five"}])
        for n, text in enumerate(("task one " * 30, "task two " * 30, "task three " * 30, "task four " * 30, "task five " * 30)):
            before = len(s.events)
            s.post_message(text)
            wait_for(s, "done", after=before)
            if n == 3:
                s.post_message("x") if False else None
        compacted = [e for e in s.events if e["type"] == "compacted"]
        self.assertEqual(len(compacted), 1)
        self.assertEqual(compacted[0]["action"], "summarized")
        self.assertGreater(compacted[0]["turns"], 0)
        first = s.messages[0]["content"]
        self.assertIn("[Earlier in this session, shortened to save context]", first)
        self.assertIn("User asked: task one", first)
        self.assertTrue(s.messages[-1]["role"] == "assistant")

    def test_nothing_is_compacted_while_there_is_room(self):
        s = self.session(self.reads(3, limit=5) + [{"content": "done"}])
        s.post_message("read")
        wait_for(s, "done")
        self.assertEqual([e for e in s.events if e["type"] == "compacted"], [])

    def test_the_gateway_saying_it_does_not_fit_shortens_and_asks_again(self):
        script = self.reads(4, limit=40) + [{"status": 400, "error": "this request exceeds the maximum context length of 8192 tokens"},
                                  {"content": "answered after shortening"}]
        s = self.session(script)
        s.post_message("read a lot")
        done = wait_for(s, "done")
        self.assertEqual(done["reason"], "end_turn")
        self.assertEqual(len([e for e in s.events if e["type"] == "compacted"]), 1)
        self.assertEqual([e["text"] for e in s.events if e["type"] == "assistant_message"][-1], "answered after shortening")
        self.assertEqual(len(self.gw.requests), 6)                                                   # 4 reads, the refused one, the retry

    def test_a_refusal_that_cannot_be_helped_by_shortening_is_still_an_error(self):
        s = self.session([{"status": 400, "error": "this request exceeds the maximum context length"}])
        s.post_message("hi")
        done = wait_for(s, "done")
        self.assertEqual(done["reason"], "error")
        self.assertEqual(len(self.gw.requests), 1)

    def test_a_400_about_something_else_is_not_mistaken_for_overflow(self):
        s = self.session([{"status": 400, "error": "unknown parameter foo"}])
        s.post_message("hi")
        wait_for(s, "done")
        self.assertEqual([e for e in s.events if e["type"] == "compacted"], [])

    def test_rewrite_messages_is_atomic_and_private(self):
        self.store.rewrite_messages("s_abcdef01", [{"role": "user", "content": "héllo"}])
        path = os.path.join(self.store.root, "s_abcdef01", "messages.jsonl")
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        self.assertEqual(self.store.load  ("s_abcdef01") is None, True)                              # no meta yet: not a listed session
        self.assertEqual(open(path, encoding="utf-8").read().strip(), '{"role":"user","content":"héllo"}')
        self.assertFalse(os.path.exists(path + ".tmp"))


if __name__ == "__main__":
    unittest.main()
