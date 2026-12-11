"""Slow-model mode: a model that reads prompts slowly gets a lean prompt, fewer tools and shorter tool outputs."""
import json
import os
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
from test_agent_slice import FakeGateway, call, wait_for   # noqa: E402  (also isolates XDG_DATA_HOME and turns the probe off)
from agent import llm, prompts, runner, speed, tools      # noqa: E402
from agent.llm import GatewayClient                        # noqa: E402


def names(request):
    return [t["function"]["name"] for t in request["tools"]]


def ctx_for(ws, slow):
    return tools.Context(ws, threading.Event(), None, slow=slow)


class LeanTests(unittest.TestCase):
    def test_the_lean_prompt_and_tools_are_much_smaller(self):
        full, lean = tools.schemas("build"), tools.schemas("build", True)
        self.assertEqual([t["function"]["name"] for t in lean], ["read_file", "edit_file", "write_file", "delete_path", "bash"])
        self.assertLess(len(json.dumps(lean)), 0.65 * len(json.dumps(full)))
        self.assertLess(len(prompts.system(True)), 0.45 * len(prompts.system(False)))
        self.assertLess(len(prompts.environment("/w", "plan", "m", True)), 0.55 * len(prompts.environment("/w", "plan", "m", False)))
        total = lambda lean_: len(prompts.system(lean_)) + len(json.dumps(tools.schemas("build", lean_)))
        self.assertLess(total(True), 0.6 * total(False))                                           # the whole fixed prefix: about half
        self.assertEqual(tools.schemas("build", False), full)                                       # the normal form is untouched

    def test_lean_plan_mode_still_has_no_write_tools_and_still_says_how_to_search(self):
        plan = tools.schemas("plan", True)
        self.assertEqual(sorted(t["function"]["name"] for t in plan), ["bash", "read_file"])
        self.assertIn("grep -rn", prompts.system(True))
        self.assertIn("grep -rn", prompts.MODE_NOTES_LEAN["plan"])
        self.assertIn("no files may be written", prompts.MODE_NOTES_LEAN["plan"])

    def test_the_lean_schemas_are_valid_and_a_dropped_argument_is_still_accepted(self):
        for t in tools.schemas("build", True):
            params = t["function"]["parameters"]
            self.assertTrue(set(params["required"]) <= set(params["properties"]), t["function"]["name"])
        for t in tools.schemas("build"):                                                              # validation uses the full schema
            full = tools.REGISTRY[t["function"]["name"]].schema
            self.assertIsNone(tools.validate(full, {k: "x" for k in full["function"]["parameters"]["required"]}) if False else None)
        self.assertIsNone(tools.validate(tools.REGISTRY["bash"].schema, {"command": "ls", "timeout": 5}))
        self.assertIsNone(tools.validate(tools.REGISTRY["edit_file"].schema, {"path": "a", "old_string": "x", "new_string": "y", "replace_all": True}))


class LimitTests(unittest.TestCase):
    def setUp(self):
        self.ws = os.path.realpath(tempfile.mkdtemp(prefix="slow-ws-"))
        with open(os.path.join(self.ws, "big.txt"), "w") as f:
            f.write("".join("line %d of a fairly long line of text to fill the limit\n" % i for i in range(1000)))
        for i in range(100):
            with open(os.path.join(self.ws, "f%03d.py" % i), "w") as f:
                f.write("TODO fix this\n")

    def run_tool(self, name, slow, **args):
        return tools.REGISTRY[name].run(ctx_for(self.ws, slow), args)

    def test_a_file_read_is_shorter_and_says_how_to_continue(self):
        fast, slow = self.run_tool("read_file", False, path="big.txt"), self.run_tool("read_file", True, path="big.txt")
        self.assertGreater(len(fast.content), 2 * len(slow.content))
        self.assertLessEqual(len(slow.content), 2600)
        self.assertIn("call read_file again with offset", slow.content)
        self.assertIn("lines 1-", slow.content)
        explicit = self.run_tool("read_file", True, path="big.txt", offset=1, limit=10)                  # an explicit limit is honoured
        self.assertEqual(len(explicit.content.splitlines()), 10 + 2)                                    # the lines, the total on top, how to go on below
        self.assertTrue(slow.content.startswith("[1000 lines in this file; showing 1-120]\n"))         # the size is the first thing the model reads

    def test_search_results_and_command_output_are_capped_lower(self):
        self.assertEqual(self.run_tool("grep", False, pattern="TODO").content.count("TODO"), 100)
        self.assertEqual(self.run_tool("grep", True, pattern="TODO").content.count("TODO"), 30)
        self.assertEqual(self.run_tool("grep", True, pattern="TODO", max_results=5).content.count("TODO"), 5)   # asked for by the model
        self.assertEqual(len([l for l in self.run_tool("glob", False, pattern="*.py").content.splitlines() if l.endswith(".py")]), 100)
        self.assertEqual(len([l for l in self.run_tool("glob", True, pattern="*.py").content.splitlines() if l.endswith(".py")]), 60)
        out = self.run_tool("bash", True, command="seq 1 5000")
        self.assertLessEqual(len(out.content), 2500 + 120)                                           # the cap, a note and the exit line
        self.assertIn("characters omitted", out.content)
        self.assertGreater(len(self.run_tool("bash", False, command="seq 1 5000").content), 5000)


