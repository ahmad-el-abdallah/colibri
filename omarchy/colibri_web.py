#!/usr/bin/env python3
"""colibri-web: run Colibri as a web service on localhost (no window, no GTK, standard library only), for a server, a cloud machine, or a desktop.

    colibri-web start [--port 8090] [--no-wait]   start in the background; prints the address when it answers
    colibri-web run   [--port 8090]               the same, in the foreground (for systemd or a container); Ctrl+C / SIGTERM stops it
    colibri-web stop | status | logs [-n 50]

    colibri-web remote set [URL]      use a model on ANOTHER machine (for example the Kaggle notebook's address): saves its URL and key
    colibri-web remote show | clear
    colibri-web start --remote        the page and Colibri Code run HERE (your files, your commands, your approvals); only the model is remote

It reads the SAME settings as the desktop window, ~/.config/colibri-app/config.json (model, vram, ctx, ram, api_port, env, extra_args, and the
per-model profile of ui/model_profiles.py), so one setup serves both ways. The page is served on 127.0.0.1:8090 (key web_port in that file, or --port);
the engine's API stays on 127.0.0.1:<api_port>. Nothing here ever binds another address: to reach a remote machine, forward the port yourself
(for example ssh -L 8090:127.0.0.1:8090 host: use the same number on both ends, the page answers only to Host 127.0.0.1:8090 or localhost:8090).

In remote mode no local engine starts: `ui/server.py` is started on 127.0.0.1 pointed at the remote model with the key in its environment (never on a command line).
Every prompt, including the text of files Colibri Code reads, goes to that machine: the first time for an address you are asked to confirm (or pass --yes).

If an engine already answers on the API port (the desktop window's, or one you started) it is used as it is: only the page's server is started,
and `stop` stops only what this command started, never the engine it attached to. Log: ~/.local/share/colibri-app/web.log.
"""
import argparse
import getpass
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

WEB_PORT = 8090


def home():
    return Path(os.environ.get("HOME") or Path.home())


def paths():
    h = home()
    data = h / ".local/share/colibri-app"
    return {"conf": Path(os.environ.get("COLIBRI_CONFIG") or h / ".config/colibri-app/config.json"), "data": data, "log": data / "web.log", "state": data / "web.json"}


def find_coli():
    for p in (home() / "colibri/c/coli", home() / "Documents/colibri/c/coli", Path(__file__).resolve().parent.parent / "c/coli"):
        if p.exists():
            return str(p)
    return str(home() / "colibri/c/coli")


def defaults():
    # the same defaults as the desktop window (omarchy/colibri_app.py), so one config file serves both
    env = {"COLI_CUDA_CHAIN_POOL_GB": "1.5"}
    if Path("/opt/cuda").exists():
        env["CUDA_HOME"] = "/opt/cuda"
    return {"coli": find_coli(), "model": str(home() / "colibri-models/qwen4-uncensored.colibri"), "vram": 8, "ctx": 16384, "ram": 9,
            "api_port": 8100, "web_port": WEB_PORT, "env": env, "extra_args": [], "models": {}}


def load_config():
    cfg = defaults()
    try:
        user = json.loads(paths()["conf"].read_text())
        env = user.pop("env", {})
        cfg.update(user)
        cfg["env"].update(env)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        print("colibri-web: ignoring bad config %s: %s" % (paths()["conf"], e), file=sys.stderr)
    return cfg


def port_free(port):
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) != 0


def health(port):
    """'ok', 'loading' or None"""
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/health" % port, timeout=2) as r:
            return "ok" if json.load(r).get("status") == "ok" else "loading"
    except urllib.error.HTTPError as e:
        return "loading" if e.code == 503 else None
    except Exception:
        return None


def page_up(port):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def read_state():
    try:
        return json.loads(paths()["state"].read_text())
    except (OSError, ValueError):
        return None


def alive(pid):
    """running (a finished child that has not been collected yet, a zombie, does not count)"""
    try:
        os.kill(pid, 0)
    except (OSError, TypeError):
        return False
    try:
        with open("/proc/%d/stat" % pid) as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return True


def running():
    st = read_state()
    return st if st and alive(st.get("pid")) else None


