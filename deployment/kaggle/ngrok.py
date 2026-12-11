#!/usr/bin/env python3
"""Open (or close) the public ngrok address for the gate. Standard library only.

    NGROK_AUTHTOKEN=... python3 ngrok.py start [--port 8090] [--domain my-name.ngrok-free.app]
    python3 ngrok.py status | stop

`start` downloads the ngrok program once, starts it IN THE BACKGROUND (own session, so it survives the shell that started it), waits for the
public HTTPS address, checks it through the tunnel, prints it, and returns. The authtoken is read from the environment, written to a 0600 config
file in the work folder and never put on a command line or printed. With --domain (every free ngrok account has one static domain) the
address is known in advance and is the same every time.
"""
import argparse
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

WORK = os.environ.get("COLIBRI_WORK") or "/tmp/colibri-work"
RUN = os.path.join(WORK, "run")
BIN = os.path.join(WORK, "bin", "ngrok")
CONF = os.path.join(RUN, "ngrok.yml")
LOG = os.path.join(WORK, "logs", "ngrok.log")
URLFILE = os.path.join(RUN, "ngrok.url")
PIDFILE = os.path.join(RUN, "ngrok.pid")
API = "http://127.0.0.1:4040/api/tunnels"
HINTS = {"ERR_NGROK_105": "the authtoken is not valid: copy it again from dashboard.ngrok.com (Getting Started, Your Authtoken)",
         "ERR_NGROK_4018": "the authtoken is missing or wrong (use the tunnel authtoken, not an API key)",
         "ERR_NGROK_108": "your ngrok account allows one tunnel session at a time: stop the other one (dashboard.ngrok.com, Agents)",
         "ERR_NGROK_334": "that domain is already in use by another running tunnel: stop it first",
         "ERR_NGROK_314": "that domain is not available to your account (dashboard.ngrok.com, Domains)"}


def say(*a):
    print(*a, flush=True)


def download():
    if os.access(BIN, os.X_OK):
        return
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower())
    if not arch:
        sys.exit("ngrok.py: no ngrok build for this CPU (%s)" % platform.machine())
    url = "https://bin.equinox.io/c/bNyj1mQVY4c/ngrok-v3-stable-linux-%s.tgz" % arch
    say("downloading ngrok ...")
    os.makedirs(os.path.dirname(BIN), exist_ok=True)
    with tempfile.TemporaryDirectory() as t:
        tgz = os.path.join(t, "ngrok.tgz")
        urllib.request.urlretrieve(url, tgz)
        with tarfile.open(tgz) as f:
            member = next((m for m in f.getmembers() if os.path.basename(m.name) == "ngrok" and m.isfile()), None)
            if member is None:
                sys.exit("ngrok.py: the download did not contain ngrok")
            with f.extractfile(member) as src, open(BIN, "wb") as dst:
                shutil.copyfileobj(src, dst)
    os.chmod(BIN, 0o755)


def running_pid():
    try:
        pid = int(open(PIDFILE).read())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def tunnel_url(timeout):
    end = time.time() + timeout
    while time.time() < end:
        try:
            d = json.loads(urllib.request.urlopen(API, timeout=3).read())
            for t in d.get("tunnels", []):
                if t.get("public_url", "").startswith("https://"):
                    return t["public_url"]
        except (OSError, ValueError):
            pass
        time.sleep(1.5)
    return None


def log_tail(n=12):
    try:
        return [re.sub(r"authtoken[^ ,\"]*", "authtoken=<hidden>", l.rstrip()) for l in open(LOG).readlines()[-n:]]
    except OSError:
        return []


def explain():
    text = "\n".join(log_tail(60))
    for code, hint in HINTS.items():
        if code in text:
            return "%s: %s" % (code, hint)
    return None


def check_through_tunnel(url):
    req = urllib.request.Request(url + "/healthz", headers={"ngrok-skip-browser-warning": "1", "User-Agent": "colibri-ngrok-check"})
    try:
        return urllib.request.urlopen(req, timeout=15).status
    except urllib.error.HTTPError as e:
        return e.code
    except OSError:
        return None


def start(args):
    token = os.environ.get("NGROK_AUTHTOKEN", "").strip()
    if not token:
        sys.exit("ngrok.py: NGROK_AUTHTOKEN is not set (on Kaggle: add it as a Secret named NGROK_AUTHTOKEN, then attach it to the notebook)")
    if running_pid():
        url = open(URLFILE).read().strip() if os.path.exists(URLFILE) else None
        if url:
            say("ngrok is already running:", url)
            return 0
    for d in (RUN, os.path.dirname(LOG)):
        os.makedirs(d, exist_ok=True)
    download()
    fd = os.open(CONF, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write('version: "3"\nagent:\n  authtoken: %s\n  web_addr: 127.0.0.1:4040\n' % token)
    help_text = subprocess.run([BIN, "http", "--help"], capture_output=True, text=True).stdout
    cmd = [BIN, "http", "--config", CONF, "--log", "stdout", "--log-format", "json", "127.0.0.1:%d" % args.port]
    if args.domain:
        cmd += (["--url", "https://" + args.domain] if "--url" in help_text else ["--domain", args.domain])
    with open(LOG, "w") as lf:
        p = subprocess.Popen(cmd, stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    open(PIDFILE, "w").write(str(p.pid))
    url = tunnel_url(60)
    if not url:
        why = explain()
        say("ngrok did not give an address.", why or "")
        for l in log_tail():
            say("  " + l)
        stop()
        return 1
    open(URLFILE, "w").write(url)
    code = check_through_tunnel(url)
    say("\nPUBLIC ADDRESS: " + url)
    say("through the tunnel the gate answered: %s" % ("ok" if code == 200 else "status %s (the app may still be starting)" % code))
    say("ngrok's free plan shows a one-time 'Visit Site' page before the login: that is normal.")
    return 0


def stop():
    pid = running_pid()
    if pid:
        try:
            os.killpg(pid, signal.SIGTERM)
        except OSError:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
    for f in (PIDFILE, URLFILE):
        try:
            os.remove(f)
        except OSError:
            pass
    say("ngrok stopped")


def status():
    pid = running_pid()
    url = open(URLFILE).read().strip() if os.path.exists(URLFILE) else None
    say("ngrok: %s%s" % ("running" if pid else "not running", " at " + url if url and pid else ""))
    return 0 if pid else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("action", choices=["start", "stop", "status"])
    ap.add_argument("--port", type=int, default=int(os.environ.get("COLIBRI_PORT", "8090")))
    ap.add_argument("--domain", default=os.environ.get("NGROK_DOMAIN", ""))
    a = ap.parse_args(argv)
    if a.domain and not re.fullmatch(r"[A-Za-z0-9.-]{3,100}", a.domain):
        sys.exit("ngrok.py: that is not a domain name")
    return {"start": lambda: start(a), "stop": lambda: stop() or 0, "status": status}[a.action]()


if __name__ == "__main__":
    sys.exit(main())