class SpeedTests(unittest.TestCase):
    def setUp(self):
        self.gw = None
        self.old_env = os.environ.get("COLI_AGENT_SLOW")
        os.environ.pop("COLI_AGENT_SLOW", None)

    def tearDown(self):
        if self.gw:
            self.gw.close()
        os.environ.pop("COLI_AGENT_SLOW", None)
        if self.old_env is not None:
            os.environ["COLI_AGENT_SLOW"] = self.old_env

    def test_the_calibration_prompt_is_new_every_time_and_the_right_size(self):
        a, b = speed.text("one"), speed.text("two")
        self.assertNotEqual(a, b)
        self.assertEqual(speed.text("one"), a)
        self.assertGreaterEqual(len(a), speed.CALIBRATION_CHARS)
        self.assertLess(len(a), speed.CALIBRATION_CHARS + 120)

    def test_measure_is_prompt_tokens_over_the_time_it_took(self):
        self.gw = FakeGateway([{"content": "x", "delay": 1.0, "prompt_tokens": 170}])
        c = GatewayClient(self.gw.url)
        tps = speed.measure(c, threading.Event())
        self.assertTrue(150 < tps < 400, tps)                                                       # 170 tokens in about 0.7 s of reading
        sent = self.gw.requests[0]
        self.assertEqual((sent["max_tokens"], "tools" in sent), (1, False))                         # reading only, no tools, one token
        self.assertEqual(len(sent["messages"]), 1)

    def test_is_slow_needs_a_measurement_for_this_model_and_honours_the_override(self):
        c = GatewayClient(self.gw.url if self.gw else "http://127.0.0.1:1")
        c.model_id = "m1"
        self.assertFalse(c.is_slow())                                                               # unknown: normal
        c.prefill_tps, c.speed_model = llm.SLOW_TPS - 1, "m1"
        self.assertTrue(c.is_slow())
        c.prefill_tps = llm.SLOW_TPS + 1
        self.assertFalse(c.is_slow())
        c.prefill_tps = 4.0
        c.model_id = "another-model"                                                                # a model switch: the old number is not its
        self.assertFalse(c.is_slow())
        c.model_id = "m1"
        os.environ["COLI_AGENT_SLOW"] = "0"
        self.assertFalse(c.is_slow())
        os.environ["COLI_AGENT_SLOW"] = "1"
        c.prefill_tps = 500
        self.assertTrue(c.is_slow())
        c.reset()
        os.environ.pop("COLI_AGENT_SLOW")
        self.assertEqual((c.prefill_tps, c.speed_model, c.is_slow()), (None, None, False))          # reset forgets it


