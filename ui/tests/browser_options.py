"""Browser test of Colibri Code's Think / effort / Search controls (optional: needs node + Playwright + Chromium; not part of `discover`).

    python3 ui/tests/browser_options.py

The real ui/server.py handler in front of a fake model that thinks and calls web_search; the web itself is stubbed. Checks: the
defaults (thinking off, High marked as the default, no speed yet), the controls reach the server and survive a reload, the effort is
disabled while thinking is off, Build asks before a search, the reasoning shows folded and comes back after a reload, the measured
speed appears, and hostile HTML in the reasoning or in a search result stays text.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
from browser_smoke import CHROMIUM, PW                         # noqa: E402  (also isolates XDG_DATA_HOME)
from test_agent_options import ThinkingGateway                 # noqa: E402
from agent import server_glue, tools                           # noqa: E402

EVIL = '<img src=x onerror="window.__xss=1"><script>window.__xss=2</script>'


@unittest.skipUnless(shutil.which("node") and os.path.isdir(PW) and os.path.exists(CHROMIUM), "needs node, Playwright and Chromium")
class BrowserOptions(unittest.TestCase):
    def test_controls(self):
        import server
        ws = os.path.realpath(tempfile.mkdtemp(prefix="agent-opts-"))
        gw = ThinkingGateway([
            {"reasoning": ["I should search. ", EVIL], "gap": 0.05, "completion": 40,
             "tool_calls": [{"name": "web_search", "arguments": '{"query": "python news"}'}]},
            {"reasoning": ["Now I know."] * 8, "gap": 0.05, "content": "Here is the answer", "completion": 60},
            {"content": "A plan.", "completion": 5}])
        saved = tools.web.search
        tools.web.search = lambda q, n: {"q": q, "answers": [], "results": [{"title": EVIL, "url": "https://python.org", "snippet": EVIL}]}
        server.Handler.backend = gw.url
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        server.Handler.port = port
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        S = server_glue.SERVICE
        S.session = S.client = S.workspace = None
        S.thinking, S.effort, S.search, S.mode = False, "high", False, "build"
        shots = os.environ.get("SHOT_DIR") or tempfile.mkdtemp(prefix="agent-options-shots-")
        try:
            r = subprocess.run(["node", os.path.join(HERE, "browser_options.js"), "http://127.0.0.1:%d/" % port, ws],
                               env=dict(os.environ, PW=PW, CHROMIUM=CHROMIUM, SHOT_DIR=shots), capture_output=True, text=True, timeout=180)
        finally:
            tools.web.search = saved
            if S.session:
                S.session.stop()
            httpd.shutdown()
            gw.close()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertNotIn("fatal", out, out)
        self.assertEqual(out["errors"], [])
        s = out["steps"]
        i = s["initial"]
        self.assertEqual((i["think"], i["search"], i["effortHidden"], i["speedHidden"]), (False, False, True, True))   # off: just "Think"
        on = s["thinkOn"]
        self.assertEqual((on["think"], on["effortHidden"], on["effortName"]), (True, False, "High"))
        self.assertIn("High (the default)", on["effortTitle"])
        self.assertIn("not measured yet", on["effortTitle"])
        m = s["menuBefore"]
        self.assertTrue(m["open"])
        self.assertEqual([r["effort"] for r in m["rows"]], ["low", "high", "xhigh"])
        self.assertEqual([r["title"] for r in m["rows"]], ["Low", "HighDefault", "Max"])          # High carries the Default badge
        self.assertEqual([r["current"] for r in m["rows"]], [False, True, False])
        self.assertEqual([r["num"] for r in m["rows"]], ["", "", ""])                             # nothing measured yet
        self.assertEqual(m["foot"], "Writing speed on this machine: not measured yet")
        self.assertFalse(s["menuAfterEscape"])
        a = s["afterClicks"]
        self.assertEqual((a["think"], a["search"], a["effortName"]), (True, True, "Low"))
        self.assertEqual(s["serverAfterClicks"], {"thinking": True, "effort": "low", "search": True})
        self.assertEqual({k: s["afterReload"][k] for k in ("think", "search", "effortName")}, {"think": True, "search": True, "effortName": "Low"})
        self.assertEqual(s["wrapMode"], "build")
        self.assertIn("Search the web for", s["approval"])
        self.assertIn("python news", s["approval"])
        self.assertGreaterEqual(s["thinkWhileAsking"], 1)                                   # the reasoning shows before the action
        run = s["run"]
        self.assertEqual(len(run["thinks"]), 2)
        self.assertIn("<img src=x", run["thinks"][0]["text"])                              # hostile reasoning is visible as text ...
        self.assertIsNone(run["xss"])                                                       # ... and ran nothing
        self.assertEqual((run["imgs"], run["scripts"]), (0, 0))
        self.assertRegex(run["thinks"][1]["sum"], r"^Thought for \d+ s · \d+ characters$")
        self.assertIn("python news", run["card"])
        self.assertEqual(run["state"], "1 result")
        after = s["afterRun"]
        self.assertFalse(after["speedHidden"])
        self.assertRegex(after["speed"], r"^\d+ tok/s$")
        self.assertRegex(after["effortTitle"], r"writing speed \d+ tok/s")
        ma = {r["effort"]: r for r in s["menuAfterRun"]["rows"]}
        self.assertRegex(ma["low"]["num"], r"^~\d+ tok/step$")                               # measured for the effort it ran at
        self.assertEqual((ma["high"]["num"], ma["low"]["current"]), ("", True))
        self.assertRegex(s["menuAfterRun"]["foot"], r"^Writing speed on this machine: \d+ tok/s$")
        b = s["bubbles"]
        self.assertIn("ag-user--build", b[0]["cls"])
        self.assertIn("ag-user--plan", b[1]["cls"])
        self.assertEqual((b[0]["title"], b[1]["title"]), ("Sent in Build mode", "Sent in Plan mode"))
        self.assertNotEqual(b[0]["bg"], b[1]["bg"])                                         # a different color you can see
        self.assertNotEqual(b[0]["border"], b[1]["border"])
        self.assertLessEqual(s["narrow"]["scrollW"], s["narrow"]["w"])                      # no sideways scrolling at 640 px
        self.assertLessEqual(s["narrow"]["footRight"], s["narrow"]["composerRight"])
        self.assertEqual(s["replayedThinks"], 2)
        self.assertEqual(s["replayedBubbles"], ["build", "plan"])                          # the colors come back after a reload
        print("screenshots:", shots)

if __name__ == "__main__":
    unittest.main()
