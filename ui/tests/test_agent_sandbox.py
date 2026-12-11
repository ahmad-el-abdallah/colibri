"""M4: shell commands that run without approval are sandboxed (real bubblewrap, real commands), and no command outlives the server."""
import os
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
from test_agent_slice import FakeGateway, call, wait_for, server_glue   # noqa: E402  (also isolates XDG_DATA_HOME)
from agent import runner, sandbox, tools                                # noqa: E402
from agent.llm import GatewayClient                                     # noqa: E402

NEEDS = unittest.skipUnless(sandbox.available(), "bubblewrap cannot start here")


def ws_dir():
    return os.path.realpath(tempfile.mkdtemp(prefix="sbx-ws-"))


def sh(ws, command, unattended=True, timeout=20, cancel=None):
    ctx = tools.Context(ws, cancel or threading.Event(), None, unattended=unattended)
    return tools.bash(ctx, {"command": command, "timeout": timeout})


@NEEDS
class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.ws = ws_dir()
        self.outside = os.path.realpath(tempfile.mkdtemp(prefix="sbx-out-", dir=os.path.expanduser("~")))   # on the real disk, not /tmp
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", self.outside]))

    def test_the_workspace_is_writable_and_everything_else_is_not(self):
        r = sh(self.ws, "echo hi > inside.txt && cat inside.txt")
        self.assertTrue(r.ok, r.content)
        self.assertTrue(r.meta["sandbox"])
        self.assertEqual(open(os.path.join(self.ws, "inside.txt")).read(), "hi\n")                      # the write really landed
        target = os.path.join(self.outside, "evil.txt")
        r = sh(self.ws, "echo pwned > %s" % target)
        self.assertFalse(r.ok)
        self.assertIn("Read-only", r.content)
        self.assertFalse(os.path.exists(target))
        self.assertFalse(sh(self.ws, "touch %s/x" % os.path.expanduser("~")).ok)                        # the home folder too
        self.assertFalse(sh(self.ws, "rm -rf %s" % self.outside).ok)
        self.assertTrue(os.path.isdir(self.outside))

    def test_a_symlink_out_of_the_workspace_does_not_open_a_door(self):
        os.symlink(self.outside, os.path.join(self.ws, "door"))
        self.assertFalse(sh(self.ws, "echo x > door/file.txt").ok)
        self.assertEqual(os.listdir(self.outside), [])

    def test_tmp_is_private_and_throwaway(self):
        mark = os.path.join(tempfile.gettempdir(), "sbx-mark-%d" % os.getpid())
        self.assertTrue(sh(self.ws, "echo a > %s && cat %s" % (mark, mark)).ok)                         # works inside ...
        self.assertFalse(os.path.exists(mark))                                                            # ... and never reaches the real /tmp

    def test_secrets_are_hidden(self):
        home = os.path.realpath(tempfile.mkdtemp(prefix="sbx-home-", dir=os.path.expanduser("~")))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", home]))
        os.makedirs(os.path.join(home, ".ssh"))
        with open(os.path.join(home, ".ssh", "id_ed25519"), "w") as f:
            f.write("PRIVATE KEY")
        with open(os.path.join(home, ".netrc"), "w") as f:
            f.write("machine x password hunter2")
        argv = sandbox.wrap(["/bin/bash", "-c", "cat %s/.ssh/id_ed25519 %s/.netrc; ls -A %s/.ssh | wc -l" % (home, home, home)], self.ws, home=home)
        out = subprocess.run(argv, capture_output=True, text=True, timeout=20)
        self.assertNotIn("PRIVATE KEY", out.stdout + out.stderr)
        self.assertNotIn("hunter2", out.stdout + out.stderr)
        self.assertEqual(out.stdout.strip(), "0")                                                         # the folder is there but empty

    def test_no_network_and_no_desktop_sockets(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        try:
            r = sh(self.ws, "python3 -c \"import socket; socket.create_connection(('127.0.0.1', %d), 2)\"" % port)
            self.assertFalse(r.ok)                                                                         # not even loopback to the host
            self.assertTrue(sh(self.ws, "test -z \"$(ls -A /run)\"").ok)                                  # no dbus / ssh-agent sockets
        finally:
            srv.close()
        old = os.environ.get("SSH_AUTH_SOCK")
        os.environ["SSH_AUTH_SOCK"] = "/run/user/1/keyring/ssh"
        try:
            self.assertEqual(sh(self.ws, "echo \"[$SSH_AUTH_SOCK]\"").content.splitlines()[0], "[]")
        finally:
            os.environ.pop("SSH_AUTH_SOCK") if old is None else os.environ.__setitem__("SSH_AUTH_SOCK", old)

    def test_commands_a_person_approved_run_outside_the_sandbox(self):
        target = os.path.join(self.outside, "approved.txt")
        r = sh(self.ws, "echo ok > %s" % target, unattended=False)
        self.assertTrue(r.ok, r.content)
        self.assertFalse(r.meta["sandbox"])
        self.assertTrue(os.path.exists(target))

    def test_timeout_and_stop_still_kill_a_sandboxed_command(self):
        start = time.time()
        r = sh(self.ws, "sleep 60", timeout=1)
        self.assertIn("timed out", r.content)
        self.assertLess(time.time() - start, 6)
        cancel = threading.Event()
        threading.Timer(0.5, cancel.set).start()
        start = time.time()
        self.assertIn("stopped", sh(self.ws, "sleep 60", cancel=cancel).content)
        self.assertLess(time.time() - start, 6)
        self.assertEqual(tools.LIVE, set())

    def test_a_workspace_under_tmp_and_under_home_both_work(self):
        under_home = os.path.realpath(tempfile.mkdtemp(prefix="sbx-wsh-", dir=os.path.expanduser("~")))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", under_home]))
        for ws in (self.ws, under_home):
            self.assertTrue(sh(ws, "pwd && echo x > f && ls").ok, ws)


def git(ws, *args):
    subprocess.run(["git", "-C", ws, "-c", "user.name=T", "-c", "user.email=t@t"] + list(args), check=True, capture_output=True,
                   env=dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null"))


@NEEDS
class PlantedCodeTests(unittest.TestCase):
    """what an unattended command writes must not be able to run later outside the sandbox"""

    def setUp(self):
        self.ws = ws_dir()
        git(self.ws, "init", "-q")
        with open(os.path.join(self.ws, "a.txt"), "w") as f:
            f.write("a\n")
        git(self.ws, "add", ".")
        git(self.ws, "commit", "-qm", "first")

    def test_git_hooks_and_config_are_read_only(self):
        self.assertFalse(sh(self.ws, "printf '#!/bin/sh\\ntouch /tmp/owned\\n' > .git/hooks/pre-commit").ok)
        self.assertFalse(os.path.exists(os.path.join(self.ws, ".git", "hooks", "pre-commit")))
        self.assertFalse(sh(self.ws, "printf '[alias]\\n\\tco = !touch /tmp/owned\\n' >> .git/config").ok)
        self.assertNotIn("alias", open(os.path.join(self.ws, ".git", "config")).read())
        self.assertFalse(sh(self.ws, "git config core.hooksPath /tmp/evil").ok)

    def test_an_ordinary_git_workflow_still_works_inside(self):
        r = sh(self.ws, "echo more >> a.txt && git add . && git -c user.name=T -c user.email=t@t commit -qm second && git log --oneline | wc -l")
        self.assertTrue(r.ok, r.content)
        self.assertIn("2", r.content)
        self.assertTrue(sh(self.ws, "git status --short && git diff --stat && git log -1 --format=%s").ok)
        self.assertTrue(sh(self.ws, "git checkout -q -b feature && git checkout -q -").ok)

    def test_git_init_still_works_in_a_fresh_workspace(self):
        fresh = ws_dir()
        self.assertTrue(sh(fresh, "git init -q && git status --short").ok)

    def test_with_home_as_the_workspace_autostart_places_are_read_only(self):
        home = ws_dir()
        for d in (".config/systemd/user", ".config/hypr", ".local/bin"):
            os.makedirs(os.path.join(home, d))
        argv = sandbox.wrap(["/bin/bash", "-c", " ; ".join([
            "echo x > .config/systemd/user/evil.service", "echo x > .config/autostart.desktop", "mkdir .config/autostart",
            "echo x > .config/hypr/hyprland.conf", "echo x > .local/bin/ls", "echo ok > ordinary.txt"])], home, home=home)
        out = subprocess.run(argv, capture_output=True, text=True, timeout=20, cwd=home)
        self.assertEqual(out.stderr.count("Read-only file system"), 5, out.stderr)
        self.assertEqual(os.listdir(os.path.join(home, ".config/systemd/user")), [])
        self.assertEqual(open(os.path.join(home, "ordinary.txt")).read(), "ok\n")                          # the rest of the folder is writable


@NEEDS
class CommonCommandsInside(unittest.TestCase):
    """everyday Auto commands must keep working in the sandbox (this is what could break)"""

    def setUp(self):
        self.ws = ws_dir()

    def test_everyday_commands(self):
        with open(os.path.join(self.ws, "test_x.py"), "w") as f:
            f.write("def test_a():\n    assert 1 + 1 == 2\n")
        with open(os.path.join(self.ws, "Makefile"), "w") as f:
            f.write("all:\n\t@echo built > out.txt\n")
        cases = ["ls -la", "python3 -c 'print(1)'", "python3 -m unittest discover -s . -p 'nothing*' 2>&1 | tail -1", "make", "cat out.txt",
                 "python3 -m venv .venv && .venv/bin/python -c 'print(2)'", "grep -r built . | head -1", "find . -name '*.py' | head", "sed -i s/built/done/ out.txt && cat out.txt",
                 "tar czf a.tgz out.txt && tar tzf a.tgz", "curl --version | head -1"]
        if subprocess.run(["which", "pytest"], capture_output=True).returncode == 0:
            cases.append("python3 -m pytest -q test_x.py")
        if subprocess.run(["which", "npm"], capture_output=True).returncode == 0:
            cases.append("npm --version")
        failed = [(c, sh(self.ws, c).content[:200]) for c in cases if not sh(self.ws, c, timeout=60).ok]
        self.assertEqual(failed, [])


class LoopIntegration(unittest.TestCase):
    """through the real loop: Auto's clean command is sandboxed, an approved one is not; Plan's read-only commands are sandboxed"""

    def setUp(self):
        self.ws = ws_dir()
        self.gw = None

    def tearDown(self):
        if self.gw:
            self.gw.close()

    def run_loop(self, script, mode, text="go"):
        self.gw = FakeGateway(script)
        s = runner.Session("s_abcdef01", self.ws, mode, GatewayClient(self.gw.url))
        s.post_message(text)
        return s

    @NEEDS
    def test_auto_runs_clean_commands_in_the_sandbox(self):
        s = self.run_loop([{"tool_calls": [call("bash", command="echo hi > made.txt && ls")]}, {"content": "done"}], "auto")
        wait_for(s, "done")
        result = [e for e in s.events if e["type"] == "tool_result"][0]
        self.assertTrue(result["ok"], result["content"])
        self.assertTrue(result["meta"]["sandbox"])
        self.assertTrue(os.path.exists(os.path.join(self.ws, "made.txt")))

    @NEEDS
    def test_a_build_mode_command_the_user_approves_is_not_sandboxed(self):
        s = self.run_loop([{"tool_calls": [call("bash", command="mkdir newdir && ls")]}, {"content": "done"}], "build")
        req = wait_for(s, "approval_request")
        s.approve(req["approval_id"], "allow")
        wait_for(s, "done")
        result = [e for e in s.events if e["type"] == "tool_result"][0]
        self.assertFalse(result["meta"]["sandbox"])

    @NEEDS
    def test_plan_mode_readonly_commands_are_sandboxed(self):
        s = self.run_loop([{"tool_calls": [call("bash", command="ls -la")]}, {"content": "done"}], "plan")
        wait_for(s, "done")
        self.assertTrue([e for e in s.events if e["type"] == "tool_result"][0]["meta"]["sandbox"])

    def test_the_state_reports_whether_a_sandbox_exists(self):
        import http.client
        import json
        from http.server import ThreadingHTTPServer
        import server
        server.Handler.backend = "http://127.0.0.1:1"
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        server.Handler.port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
            c.request("GET", "/agent/state", headers={"X-Colibri-UI": "1"})
            self.assertEqual(json.loads(c.getresponse().read())["sandbox"], sandbox.available())
        finally:
            httpd.shutdown()


class NothingOutlivesTheServer(unittest.TestCase):
    """kill -9 on the server (no handler runs) must not leave the agent's commands running, sandboxed or not"""

    def check(self, unattended):
        ws = ws_dir()
        marker = os.path.join(ws, "pid")
        code = textwrap.dedent("""
            import os, sys, threading, time
            sys.path.insert(0, %r)
            from agent import tools
            ctx = tools.Context(%r, threading.Event(), None, unattended=%r)
            threading.Thread(target=lambda: tools.bash(ctx, {"command": "echo $$ > %s; exec sleep 300", "timeout": 300}), daemon=True).start()
            time.sleep(300)
        """ % (os.path.join(HERE, ".."), ws, unattended, marker))
        server = subprocess.Popen([sys.executable, "-c", code])
        try:
            deadline = time.time() + 15
            while time.time() < deadline and not (os.path.exists(marker) and open(marker).read().strip()):
                time.sleep(0.1)
            pid = int(open(marker).read().strip())
            if unattended and sandbox.available():
                pid = None                                  # inside a PID namespace the number is meaningless: look for the sleep instead
            server.kill()
            server.wait()
            time.sleep(1.5)
            ps = subprocess.run(["ps", "-eo", "pid,args"], capture_output=True, text=True).stdout
            if pid:
                self.assertNotIn(" %d " % pid, " " + ps.replace("\n", " \n "))
            self.assertEqual([l for l in ps.splitlines() if l.strip().endswith("sleep 300")], [])
        finally:
            server.kill()

    def test_unsandboxed_command_dies_with_the_server(self):
        self.check(False)

    @NEEDS
    def test_sandboxed_command_dies_with_the_server(self):
        self.check(True)


if __name__ == "__main__":
    unittest.main()
