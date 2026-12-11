"""bubblewrap sandbox for shell commands that run WITHOUT a person approving them (Plan/Build read-only commands, Auto's clean ones).

Inside: the whole filesystem is read-only except the workspace and a private /tmp; the user's secrets (ssh/gpg/cloud keys, shell
startup files, colibri's own config and saved sessions) are hidden; /run (desktop and ssh-agent sockets) is empty; the network is
off; processes live in their own PID namespace and die with the server, even if the server is killed with -9.

A command the user approved by hand runs outside it (that is what approving means: it may need ~/.cargo, the network ...).
If bwrap is missing or cannot start, `available()` is False and commands run as before (the classifier is then the only guard).
"""
import os
import shutil
import subprocess
import tempfile

from . import permissions

BWRAP = shutil.which("bwrap")
_probe = {}
AUTOSTART = (".config", ".local", "bin")                  # services, autostart entries, window-manager configs, ~/.local/bin all live here
STRIP_ENV = ("SSH_AUTH_SOCK", "SSH_AGENT_PID", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "WAYLAND_DISPLAY", "DISPLAY",
             "GPG_AGENT_INFO", "XAUTHORITY")


def available():
    """True when bwrap can really start a sandbox here (user namespaces can be disabled): probed once"""
    if "ok" not in _probe:
        ok = False
        if BWRAP:
            try:
                ok = subprocess.run(wrap(["true"], tempfile.gettempdir()), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=10).returncode == 0
            except (OSError, subprocess.SubprocessError):
                ok = False
        _probe["ok"] = ok
    return _probe["ok"]


def hidden(home):
    """(directories to empty, files to blank) under `home`, from the same list the permission layer asks about"""
    dirs, files = [], []
    for d in sorted(permissions.SENSITIVE_DIRS):
        p = os.path.join(home, d)
        if os.path.isdir(p):
            dirs.append(os.path.realpath(p))
    for name in sorted(permissions.SENSITIVE_FILES):
        p = os.path.join(home, name)
        if os.path.isfile(p):
            files.append(os.path.realpath(p))
    for extra in (permissions.APP_CONFIG, permissions.AGENT_DATA):
        if os.path.isdir(extra):
            dirs.append(extra)
    return dirs, files


def wrap(argv, workspace, net=False, home=None):
    """argv for running `argv` inside the sandbox with `workspace` writable"""
    ws = os.path.realpath(workspace)
    cmd = [BWRAP or "bwrap", "--die-with-parent", "--new-session", "--unshare-pid", "--unshare-ipc",
           "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/run", "--tmpfs", "/tmp", "--tmpfs", "/var/tmp"]
    if not net:
        cmd.append("--unshare-net")
    cmd += ["--bind", ws, ws]                                # after the tmpfs mounts: a workspace under /tmp stays visible
    # Code planted here would later run OUTSIDE the sandbox (the next approved `git commit`, the next login): keep it read-only
    for name in ("hooks", "config"):
        p = os.path.join(ws, ".git", name)
        if os.path.lexists(p):
            cmd += ["--ro-bind", p, p]
    home_real = os.path.realpath(home or permissions.HOME)
    if home_real == ws or home_real.startswith(ws + os.sep):  # the workspace holds the home folder: autostart places must not be writable
        for name in AUTOSTART:
            p = os.path.join(home_real, name)
            if os.path.isdir(p):
                cmd += ["--ro-bind", p, p]
    dirs, files = hidden(home_real)
    for d in dirs:
        if not (d == ws or ws.startswith(d + os.sep)):       # never blank the folder the agent is meant to work in
            cmd += ["--tmpfs", d]
    for f in files:
        cmd += ["--ro-bind", "/dev/null", f]
    return cmd + ["--chdir", ws, "--"] + list(argv)
