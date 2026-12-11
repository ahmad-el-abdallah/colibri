#!/usr/bin/python3
"""colibri-app: a small native window around colibri's chat UI.

Starts `coli web` (or attaches to one already running), shows the chat in a
WebKit window, and stops the service it started when the window closes.
Config: ~/.config/colibri-app/config.json (created on first run).
"""
import atexit
import ctypes
import json
import os
import signal
import socket
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path

os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")  # Wayland protocol error otherwise

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import GLib, Gtk, WebKit2  # noqa: E402

HOME = Path.home()
CONF = HOME / ".config/colibri-app/config.json"
DATA = HOME / ".local/share/colibri-app"
LOG = DATA / "server.log"
SETUP_STATUS = DATA / "setup.status"   # install.sh writes: running | ok | failed
SETUP_URL = "https://raw.githubusercontent.com/ahmad-el-abdallah/colibri/main/install.sh"


def find_coli():
    for p in (HOME / "colibri/c/coli", HOME / "Documents/colibri/c/coli"):
        if p.exists():
            return str(p)
    return str(HOME / "colibri/c/coli")


DEFAULTS = {
    "coli": find_coli(),
    "model": str(HOME / "colibri-models/qwen4-uncensored.colibri"),
    # what the "Set up / repair" button runs (in a terminal, so sudo can ask for a password)
    "setup_cmd": ('for d in "$HOME/colibri" "$HOME/Documents/colibri"; do '
                  'if [ -x "$d/install.sh" ]; then exec "$d/install.sh"; fi; done; '
                  f'curl -fsSL {SETUP_URL} | bash'),
    "vram": 8,
    "ctx": 16384,
    "ram": 9,
    "api_port": 8100,
    "ui_port": 8890,
    "env": {
        "CUDA_HOME": "/opt/cuda",
        "COLI_CUDA_CHAIN_POOL_GB": "1.5",
    },
    "extra_args": [],
    # per-model settings over the defaults above, e.g. {"/home/me/colibri-models/big": {"vram": 7, "ctx": 8192, "ram": 8,
    # "env": {"COLI_CUDA_CHAIN_POOL_GB": "1.0"}}}; the model picker (a model switch) uses them too (ui/model_profiles.py)
    "models": {},
}

PAGE = """<html><body style="margin:0;height:100vh;display:flex;align-items:center;
justify-content:center;background:#16161a;color:#ddd;font-family:sans-serif">
<div style="text-align:center;max-width:560px;padding:24px"><h2 style="font-weight:500">%s</h2>
<p style="color:#999;white-space:pre-wrap;font-size:13px;text-align:left">%s</p></div>
</body></html>"""


def load_config():
    cfg = json.loads(json.dumps(DEFAULTS))
    try:
        user = json.loads(CONF.read_text())
        env = user.pop("env", {})
        cfg.update(user)
        cfg["env"].update(env)
    except FileNotFoundError:
        CONF.parent.mkdir(parents=True, exist_ok=True)
        CONF.write_text(json.dumps(DEFAULTS, indent=2) + "\n")
    except (OSError, ValueError) as e:
        print(f"colibri-app: ignoring bad config {CONF}: {e}")
    return cfg


def die_with_parent():
    """Child gets SIGTERM if this app dies (even kill -9), so no orphaned engine."""
    ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG


def port_free(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def next_free(port):
    while not port_free(port):
        port += 1
    return port


def health(port):
    """'ok', 'loading' or None (nothing answering)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
            return "ok" if json.load(r).get("status") == "ok" else "loading"
    except urllib.error.HTTPError as e:
        return "loading" if e.code == 503 else None
    except Exception:
        return None


def with_profile(cmd, env, cfg):
    """cmd and env with the settings of the configured model's profile (ui/model_profiles.py of the same tree); unchanged if unavailable"""
    try:
        import importlib.util
        path = Path(cfg["coli"]).resolve().parent.parent / "ui" / "model_profiles.py"
        spec = importlib.util.spec_from_file_location("model_profiles", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.apply(cmd, env, cfg["model"], cfg=cfg)
    except Exception as e:   # noqa: BLE001 - starting must not depend on it
        print(f"colibri-app: no per-model settings applied: {e}")
        return cmd, env


def ui_up(port):
    """the chat page answers on this port"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1) as r:
            return r.status == 200
    except Exception:
        return False


def ui_server_path(coli):
    """ui/server.py of the tree the configured coli belongs to (coli is <tree>/c/coli), or None"""
    p = Path(coli).resolve().parent.parent / "ui" / "server.py"
    return p if p.exists() else None


def start_ui(coli, api, ui, env, log, parent_pid=None):
    """Start the chat page's server by hand, as a child of this app (which it follows: --exit-with-parent). Needed when the engine is up
    but its chat page is not: a model switch made from the page can end it, and then the window only shows "connection refused".
    Returns the Popen, or None when there is no ui/server.py to start."""
    server = ui_server_path(coli)
    if server is None:
        return None
    return subprocess.Popen(["/usr/bin/python3", str(server), "--host", "127.0.0.1", "--port", str(ui), "--backend", f"http://127.0.0.1:{api}",
                             "--exit-with-parent", str(parent_pid or os.getpid())],
                            env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, preexec_fn=die_with_parent)


class App:
    def __init__(self):
        self.cfg = load_config()
        self.proc = None
        self.api = self.cfg["api_port"]
        self.ui = self.cfg["ui_port"]
        self.stopping = False
        self.started_by_us = False
        self.ui_proc = None                  # a chat-page server this app started itself (see start_ui)
        self.ui_tries = 0
        self.env = dict(os.environ)
        self.env.update({k: str(v) for k, v in self.cfg["env"].items()})
        cuda = self.env.get("CUDA_HOME")
        if cuda:
            self.env["PATH"] = f"{cuda}/bin:{self.env.get('PATH', '')}"

        self.win = Gtk.Window(title="Colibri")
        self.win.set_default_size(1100, 760)
        # Persistent storage: chats, settings and dismissed dialogs live in localStorage,
        # which a default WebView would drop at every launch.
        web = DATA / "webdata"
        mgr = WebKit2.WebsiteDataManager(base_data_directory=str(web / "data"),
                                         base_cache_directory=str(web / "cache"))
        self.view = WebKit2.WebView.new_with_context(WebKit2.WebContext.new_with_website_data_manager(mgr))
        self.view.connect("load-failed", self.on_load_failed)
        self.win.add(self.view)
        self.win.connect("delete-event", self.on_close)
        bar = Gtk.HeaderBar(show_close_button=True, title="Colibri")
        self.setup_btn = Gtk.Button(label="Set up / repair")
        self.setup_btn.set_tooltip_text("Install or repair colibri: CUDA check, build, model, menu entry")
        self.setup_btn.connect("clicked", lambda *_: self.run_setup())
        bar.pack_start(self.setup_btn)
        self.win.set_titlebar(bar)
        self.show("Starting colibri", "")
        self.win.show_all()

        try:
            from gi.repository import GLibUnix  # newer PyGObject; unix_signal_add is deprecated
            add_signal = GLibUnix.signal_add
        except ImportError:
            add_signal = GLib.unix_signal_add
        for sig in (signal.SIGINT, signal.SIGTERM):
            add_signal(GLib.PRIORITY_HIGH, int(sig), self.on_signal)
        atexit.register(self.kill_group)

        self.start_service()
        GLib.timeout_add(1000, self.poll)

    # --- page helpers ---------------------------------------------------
    def show(self, title, body):
        esc = lambda t: t.replace("&", "&amp;").replace("<", "&lt;")
        self.view.load_html(PAGE % (esc(title), esc(body)), "about:blank")

    # --- service lifecycle ----------------------------------------------
    def missing(self):
        c = self.cfg
        gone = [p for p in (c["coli"], c["model"]) if not os.path.exists(p)]
        return gone

    def run_setup(self):
        """Run the installer in a terminal (sudo needs a password), then start colibri."""
        if getattr(self, "setting_up", False):
            return
        self.setting_up = True
        self.setup_btn.set_sensitive(False)
        DATA.mkdir(parents=True, exist_ok=True)
        SETUP_STATUS.write_text("running\n")
        self.show("Setting up colibri…", "A terminal window opened: follow it there\n"
                  "(it may ask for your password to install CUDA).\nThis page continues by itself when it finishes.")
        # The wrapper always leaves ok/failed in the status file: pipefail so a failed `curl | bash`
        # counts, and a trap so closing the terminal mid-run counts as failed too.
        st = str(SETUP_STATUS)
        wrapper = (f'trap \'echo failed > "{st}"\' HUP TERM; set -o pipefail; ( {self.cfg["setup_cmd"]} ); rc=$?; '
                   f'[ "$(cat "{st}" 2>/dev/null)" = running ] && {{ [ $rc -eq 0 ] && echo ok > "{st}" || echo failed > "{st}"; }}; '
                   'echo; read -rp "Press Enter to close. "')
        try:
            self.setup_proc = subprocess.Popen(["xdg-terminal-exec", "bash", "-lc", wrapper],
                                               start_new_session=True)
        except OSError as e:
            self.setting_up = False
            self.setup_btn.set_sensitive(True)
            self.show("Could not open a terminal", str(e))
            return
        GLib.timeout_add(2000, self.poll_setup)

    def poll_setup(self):
        if self.stopping:
            return False
        try:
            state = SETUP_STATUS.read_text().strip()
        except OSError:
            state = "running"
        proc = getattr(self, "setup_proc", None)
        if state == "running" and proc is not None and proc.poll() not in (None, 0):
            state = "failed"   # the terminal itself failed or was killed before the installer wrote a result
        if state == "running":
            return True
        self.setting_up = False
        self.setup_btn.set_sensitive(True)
        self.cfg = load_config()
        if state == "ok":
            self.start_service()   # the 1 s poll started in __init__ is still running
        else:
            self.show("Setup did not finish", "See the terminal output, then press Set up / repair to try again.\n"
                      f"Log: {DATA / 'install.log'}")
        return False

    def start_service(self):
        gone = self.missing()
        if gone:
            self.show("Colibri is not set up on this machine",
                      "Missing:\n  " + "\n  ".join(gone) + "\n\nPress “Set up / repair” (top left).")
            return
        if health(self.api):
            self.show("Attaching to the running colibri…", "")
            return  # attach: never stop what we did not start
        self.api = next_free(self.api)
        self.ui = next_free(self.ui)
        c = self.cfg
        cmd = [c["coli"], "web", "--model", c["model"], "--vram", str(c["vram"]),
               "--ctx", str(c["ctx"]), "--ram", str(c["ram"]),
               "--port", str(self.api), "--ui-port", str(self.ui),
               "--no-browser", *map(str, c["extra_args"])]
        DATA.mkdir(parents=True, exist_ok=True)
        self.log = open(LOG, "w")
        cmd, run_env = with_profile(cmd, self.env, c)
        try:
            self.proc = subprocess.Popen(cmd, env=run_env, stdout=self.log,
                                         stderr=subprocess.STDOUT,
                                         stdin=subprocess.DEVNULL,
                                         start_new_session=True,
                                         preexec_fn=die_with_parent)
        except OSError as e:
            self.show("Could not start colibri", f"{e}\n\n{' '.join(cmd)}")
            return
        self.started_by_us = True
        self.show("Loading the model…", "The first start reads about 8 GB; this takes a minute.")

    def poll(self):
        if self.stopping:
            return False
        if self.proc is not None and self.proc.poll() is not None:
            tail = ""
            try:
                tail = "".join(LOG.read_text(errors="replace").splitlines(True)[-12:])
            except OSError:
                pass
            self.show(f"colibri stopped (exit {self.proc.returncode})", tail)
            return False
        if health(self.api) == "ok":
            if not ui_up(self.ui):
                self.revive_ui()
                return self.ui_tries <= 5    # asked again a second later until the page answers; after giving up, stop redrawing the message
            self.ui_tries = 0
            self.view.load_uri(f"http://127.0.0.1:{self.ui}/")
            return False
        return True

    def revive_ui(self):
        """the engine is up and its chat page is not: start the page's server (a few tries), say so meanwhile"""
        if self.ui_proc is not None and self.ui_proc.poll() is None:
            return                           # started, still coming up
        self.ui_tries += 1
        if self.ui_tries > 5:
            self.show("colibri's chat page does not start",
                      f"The engine answers on port {self.api}, but nothing answers on port {self.ui} and starting the page's server did not help.\n\n"
                      f"Press “Set up / repair”, or close this window and open it again.\nLog: {LOG}")
            return
        self.show("Starting colibri's chat page…", "The engine is running; its chat page was not.")
        try:
            DATA.mkdir(parents=True, exist_ok=True)
            self.ui_proc = start_ui(self.cfg["coli"], self.api, self.ui, self.env, open(DATA / "ui.log", "w"))
        except OSError as e:
            self.ui_proc = None
            print(f"colibri-app: cannot start the chat page: {e}")

    def on_load_failed(self, view, event, uri, error):
        """the page itself could not be loaded (connection refused): bring it back and try again"""
        if not self.stopping and uri.startswith(f"http://127.0.0.1:{self.ui}"):
            GLib.timeout_add(1500, self.poll_again)
        return False

    def poll_again(self):
        self.ui_tries = 0
        GLib.timeout_add(1000, self.poll)
        return False

    def kill_group(self):
        if self.ui_proc is not None and self.ui_proc.poll() is None:
            self.ui_proc.terminate()
        p = self.proc
        if p is None or p.poll() is not None:
            return
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(p.pid, sig)
            except ProcessLookupError:
                return
            try:
                p.wait(timeout=5)
                return
            except subprocess.TimeoutExpired:
                pass

    def stop_service(self):
        if self.started_by_us:
            try:
                subprocess.run([self.cfg["coli"], "stop", "--port", str(self.api)],
                               env=self.env, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=45)
            except (OSError, subprocess.TimeoutExpired):
                pass
            self.kill_group()
        GLib.idle_add(Gtk.main_quit)

    # --- closing ---------------------------------------------------------
    def on_close(self, *_):
        if self.stopping:
            return True
        self.stopping = True
        self.win.set_title("Colibri: stopping…")
        self.show("Stopping colibri…", "Freeing the model's memory.")
        threading.Thread(target=self.stop_service, daemon=True).start()
        return True  # keep the window until the service is down

    def on_signal(self):
        self.on_close()
        return False


if __name__ == "__main__":
    App()
    Gtk.main()