def missing(cfg):
    gone = []
    if not Path(cfg["coli"]).exists():
        gone.append("the engine launcher %s" % cfg["coli"])
    if not (Path(cfg["model"]) / "config.json").exists():
        gone.append("the model %s" % cfg["model"])
    return gone


def with_profile(cmd, env, cfg):
    """cmd and env with the configured model's profile (ui/model_profiles.py of the same tree); unchanged if unavailable"""
    try:
        import importlib.util
        path = Path(cfg["coli"]).resolve().parent.parent / "ui" / "model_profiles.py"
        spec = importlib.util.spec_from_file_location("model_profiles", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.apply(cmd, env, cfg["model"], cfg=cfg)
    except Exception:   # noqa: BLE001 - starting must not depend on it
        return cmd, env


def build_command(cfg, api, web, attach):
    """the command and environment: `coli web` (engine + page), or just the page's server when an engine already answers"""
    env = dict(os.environ, **{k: str(v) for k, v in cfg["env"].items()})
    if attach:
        server = Path(cfg["coli"]).resolve().parent.parent / "ui" / "server.py"
        if not server.exists():
            raise OSError("%s is missing: cannot start the page's server" % server)
        return [sys.executable, str(server), "--host", "127.0.0.1", "--port", str(web), "--backend", "http://127.0.0.1:%d" % api], env
    cmd = [cfg["coli"], "web", "--model", cfg["model"], "--vram", str(cfg["vram"]), "--ctx", str(cfg["ctx"]), "--ram", str(cfg["ram"]),
           "--host", "127.0.0.1", "--port", str(api), "--ui-port", str(web), "--no-browser", *map(str, cfg["extra_args"])]
    return with_profile(cmd, env, cfg)


# ------------------------------------------------------------------ a model on another machine
MIN_KEY = 24
LOOPBACK = ("127.0.0.1", "localhost", "::1")


def key_path():
    return paths()["conf"].parent / "remote.key"


def read_raw_config():
    try:
        d = json.loads(paths()["conf"].read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write_raw_config(d):
    p = paths()["conf"]
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(d, indent=2) + "\n")
    os.replace(tmp, p)


def read_key():
    try:
        return key_path().read_text().strip()
    except OSError:
        return ""


def write_key(key):
    p = key_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key)
    os.chmod(p, 0o600)


def is_loopback(host):
    host = (host or "").lower().strip("[]")
    if host == "localhost":
        return True
    try:
        import ipaddress
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_url(url):
    u = urllib.parse.urlparse(url or "")
    if u.scheme not in ("https", "http") or not u.hostname or u.username or u.password or u.path not in ("", "/") or u.query or u.fragment:
        raise ValueError("give the address only, like https://my-name.ngrok-free.app")
    if u.scheme == "http" and not is_loopback(u.hostname):
        raise ValueError("only https:// addresses are accepted for another machine (http:// only for this one)")
    return "%s://%s" % (u.scheme, u.netloc)


