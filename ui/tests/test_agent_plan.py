"""Plan mode only plans: no tool that changes anything is offered, the model is told how to plan, and a forced attempt is refused."""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
from test_agent_slice import FakeGateway, call, wait_for   # noqa: E402  (also isolates XDG_DATA_HOME and turns the probe off)
from agent import permissions, prompts, runner, toolcalls, tools   # noqa: E402
from agent.llm import GatewayClient                        # noqa: E402

WRITERS = {"edit_file", "write_file", "delete_path"}


def names(request):
    return [t["function"]["name"] for t in request["tools"]]


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.ws = os.path.realpath(tempfile.mkdtemp(prefix="plan-ws-"))
        with open(os.path.join(self.ws, "a.txt"), "w") as f:
            f.write("one\n")
        self.gw = None

    def tearDown(self):
        if self.gw:
            self.gw.close()

    def session(self, script, mode="plan"):
        self.gw = FakeGateway(script)
        return runner.Session("s_abcdef01", self.ws, mode, GatewayClient(self.gw.url))

    def test_plan_mode_offers_only_looking_tools(self):
        self.assertEqual(sorted(t["function"]["name"] for t in tools.schemas("plan")), ["bash", "glob", "grep", "read_file", "save_skill", "use_skill"])
        self.assertTrue(WRITERS <= {t["function"]["name"] for t in tools.schemas("build")})
        self.assertTrue(WRITERS <= {t["function"]["name"] for t in tools.schemas("auto")})
        s = self.session([{"content": "Here is the plan."}])
        s.post_message("create hello.py")
        wait_for(s, "done")
        self.assertEqual(sorted(names(self.gw.requests[0])), ["bash", "glob", "grep", "read_file", "save_skill", "use_skill"])        # what the model really received

    def test_the_planning_brief_is_in_the_message(self):
        s = self.session([{"content": "plan"}])
        s.post_message("create hello.py")
        wait_for(s, "done")
        first = self.gw.requests[0]["messages"][1]["content"]
        self.assertIn("PLAN mode", first)
        self.assertIn("must not try to write the plan to a file", first)
        self.assertIn("files you would change or create", first)
        self.assertIn("ask the user a short question", first)

    def test_a_forced_write_in_plan_mode_is_refused_with_a_clear_reason_and_nothing_is_created(self):
        s = self.session([{"tool_calls": [call("write_file", path="hello.py", content="print('hi')\n")]},
                          {"tool_calls": [call("delete_path", path="a.txt")]},
                          {"tool_calls": [call("bash", command="touch made.txt")]},
                          {"content": "I will plan instead: 1. create hello.py ..."}])
        s.post_message("create hello.py")
        done = wait_for(s, "done")
        self.assertEqual(done["reason"], "end_turn")
        results = [e for e in s.events if e["type"] == "tool_result"]
        self.assertEqual([r["ok"] for r in results], [False, False, False])
        for r in results:
            self.assertIn("Plan mode is read-only", r["content"])
            self.assertIn("do not try again", r["content"])
        self.assertEqual(sorted(os.listdir(self.ws)), ["a.txt"])                                          # nothing was created, deleted or run
        self.assertEqual([e for e in s.events if e["type"] == "approval_request"], [])                  # and the user was not even bothered

    def test_a_write_call_written_as_text_is_refused_too(self):
        s = self.session([{"content": '<tool_call>{"name": "write_file", "arguments": {"path": "hello.py", "content": "x"}}</tool_call>'},
                          {"content": "ok, here is the plan"}])
        s.post_message("create hello.py")
        wait_for(s, "done")
        self.assertFalse(os.path.exists(os.path.join(self.ws, "hello.py")))
        self.assertIn("Plan mode is read-only", [e for e in s.events if e["type"] == "tool_result"][0]["content"])

    def test_plan_mode_can_still_look_around(self):
        s = self.session([{"tool_calls": [call("read_file", path="a.txt")]}, {"tool_calls": [call("grep", pattern="one")]},
                          {"tool_calls": [call("glob", pattern="*.txt")]}, {"tool_calls": [call("bash", command="ls -la")]},
                          {"content": "Plan: ..."}])
        s.post_message("what is here?")
        wait_for(s, "done")
        self.assertEqual([e["ok"] for e in s.events if e["type"] == "tool_result"], [True, True, True, True])

    def test_switching_to_build_gives_the_tools_back(self):
        s = self.session([{"content": "plan"}, {"tool_calls": [call("write_file", path="hello.py", content="x")]}, {"content": "built"}])
        s.post_message("plan it")
        wait_for(s, "done")
        s.set_mode("build")
        n = len(s.events)
        s.post_message("build it")
        req = wait_for(s, "approval_request", after=n)                                                    # Build asks, as always
        self.assertEqual(req["kind"], "write_file")
        s.approve(req["approval_id"], "allow")
        wait_for(s, "done", after=n)
        self.assertTrue(WRITERS <= set(names(self.gw.requests[1])))
        self.assertTrue(os.path.exists(os.path.join(self.ws, "hello.py")))

    def test_the_text_protocol_describes_only_the_plan_tools(self):
        text = toolcalls.describe(tools.schemas("plan"))
        for gone in WRITERS:
            self.assertNotIn(gone, text)
        self.assertIn("read_file", text)

    def explore(self, n):
        return [{"tool_calls": [call("read_file", path="a.txt", offset=i + 1)]} for i in range(n)]

    def test_a_model_that_keeps_exploring_is_made_to_write_the_plan(self):
        s = self.session(self.explore(runner.PLAN_STEPS - 1) + [{"content": "PLAN: 1. create hello.py. 2. add README."}])
        s.post_message("make hello.py")
        done = wait_for(s, "done")
        self.assertEqual(done["reason"], "end_turn")
        self.assertEqual(len(self.gw.requests), runner.PLAN_STEPS)
        last = self.gw.requests[-1]
        self.assertNotIn("tools", last)                                                                  # the last turn has no tools at all
        self.assertIn("[system note] You have explored enough", last["messages"][-1]["content"])
        said = [e["text"] for e in s.events if e["type"] == "assistant_message"][-1]
        self.assertTrue(said.startswith("PLAN:"))
        self.assertEqual(sorted(os.listdir(self.ws)), ["a.txt"])

    def test_a_filling_context_window_ends_the_exploring_early(self):
        # the fake model's window is 8192 tokens: 5000 is over the share Plan mode allows itself
        s = self.session([{"tool_calls": [call("read_file", path="a.txt")], "prompt_tokens": 1000},
                          {"tool_calls": [call("read_file", path="a.txt", offset=2)], "prompt_tokens": 5200},
                          {"content": "PLAN: from what I saw."}])
        s.post_message("plan it")
        done = wait_for(s, "done")
        self.assertEqual(done["reason"], "end_turn")
        self.assertEqual(len(self.gw.requests), 3)
        self.assertIn("tools", self.gw.requests[1])
        self.assertNotIn("tools", self.gw.requests[2])                                                    # the third turn is the answer
        self.assertIn("explored enough", self.gw.requests[2]["messages"][-1]["content"])

    def test_a_small_window_use_keeps_exploring(self):
        s = self.session([{"tool_calls": [call("read_file", path="a.txt")], "prompt_tokens": 2000},
                          {"tool_calls": [call("read_file", path="a.txt", offset=2)], "prompt_tokens": 2400},
                          {"content": "PLAN"}])
        s.post_message("plan it")
        wait_for(s, "done")
        self.assertTrue(all("tools" in r for r in self.gw.requests[:2]))

    def test_a_model_that_repeats_itself_in_plan_mode_goes_to_the_answer(self):
        s = self.session([{"tool_calls": [call("bash", command="ls -la")]}] * runner.REPEAT_LIMIT + [{"content": "PLAN after the loop."}])
        s.post_message("plan it")
        done = wait_for(s, "done")
        self.assertEqual(done["reason"], "end_turn")
        self.assertEqual(len(self.gw.requests), runner.REPEAT_LIMIT + 1)
        self.assertNotIn("tools", self.gw.requests[-1])
        self.assertTrue([e for e in s.events if e["type"] == "assistant_message"][-1]["text"].startswith("PLAN"))

    def test_a_tool_call_in_the_final_turn_is_not_run(self):
        s = self.session(self.explore(runner.PLAN_STEPS - 1) + [{"content": "Plan first.", "tool_calls": [call("bash", command="ls")]}])
        s.post_message("make hello.py")
        done = wait_for(s, "done")
        self.assertEqual(done["reason"], "end_turn")
        self.assertEqual(len([e for e in s.events if e["type"] == "tool_result"]), runner.PLAN_STEPS - 1)   # the extra call never ran

    def test_build_mode_is_not_cut_short(self):
        s = self.session(self.explore(runner.PLAN_STEPS + 2) + [{"content": "done"}], mode="build")
        s.post_message("go")
        wait_for(s, "done")
        self.assertTrue(all("tools" in r for r in self.gw.requests))
        self.assertEqual(len(self.gw.requests), runner.PLAN_STEPS + 3)

    def test_cd_inside_the_workspace_is_a_read_only_command_for_plan_mode(self):
        os.makedirs(os.path.join(self.ws, "src"))
        for cmd in ("cd src && ls -la", "cd %s && ls" % self.ws, "cd src"):
            self.assertEqual(permissions.decide("bash", {"command": cmd}, "plan", self.ws).kind, "allow", cmd)
        self.assertEqual(permissions.decide("bash", {"command": "cd / && ls"}, "plan", self.ws).kind, "deny")       # outside: still no
        self.assertEqual(permissions.decide("bash", {"command": "cd src && touch x"}, "plan", self.ws).kind, "deny")

    def test_decide_still_denies_every_write_in_plan_mode(self):
        for tool, args in (("write_file", {"path": "x"}), ("edit_file", {"path": "a.txt"}), ("delete_path", {"path": "a.txt"}),
                           ("bash", {"command": "touch x"}), ("bash", {"command": "echo hi > x"})):
            d = permissions.decide(tool, args, "plan", self.ws)
            self.assertEqual(d.kind, "deny", (tool, args))
            self.assertIn("do not try again", d.reason)
        self.assertEqual(permissions.decide("bash", {"command": "git status"}, "plan", self.ws).kind, "allow")


if __name__ == "__main__":
    unittest.main()
