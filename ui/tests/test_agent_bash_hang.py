"""a command that leaves a background process holding the output pipe must not freeze the tool call (it did: close() waited for it),
and Stop and the timeout must end a running command promptly"""
import os
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import test_agent_slice   # noqa: E402,F401  (first: it points the agent's data home at a temp folder before `agent` reads it)
from agent import sandbox, tools   # noqa: E402


def run(command, timeout=5, stop_after=None, unattended=False):
    cancel = threading.Event()
    ctx = tools.Context(tempfile.mkdtemp(prefix="hang-"), cancel, unattended=unattended)
    out = {}

    def go():
        t = time.time()
        out["result"] = tools.bash(ctx, {"command": command, "timeout": timeout})
        out["seconds"] = time.time() - t

    th = threading.Thread(target=go, daemon=True)
    th.start()
    if stop_after:
        time.sleep(stop_after)
        cancel.set()
    th.join(10)
    return out


class BashHangTests(unittest.TestCase):
    def test_a_background_child_does_not_freeze_the_call(self):
        out = run("sleep 30 & echo started")
        self.assertIn("seconds", out, "the call is still hanging")
        self.assertLess(out["seconds"], 3)
        self.assertIn("started", out["result"].content)          # the output so far is kept

    def test_a_child_that_left_the_process_group_does_not_freeze_it_either(self):
        out = run("setsid sleep 30 & echo escaped")
        self.assertIn("seconds", out, "the call is still hanging")
        self.assertLess(out["seconds"], 5)

    def test_stop_and_timeout_end_a_running_command(self):
        out = run("sleep 30", stop_after=1)
        self.assertLess(out["seconds"], 4)
        self.assertIn("stopped by the user", out["result"].content)
        out = run("sleep 30", timeout=2)
        self.assertLess(out["seconds"], 5)
        self.assertIn("timed out", out["result"].content)


@unittest.skipUnless(sandbox.available(), "no bubblewrap here")
class SandboxedBashHangTests(unittest.TestCase):
    """Auto runs clean commands in bubblewrap: the same freezes must not happen there"""

    def test_background_children_and_stop_in_the_sandbox(self):
        for cmd in ("sleep 30 & echo started", "setsid sleep 30 & echo escaped"):
            out = run(cmd, unattended=True)
            self.assertIn("seconds", out, cmd)
            self.assertLess(out["seconds"], 5, cmd)
            self.assertTrue(out["result"].meta["sandbox"])
        out = run("sleep 30", stop_after=1, unattended=True)
        self.assertLess(out["seconds"], 4)
        self.assertIn("stopped by the user", out["result"].content)


if __name__ == "__main__":
    unittest.main()