def remote_health(url, key, timeout=20):
    """(status, text): the remote model's /health with the key; status None when it cannot be reached"""
    req = urllib.request.Request(url + "/health", headers={"Authorization": "Bearer " + key, "ngrok-skip-browser-warning": "1", "User-Agent": "colibri-web"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, ""
    except urllib.error.HTTPError as e:
        return e.code, ""
    except (OSError, ValueError) as e:
        return None, str(getattr(e, "reason", e))


def explain(status, why):
    if status == 200:
        return None
    if status == 401:
        return "that address answered, but it does not accept this key (wrong key, or the notebook has no COLIBRI_API_KEY)"
    if status == 429:
        return "too many wrong keys from here: wait a few minutes"
    if status in (502, 503):
        return "the address answers but the model is not ready (HTTP %d): is the notebook still starting?" % status
    if status == 404 or status == 403:
        return "that address is not a Colibri gateway with a model key (HTTP %d)" % status
    return "cannot reach it (%s): is the notebook running, and is the address right?" % (why or ("HTTP %s" % status))


def remote_set(args):
    cfg = read_raw_config()
    url = args.url or input("The remote model's address (for example https://my-name.ngrok-free.app): ").strip()
    try:
        url = check_url(url)
    except ValueError as e:
        print("colibri-web:", e, file=sys.stderr)
        return 2
    key = ""
    if args.key_file:
        try:
            key = Path(args.key_file).expanduser().read_text().strip()
        except OSError as e:
            print("colibri-web: cannot read the key file: %s" % e.strerror, file=sys.stderr)
            return 2
    key = key or os.environ.get("COLIBRI_REMOTE_KEY", "").strip() or getpass.getpass("The model API key (the same value as the COLIBRI_API_KEY secret; nothing is shown): ").strip()
    if len(key) < MIN_KEY:
        print("colibri-web: the key must be at least %d characters" % MIN_KEY, file=sys.stderr)
        return 2
    status, why = remote_health(url, key)
    problem = explain(status, why)
    if problem:
        print("colibri-web: not saved: " + problem, file=sys.stderr)
        return 3
    write_key(key)
    old = cfg.get("remote") if isinstance(cfg.get("remote"), dict) else {}
    cfg["remote"] = {"url": url, "confirmed": bool(old.get("confirmed") and old.get("url") == url)}
    write_raw_config(cfg)
    print("saved: %s answers with this key (key ...%s, kept in %s, mode 600)\nStart it with:  colibri-web start --remote" % (url, key[-4:], key_path()))
    return 0


def remote_show():
    r = read_raw_config().get("remote")
    key = read_key()
    if not isinstance(r, dict) or not r.get("url"):
        print("no remote model saved (colibri-web remote set <address>)")
        return 1
    mode = oct(key_path().stat().st_mode & 0o777) if key else "no key file"
    print("remote model: %s\nkey: %s (file %s, %s)\nconfirmed to send prompts there: %s" % (r["url"], "..." + key[-4:] if key else "MISSING", key_path(), mode, "yes" if r.get("confirmed") else "not yet"))
    return 0


def remote_clear():
    cfg = read_raw_config()
    cfg.pop("remote", None)
    write_raw_config(cfg)
    try:
        key_path().unlink()
    except OSError:
        pass
    print("remote model cleared (the key file is deleted; the key itself stays valid until you change the Kaggle secret)")
    return 0


def confirm_privacy(url, assume_yes):
    cfg = read_raw_config()
    r = cfg.get("remote") if isinstance(cfg.get("remote"), dict) else {}
    if r.get("confirmed") and r.get("url") == url:
        return True
    print("\nThe model runs on %s, not on this computer.\nColibri Code still edits your files and runs commands HERE, with your approvals,\n"
          "but every prompt, including the text of files it reads, is sent to that machine.\nUse Build mode (it asks before every command) and do not open secrets with it." % url)
    if not assume_yes:
        if not sys.stdin.isatty() or input("Send prompts there? [y/N] ").strip().lower() not in ("y", "yes"):
            print("not started (confirm with --yes or by answering y)", file=sys.stderr)
            return False
    cfg["remote"] = dict(r, url=url, confirmed=True)
    write_raw_config(cfg)
    return True


def launch_remote(args, foreground=False):
    p = paths()
    cfg = load_config()
    web = args.port or int(cfg.get("web_port") or WEB_PORT)
    raw = read_raw_config().get("remote")
    url, key = (raw or {}).get("url") if isinstance(raw, dict) else None, read_key()
    if not url or not key:
        print("no remote model saved: run  colibri-web remote set <address>  first", file=sys.stderr)
        return 3
    st = running()
    if st:
        print("colibri-web is already running: http://127.0.0.1:%d (pid %d, %s)" % (st["web_port"], st["pid"], st["mode"]))
        return 0
    if not port_free(web):
        print("port %d is already in use: stop what uses it, or choose another with --port" % web, file=sys.stderr)
        return 4
    server = Path(cfg["coli"]).resolve().parent.parent / "ui" / "server.py"
    if not server.exists():
        print("%s is missing: cannot start the page's server (run the installer)" % server, file=sys.stderr)
        return 3
    status, why = remote_health(url, key)
    problem = explain(status, why)
    if problem:
        print("colibri-web: not started: " + problem, file=sys.stderr)
        return 3
    if not confirm_privacy(url, getattr(args, "yes", False)):
        return 5
    env = dict(os.environ, COLI_API_KEY=key)                  # the key reaches the server through its environment, never a command line
    cmd = [sys.executable, str(server), "--host", "127.0.0.1", "--port", str(web), "--backend", url]
    p["data"].mkdir(parents=True, exist_ok=True)
    log = open(p["log"], "w")
    proc = subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    p["state"].write_text(json.dumps({"pid": proc.pid, "mode": "remote", "web_port": web, "api_port": None, "remote": url, "model": url, "started": int(time.time())}))
    print("Starting the page and Colibri Code here, with the model on %s" % url, flush=True)
    stopping = []

    def stop_now(*_):
        stopping.append(1)
        stop()
    if foreground:
        signal.signal(signal.SIGTERM, stop_now)
        signal.signal(signal.SIGINT, stop_now)
    t0 = time.time()
    while time.time() - t0 < 120:
        if stopping:
            return 0
        if proc.poll() is not None:
            print("the page's server stopped while starting (exit %s). Last log lines:" % proc.returncode, file=sys.stderr)
            tail(25)
            try:
                p["state"].unlink()
            except OSError:
                pass
            return 1
        if page_up(web):
            print("READY  http://127.0.0.1:%d   (model on %s)" % (web, urllib.parse.urlparse(url).hostname), flush=True)
            break
        time.sleep(0.5)
    else:
        print("the page did not answer within 120 s: see `colibri-web logs`", file=sys.stderr)
        return 1
    if foreground:
        while proc.poll() is None and not stopping:
            time.sleep(1)
        return 0 if stopping else (proc.returncode or 1)
    return 0


def launch(args, foreground=False):
    if getattr(args, "remote", False):
        return launch_remote(args, foreground)
    p = paths()
    cfg = load_config()
    web = args.port or int(cfg.get("web_port") or WEB_PORT)
    api = int(cfg["api_port"])
    st = running()
    if st:
        print("colibri-web is already running: http://127.0.0.1:%d (pid %d, %s)" % (st["web_port"], st["pid"], st["mode"]))
        return 0
    gone = missing(cfg)
    if gone:
        print("Colibri is not set up here. Missing:\n  " + "\n  ".join(gone) + "\nRun the installer (./install.sh --mode web), then try again.", file=sys.stderr)
        return 3
    if not port_free(web):
        print("port %d is already in use: stop what uses it, or choose another with --port (or web_port in %s)" % (web, p["conf"]), file=sys.stderr)
        return 4
    attach = health(api) == "ok"
    if not attach and not port_free(api):
        api += 1
        while not port_free(api):
            api += 1
        print("the API port %s is busy: using %d" % (cfg["api_port"], api))
    try:
        cmd, env = build_command(cfg, api, web, attach)
    except OSError as e:
        print("colibri-web:", e, file=sys.stderr)
        return 3
    p["data"].mkdir(parents=True, exist_ok=True)
    log = open(p["log"], "w")
    proc = subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    p["state"].write_text(json.dumps({"pid": proc.pid, "mode": "attached" if attach else "started", "web_port": web, "api_port": api, "model": cfg["model"], "started": int(time.time())}))
    print("%s the engine on port %d; the page will be at http://127.0.0.1:%d" % ("Using the running engine" if attach else "Starting", api, web), flush=True)
    stopping = []

    def stop_now(*_):
        stopping.append(1)
        stop()
    if foreground:
        signal.signal(signal.SIGTERM, stop_now)
        signal.signal(signal.SIGINT, stop_now)
    if getattr(args, "no_wait", False) and not foreground:
        return 0
    t0, limit = time.time(), 1500
    while time.time() - t0 < limit:
        if stopping:
            return 0
        if proc.poll() is not None:
            print("colibri stopped while starting (exit %s). Last log lines:" % proc.returncode, file=sys.stderr)
            tail(25)
            try:
                p["state"].unlink()
            except OSError:
                pass
            return 1
        if health(api) == "ok" and page_up(web):
            print("READY  http://127.0.0.1:%d" % web, flush=True)
            break
        time.sleep(0.5)
    else:
        print("it did not answer within %d s: see `colibri-web logs`" % limit, file=sys.stderr)
        return 1
    if foreground:
        while proc.poll() is None and not stopping:
            time.sleep(1)
        if not stopping:
            print("colibri exited (code %s)" % proc.returncode, file=sys.stderr)
            return proc.returncode or 1
    return 0


def stop():
    st = read_state()
    if not st:
        print("colibri-web is not running")
        return 0
    pid = st.get("pid")
    if alive(pid):
        for sig in (signal.SIGTERM,):
            try:
                os.killpg(pid, sig)
            except OSError:
                try:
                    os.kill(pid, sig)
                except OSError:
                    pass
        for _ in range(40):
            if not alive(pid):
                break
            time.sleep(0.25)
        if alive(pid):
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass
    if st.get("mode") == "started":                         # only an engine this command started: coli stop frees its port and memory
        cfg = load_config()
        try:
            subprocess.run([cfg["coli"], "stop", "--port", str(st.get("api_port") or cfg["api_port"])], capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        paths()["state"].unlink()
    except OSError:
        pass
    print("stopped (%s)" % {"started": "engine and page", "remote": "page only: there is no local engine in remote mode"}.get(st.get("mode"), "page only: the engine it attached to is untouched"))
    return 0


def status():
    st = running()
    cfg = load_config()
    if not st:
        print("colibri-web: not running")
        gone = missing(cfg)
        if gone:
            print("not set up: missing " + "; ".join(gone))
        return 1
    api, web = st["api_port"], st["web_port"]
    print("colibri-web: running (pid %d, %s) since %s" % (st["pid"], st["mode"], time.strftime("%H:%M:%S", time.localtime(st["started"]))))
    print("  page   http://127.0.0.1:%d  %s" % (web, "answers" if page_up(web) else "not answering yet"))
    if st.get("mode") == "remote":
        s2, why = remote_health(st["remote"], read_key(), 10)
        print("  model on %s  %s   (files and commands stay on this computer; prompts go there)" % (urllib.parse.urlparse(st["remote"]).hostname, "ready" if s2 == 200 else (explain(s2, why) or "")))
        st = dict(st, model=st["remote"])
    else:
        print("  engine port %d  %s" % (api, {"ok": "ready", "loading": "loading the model", None: "not answering"}[health(api)]))
    print("  model  %s" % st.get("model"))
    print("  log    %s" % paths()["log"])
    return 0


def tail(n):
    try:
        lines = paths()["log"].read_text(errors="replace").splitlines()
    except OSError:
        print("no log yet (%s)" % paths()["log"])
        return 1
    print("\n".join(lines[-n:]))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="colibri-web", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("start", "run"):
        sp = sub.add_parser(name)
        sp.add_argument("--port", type=int, default=0, help="the page's port (default 8090)")
        sp.add_argument("--no-wait", action="store_true", help="start returns at once, without waiting for the page")
        sp.add_argument("--remote", action="store_true", help="use the saved remote model (colibri-web remote set); no local engine")
        sp.add_argument("--yes", action="store_true", help="confirm that prompts may be sent to the remote model (first time for an address)")
    rp = sub.add_parser("remote")
    rsub = rp.add_subparsers(dest="rcmd", required=True)
    rs = rsub.add_parser("set")
    rs.add_argument("url", nargs="?", default="")
    rs.add_argument("--key-file", default="", help="read the key from this file (else COLIBRI_REMOTE_KEY, else a hidden prompt)")
    rsub.add_parser("show")
    rsub.add_parser("clear")
    sub.add_parser("stop")
    sub.add_parser("status")
    lp = sub.add_parser("logs")
    lp.add_argument("-n", type=int, default=50)
    a = ap.parse_args(argv)
    if a.cmd == "start":
        return launch(a)
    if a.cmd == "run":
        return launch(a, foreground=True)
    if a.cmd == "remote":
        return {"set": lambda: remote_set(a), "show": remote_show, "clear": remote_clear}[a.rcmd]()
    if a.cmd == "stop":
        return stop()
    if a.cmd == "status":
        return status()
    return tail(a.n)


if __name__ == "__main__":
    sys.exit(main())
