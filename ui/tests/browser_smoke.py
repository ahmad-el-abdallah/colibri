"""Browser smoke test of the Agent view (optional: needs node + Playwright + Chromium; not part of `discover`).

    python3 ui/tests/browser_smoke.py

It starts the real ui/server.py handler in front of a scripted fake model, drives the page with
Playwright, and checks: Send, Allow, Deny, Stop, event replay after a reload, and that HTML and
script in a tool result or in the model's text stays inert (this page can run shell commands, so a
rendering hole would be a way to run them).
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
from test_agent_slice import FakeGateway, call, server_glue   # noqa: E402  (also isolates XDG_DATA_HOME)

PW = os.environ.get("PW") or os.path.expanduser("~/.local/share/mise/installs/npm-playwright/latest/node_modules")
CHROMIUM = os.environ.get("CHROMIUM") or "/usr/bin/chromium"
class SwitchModels:
    """a stand-in for ui/models.py: a catalog, and a switch job that takes a few polls (and one model that fails to start)"""
    LIFE = {}

    def __init__(self, root):
        self.root = os.path.realpath(root)
        self._switching = threading.Lock()
        self.used, self.steps, self.job = [], [], None
        self.dirs = {n: os.path.join(self.root, n) for n in ("qwen4", "coder", "flaky", "broken")}
        for d in self.dirs.values():
            os.makedirs(d, exist_ok=True)

    def under_roots(self, path):
        return path == self.root or path.startswith(self.root + os.sep)

    def gateway_proc(self):
        return {}

    def handle(self, method, path, query, body):
        if path == "/models/catalog":
            row = lambda n, name, size, fam, **kw: dict({"name": name, "path": self.dirs[n], "bytes": size, "family": fam, "kind": "text",
                                                          "in_use": False, "status": "good", "error": None, "tiers": None, "id": "local:" + name,
                                                          "installed": self.dirs[n]}, **kw)
            return 200, {"can_switch": True, "machine": {"bench": {}, "gpus": [], "ram_gb": 16, "cpu": "test"}, "catalog": [], "best": {}, "cal": {},
                         "eta": 1.0, "in_use": self.dirs["qwen4"], "in_use_tier": "gpu", "roots": [self.root], "gguf_arches": [], "installed": [
                row("qwen4", "qwen4-uncensored", 31e9, "qwen38", in_use=True), row("coder", "qwen3-coder-30b", 9.4e9, "qwen36"),
                row("flaky", "flaky-model", 5e9, "qwen36"), row("broken", "broken-model", 2e9, "qwen36", error="not readable", status="incomplete"),
                {"name": "a-picture-model", "path": "/x", "kind": "image", "status": "good", "tiers": None, "id": "local:pic", "installed": "/x"}]}
        if path == "/models/use" and method == "POST":
            b = json.loads(body)
            self.used.append(b["path"])
            self._switching.acquire()
            self.job = {"id": "job%d" % len(self.used), "state": "stopping", "msg": "fermo il server attuale"}
            self.steps = ["starting", "error"] if b["path"] == self.dirs["flaky"] else ["starting", "done"]
            return 200, dict(self.job)
        if path == "/models/jobs":
            if self.job and self.steps:
                self.job["state"] = self.steps.pop(0)
                if self.job["state"] == "error":
                    self.job.update(msg="il server si è chiuso (codice 1): out of memory", note="riavviato il modello di prima")
                if self.job["state"] in ("done", "error") and self._switching.locked():
                    self._switching.release()
            return 200, {"jobs": [dict(self.job)] if self.job else []}
        return 404, {"error": "not found"}


EVIL = '<img src=x onerror="window.__xss=1"><script>window.__xss=2</script>'


@unittest.skipUnless(shutil.which("node") and os.path.isdir(PW) and os.path.exists(CHROMIUM), "needs node, Playwright and Chromium")
class BrowserSmoke(unittest.TestCase):
    def test_agent_view(self):
        import server
        ws = os.path.realpath(tempfile.mkdtemp(prefix="agent-browser-"))
        os.makedirs(os.path.join(ws, "sub"))
        os.makedirs(os.path.join(ws, ".hid"))
        for name, text in (("evil.txt", EVIL + "\n"), ("f.txt", "one\n"), ("g.txt", "one\n")):
            with open(os.path.join(ws, name), "w") as f:
                f.write(text)
        script = [  # flow A: read the hostile file, edit with approval, answer with HTML in the text
            {"tool_calls": [call("read_file", path="evil.txt")]},
            {"tool_calls": [call("edit_file", path="f.txt", old_string="one", new_string="two")]},
            {"tool_calls": [call("grep", pattern="onerror")]},                      # its output contains the hostile markup too
            {"content": 'Finished A <img src=x onerror="window.__xss=3"> **not bold** <script>window.__xss=4</script>\n\n## Result\n- item one with `code`, __init__.py and 2*3*4\n- [click me](javascript:window.__xss=5)\n\n```py\nprint(1)\n```'},
            # flow B: an edit that gets denied
            {"tool_calls": [call("edit_file", path="g.txt", old_string="one", new_string="two")]},
            {"content": "Finished B"},
            # flow C: the model never answers
            {"hang": True, "content": "never"},
            # Plan mode answer, then "Build this plan"
            {"content": "Plan: change f.txt, then run the tests."}, {"content": "Built it"}]
        gw = FakeGateway(script)
        server.Handler.backend = gw.url
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = httpd.server_address[1]
        server.Handler.port = port
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        server_glue.SERVICE.session = server_glue.SERVICE.client = server_glue.SERVICE.workspace = None
        server_glue.SERVICE.mode = "build"                                 # the flows below start in Build (the default is Auto)
        models = SwitchModels(tempfile.mkdtemp(prefix="smoke-models-"))
        server.Handler.models = models
        cfg = os.path.join(tempfile.mkdtemp(prefix="smoke-cfg-"), "config.json")
        with open(cfg, "w") as f:
            json.dump({"coli": "/x/coli", "model": models.dirs["qwen4"], "vram": 8}, f)
        server_glue.APP_CONFIG = cfg
        shot = os.path.join(tempfile.gettempdir(), "agent-smoke.png")
        try:
            r = subprocess.run(["node", os.path.join(HERE, "browser_smoke.js"), "http://127.0.0.1:%d/" % port, ws],
                               env=dict(os.environ, PW=PW, CHROMIUM=CHROMIUM, SHOT=shot), capture_output=True, text=True, timeout=240)
        finally:
            if server_glue.SERVICE.session:
                server_glue.SERVICE.session.stop()
            server.Handler.models = None
            httpd.shutdown()
            gw.close()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertNotIn("fatal", out, out)
        self.assertEqual(out["errors"], [])
        s = out["steps"]
        self.assertEqual(s["railOrder"][:3], ["chat", "agent", "sysone"])    # Colibri Code is second, right after Chat
        self.assertEqual(s["railTip"], "Colibri Code")
        self.assertEqual(s["viewTitle"], "Colibri Code")
        self.assertEqual(s["emptyShownAtStart"], 1)
        self.assertTrue(s["sendDisabledWhenEmpty"])
        self.assertIn("workspace", s["noWorkspace"])
        self.assertEqual(s["boxKeptWhileTyping"], ws)                      # the poll did not wipe what the user typed
        # nothing in the page ran, and nothing became an element
        for key in ("xssAtApproval", "xssAtEnd"):
            self.assertIsNone(s[key]["flag"], s)
            self.assertEqual(s[key]["imgs"], 0, s)
        self.assertEqual(s["xssAtApproval"]["scripts"], 0)
        self.assertEqual(s["xssAtEnd"]["badElements"], 0, s)             # no image, script, link, frame or form ever appears inside a message
        self.assertEqual(s["md"]["anchors"], 0)                           # a markdown link stays text: nothing is clickable
        self.assertEqual(s["md"]["em"], 0)                                # 2*3*4 is not italic
        self.assertIn("__init__.py", s["finalText"])                      # and underscores are not markup: a coding agent writes these all day
        self.assertIn("2*3*4", s["finalText"])
        self.assertEqual((s["md"]["strong"], s["md"]["icode"], s["md"]["heading"], s["md"]["li"]), (1, 1, "Result", 2))   # the markdown is rendered
        self.assertEqual((s["md"]["blocks"], s["md"]["copy"], s["md"]["code"]), (1, 1, "print(1)"))                      # a code block, with a Copy button
        self.assertFalse(s["meter"]["hidden"])
        self.assertRegex(s["meter"]["text"], r"^\d+%$")           # the context meter shows after the first request
        self.assertIn("<img src=x", s["finalText"])                       # the hostile markup is visible as text
        self.assertIn("+ two", s["diffShown"])
        self.assertEqual(open(os.path.join(ws, "f.txt")).read(), "one\n")  # Allow ran the edit, then Undo put the file back
        self.assertEqual(open(os.path.join(ws, "g.txt")).read(), "one\n")  # Deny did not
        self.assertIn("Denied", s["denied"])
        self.assertTrue(s["notStopAfterA"])
        self.assertTrue(s["sendEnabledWhenTyped"])
        self.assertEqual(s["emptyShownAfterNew"], 1)
        self.assertIn("Stopped", s["stoppedNote"])
        self.assertEqual(s["stopButtonWhileRunning"], {"isStop": True, "title": "Stop (Esc)", "enabled": True})
        self.assertTrue(s["stopStateCleared"])
        self.assertIn("without asking", s["autoDialogText"])                # Auto says what it does and its limits
        self.assertIn("best-effort", s["autoDialogText"])
        self.assertEqual(s["modeAfterCancel"], "build")
        self.assertTrue(s["noSecondDialog"])
        self.assertGreater(s["replayedMessages"], 0)
        # the folder picker
        self.assertIn("sub", s["picker"]["first"])
        self.assertNotIn(".hid", s["picker"]["first"])                                       # hidden folders only when asked for
        self.assertIn(ws, s["picker"]["msg"])
        self.assertTrue(s["picker"]["inSub"].startswith(os.path.join(ws, "sub")))
        self.assertEqual(s["picker"]["afterCancel"], ws)                                      # Cancel changed nothing
        self.assertEqual(s["picker"]["chosen"], os.path.join(ws, "sub"))                      # "Use this folder" set the workspace
        # changing the model
        rows = {r["name"]: r for r in s["models"]["rows"]}
        self.assertEqual(sorted(rows), ["broken-model", "flaky-model", "qwen3-coder-30b", "qwen4-uncensored"])     # picture models are not offered
        self.assertTrue(rows["qwen4-uncensored"]["disabled"] and "in use" in rows["qwen4-uncensored"]["text"])    # the current one: no-op
        self.assertTrue(rows["broken-model"]["disabled"])
        self.assertIn("9.4 GB", rows["qwen3-coder-30b"]["text"])
        self.assertIn("qwen3-coder-30b", s["models"]["dialog"])
        self.assertIn("previous one comes back", s["models"]["dialog"])
        self.assertEqual(s["models"]["usedAfterCancel"], 0)                                                  # Cancel switched nothing
        self.assertIn("loading the new model", s["models"]["banner"])                                        # progress in plain words
        self.assertTrue(s["models"]["sendBlocked"])                                                           # nothing can be sent meanwhile
        self.assertIn("Now using qwen3-coder-30b", s["models"]["done"])
        self.assertEqual(models.used[0], models.dirs["coder"])
        self.assertEqual(json.load(open(cfg))["model"], models.dirs["coder"])                                 # remembered for the next start
        self.assertEqual(json.load(open(cfg))["vram"], 8)                                                     # and nothing else changed
        self.assertIn("did not switch", s["models"]["failed"])                                                # a model that does not start
        self.assertTrue("riavviato il modello di prima" in s["models"]["failed"] or "previous model is running again" in s["models"]["failed"])   # ... says what came back
        self.assertEqual(json.load(open(cfg))["model"], models.dirs["coder"])                                 # and is not remembered
        self.assertFalse(models._switching.locked())
        self.assertEqual(s["alwaysButton"], 1)                                             # the approval card offers "Always allow edits"
        self.assertEqual((s["editsDropdown"]["before"], s["editsDropdown"]["rows"]), ("Approve: Ask", 3))   # Build starts on "ask"
        self.assertEqual(s["editsDropdown"]["after"], "Approve: Always")                     # a choice sticks, also after the page's refresh
        self.assertIn("Build this plan", s["planBar"])
        self.assertEqual(s["afterBuild"], {"mode": "build", "bar": 0})                     # one click: Build mode, the plan is carried out
        # undo
        self.assertEqual(s["undo"]["before"], 1)                                           # the edit card has an Undo button
        self.assertEqual(s["undo"]["fileAfter"], "one\n")                                  # and pressing it put the file back
        self.assertEqual((s["undo"]["undone"], s["undo"]["buttons"]), (1, 0))
        self.assertEqual((s["undo"]["afterReloadUndone"], s["undo"]["afterReloadButtons"]), (1, 0))   # "Undone" survives a reload
        # saved sessions
        self.assertEqual(s["sidePanelOpen"], 1)
        self.assertEqual(s["sessionTitles"], ["flow B", "flow A"])                         # newest first, titled by the first message
        self.assertEqual(s["activeBefore"], "flow B")
        self.assertEqual(s["openedA"]["active"], "flow A")                                 # opening brings the conversation back ...
        self.assertGreaterEqual(s["openedA"]["cards"], 2)
        self.assertIsNone(s["openedA"]["xss"]["flag"])                                     # ... and the hostile markup in it is still inert
        self.assertEqual((s["openedA"]["xss"]["imgs"], s["openedA"]["xss"]["badElements"]), (0, 0))
        self.assertEqual((s["narrow"]["sideW"] > 200, s["narrow"]["onTop"]), (True, True))   # narrow: the panel sits on top ...
        self.assertGreaterEqual(s["narrow"]["wrapW"], 560)                                   # ... and does not squeeze the page (the 52px strip stays beside it)
        self.assertFalse(s["chatNav"]["navShown"] or s["chatNav"]["toggleShown"])            # the chat sidebar and its button are gone in this view
        self.assertEqual(s["chatNav"]["viewLeft"], s["chatNav"]["railW"])                  # and its column is not left empty beside the rail
        self.assertEqual(s["narrowAutoClosed"], 0)                                         # a window made narrow does not keep the list covering the work
        self.assertEqual(s["scrim"], "block")
        self.assertEqual(s["noOldButtons"], {"hist": 0, "set": 0})                          # no clock button, no Set button
        b, c, r, o = s["sideBefore"], s["sideCollapsed"], s["sideCollapsedAfterReload"], s["sideReopened"]
        self.assertEqual((b["open"], b["side"]), (True, 272))
        self.assertEqual((c["open"], c["side"], c["toggleSeen"]), (False, 52, True))      # a slim strip that still has its button
        self.assertGreaterEqual(c["wrap"], b["wrap"])                                      # the work never gets less room (its column is capped at 940px)
        self.assertEqual((r["open"], r["side"]), (False, 52))                              # remembered in a wide window
        self.assertEqual((o["open"], o["side"]), (True, 272))
        self.assertTrue(s["hintShown"])                                                    # unapplied text shows "Enter to use"
        self.assertEqual((s["blurLeftItAlone"], s["typedTextKept"]), (True, True))         # leaving the box does not move the workspace
        self.assertEqual((s["enterApplied"], s["hintGone"]), (True, True))                 # Enter does
        self.assertEqual(s["escWhileSelecting"], {"selecting": False, "stillRunning": True})                # Esc leaves the selecting mode and does not stop the run
        sel = s["sel"]
        self.assertEqual((sel["boxes"], sel["trashHidden"], sel["barShown"]), (sel["total"], 0, True))   # a tick box on every row, no trash buttons, the bar is there
        self.assertTrue(sel["stayedOnSession"])
        self.assertEqual((sel["one"], sel["all"]), ("1 selected", "%d selected" % sel["total"]))
        self.assertEqual(sel["afterGroup"], {"heads": ["Pair%d" % sel["total"]], "selecting": False, "rows": sel["total"]})
        self.assertEqual((sel["folded"], sel["unfolded"]), (0, sel["total"]))                              # a group folds and unfolds
        self.assertEqual(sel["groupTick"], "%d selected" % sel["total"])
        self.assertEqual(sel["afterRemove"], 0)
        self.assertIn("Delete %d sessions?" % sel["total"], sel["deleteDialog"])
        self.assertEqual((sel["afterCancel"], sel["escaped"]), (sel["total"], False))                       # Cancel keeps them; Esc leaves the mode
        for w, m in s["midWidths"].items():                                                # 901-1100px: the list beside the work, nothing spills
            self.assertEqual((m["listOpen"], m["head"], m["composer"], m["pageX"]), (True, 0, 0, False), w)
        self.assertEqual((s["scrimClosed"], s["wideReopened"]), (0, 1))                    # a click outside closes it; a wide window gets it back
        self.assertEqual((s["narrowClosed"], s["narrowComposer"]), (0, True))               # choosing a session closes it; the composer works
        self.assertIn("flow B", s["deleteDialog"])
        self.assertIn("can no longer be restored", s["deleteDialog"])                    # it says what is lost
        self.assertEqual(s["afterCancel"], 2)                                              # Cancel deletes nothing
        self.assertEqual(s["afterDeleteB"], ["flow A"])
        self.assertEqual(s["afterDeleteAll"], {"empty": 1, "sideEmpty": 1, "cards": 0})
        self.assertEqual(len(os.listdir(server_glue.SESSIONS_DIR)), 1)  # only the plan session is left; the deleted ones are gone from disk                         # and the saved files are gone from disk


if __name__ == "__main__":
    unittest.main()