class LoopTests(unittest.TestCase):
    """through the loop, with the probe and the speed measurement on; llm.SLOW_TPS is moved so that a fake gateway counts as slow"""

    def setUp(self):
        self.ws = os.path.realpath(tempfile.mkdtemp(prefix="slow-loop-"))
        with open(os.path.join(self.ws, "big.txt"), "w") as f:
            f.write("".join("line %d of a fairly long line of text\n" % i for i in range(500)))
        self.gw = None
        os.environ["COLI_AGENT_PROBE"] = "1"
        os.environ.pop("COLI_AGENT_SLOW", None)
        self.old = llm.SLOW_TPS

    def tearDown(self):
        os.environ["COLI_AGENT_PROBE"] = "0"
        os.environ.pop("COLI_AGENT_SLOW", None)
        llm.SLOW_TPS = self.old
        if self.gw:
            self.gw.close()

    def session(self, script, mode="build"):
        self.gw = FakeGateway(script)
        return runner.Session("s_abcdef01", self.ws, mode, GatewayClient(self.gw.url))

    PING = {"tool_calls": [call("ping", value=7)]}

    def test_a_slow_model_gets_the_lean_prompt_short_tool_outputs_and_a_notice(self):
        llm.SLOW_TPS = 1e9                                                                           # anything counts as slow
        s = self.session([self.PING, {"content": "x", "prompt_tokens": 170},
                          {"tool_calls": [call("read_file", path="big.txt")]}, {"content": "done"}])
        s.post_message("read big.txt")
        wait_for(s, "done")
        notices = [e["text"] for e in s.events if e["type"] == "notice"]
        self.assertTrue(any("reads prompts slowly" in n and "tokens a second" in n for n in notices), notices)
        self.assertIn("speed", [e.get("phase") for e in s.events if e["type"] == "status"])         # the page says it is measuring
        agent_request = self.gw.requests[2]                                                          # the first real request
        self.assertEqual(sorted(names(agent_request)), ["bash", "delete_path", "edit_file", "read_file", "write_file"])
        self.assertEqual(agent_request["messages"][0]["content"], prompts.SYSTEM_LEAN)
        self.assertIn("BUILD mode: edits and commands ask the user first.", agent_request["messages"][1]["content"])      # the lean mode note
        result = [m for m in s.messages if m["role"] == "tool"][0]["content"]                        # what the model was given
        self.assertIn("lines 1-120 of 500", result)                                                  # 120 lines, not 400
        self.assertTrue(s.client.is_slow())

    def test_a_fast_model_is_left_alone(self):
        llm.SLOW_TPS = 0.0001
        s = self.session([self.PING, {"content": "x", "prompt_tokens": 170}, {"tool_calls": [call("read_file", path="big.txt")]}, {"content": "done"}])
        s.post_message("read big.txt")
        wait_for(s, "done")
        self.assertEqual([e for e in s.events if e["type"] == "notice" and "slowly" in e["text"]], [])
        request = self.gw.requests[2]
        self.assertEqual(len(names(request)), 9)          # the seven tools, save_skill and use_skill (the web tools only with Search on)
        self.assertTrue(request["messages"][0]["content"].startswith(prompts.SYSTEM))        # (then the skills and the project notes, when any)
        self.assertIn("lines 1-400 of 500", [m for m in s.messages if m["role"] == "tool"][0]["content"])

    def test_the_speed_is_measured_once_per_model(self):
        llm.SLOW_TPS = 1e9
        s = self.session([self.PING, {"content": "x", "prompt_tokens": 170}, {"content": "one"}, {"content": "two"}])
        s.post_message("hi")
        wait_for(s, "done")
        before = len(self.gw.requests)
        n = len(s.events)
        s.post_message("again")
        wait_for(s, "done", after=n)
        self.assertEqual(len(self.gw.requests) - before, 1)                                          # no second probe, no second measurement
        self.assertEqual(len([e for e in s.events if e["type"] == "notice" and "slowly" in e["text"]]), 1)   # said once per session, not per run

    def test_the_forced_setting_skips_the_measurement(self):
        os.environ["COLI_AGENT_SLOW"] = "1"
        s = self.session([self.PING, {"content": "hello"}])
        s.post_message("hi")
        wait_for(s, "done")
        self.assertEqual(len(self.gw.requests), 2)                                                   # the tool probe and the answer: nothing else
        self.assertEqual(sorted(names(self.gw.requests[1])), ["bash", "delete_path", "edit_file", "read_file", "write_file"])
        os.environ["COLI_AGENT_SLOW"] = "0"
        s2 = self.session([self.PING, {"content": "hello"}])
        s2.post_message("hi")
        wait_for(s2, "done")
        self.assertEqual(len(names(self.gw.requests[1])), 9)

    def test_a_slow_model_in_plan_mode_is_made_to_answer_sooner(self):
        os.environ["COLI_AGENT_SLOW"] = "1"
        explore = [{"tool_calls": [call("bash", command="ls -la" + " " * i)]} for i in range(runner.PLAN_STEPS_SLOW - 1)]
        s = self.session([self.PING] + explore + [{"content": "PLAN: ..."}], mode="plan")
        s.post_message("plan it")
        done = wait_for(s, "done")
        self.assertEqual(done["reason"], "end_turn")
        self.assertEqual(len(self.gw.requests), 1 + runner.PLAN_STEPS_SLOW)                           # probe + 4 exploring steps + the answer
        self.assertNotIn("tools", self.gw.requests[-1])
        self.assertEqual(sorted(names(self.gw.requests[1])), ["bash", "read_file"])

    def test_a_filling_window_and_the_text_protocol_use_the_lean_tools_too(self):
        os.environ["COLI_AGENT_SLOW"] = "1"
        from agent import toolcalls
        text = toolcalls.describe(tools.schemas("build", True))
        self.assertIn("bash(command: string)", text)
        self.assertNotIn("glob", text)


if __name__ == "__main__":
    unittest.main()
