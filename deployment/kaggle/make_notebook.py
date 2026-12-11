#!/usr/bin/env python3
"""Writes notebooks/kaggle_gpu.ipynb (the notebook is generated so its structure can be tested: ui/tests/test_kaggle_notebook.py).

    python3 deployment/kaggle/make_notebook.py            # rewrite the notebook
    python3 deployment/kaggle/make_notebook.py --check    # exit 1 if the committed notebook is not what this would write
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "..", "notebooks", "kaggle_gpu.ipynb")

CELLS = [
# ------------------------------------------------------------------------------------------------------------------------------
("1 - Environment information", r'''
# Cell 1 - Environment information: what machine did Kaggle give this notebook?
import os, platform, shutil, subprocess, sys

def run(cmd):
    p = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    return (p.stdout + p.stderr).strip()

print("Python :", sys.version.split()[0], "on", platform.platform())
print("User   :", run("id -un"), "| cores:", os.cpu_count())
print("GPU    :\n" + (run("nvidia-smi --query-gpu=index,name,memory.total,driver_version --format=csv,noheader") or "none found: turn on a GPU in Settings > Accelerator"))
print("CUDA   :", run("nvcc --version | tail -1") or "nvcc not found (the engine will be built for the CPU)")
print("RAM    :", run("free -g | awk '/Mem:/{print $2\" GB total, \"$7\" GB available\"}'"))
du = shutil.disk_usage("/tmp")
print("Disk   : /tmp has %.0f GB free (the model goes here)" % (du.free / 1e9), "| /kaggle/working is limited to 20 GB and saved as output: nothing big goes there")
print("Internet:", "on" if run("curl -fsS -m 8 -o /dev/null -w '%{http_code}' https://huggingface.co").startswith("200") else "OFF: turn on Internet in Settings")
'''),
# ------------------------------------------------------------------------------------------------------------------------------
("2 - Clone the GitHub repository", r'''
# Cell 2 - Clone the GitHub repository (into /tmp, not /kaggle/working)
import os, subprocess

REPO_URL = "https://github.com/ahmad-el-abdallah/colibri"   # your fork: change it if you moved the project
REF = "main"                                                  # a branch, tag or commit
APP = "/tmp/colibri"

if os.path.isdir(APP + "/.git"):
    subprocess.run(["git", "-C", APP, "fetch", "--depth", "1", "origin", REF], check=True)
    subprocess.run(["git", "-C", APP, "checkout", "-q", "FETCH_HEAD"], check=True)
else:
    subprocess.run(["git", "clone", "--depth", "1", "--branch", REF, REPO_URL, APP], check=True)

for script in ("deployment/kaggle/start.sh", "deployment/kaggle/gate.py", "deployment/kaggle/ngrok.py"):
    os.chmod(os.path.join(APP, script), 0o755)
print(subprocess.run(["git", "-C", APP, "log", "--oneline", "-1"], capture_output=True, text=True).stdout.strip())
'''),
# ------------------------------------------------------------------------------------------------------------------------------
("3 - Dependencies", r'''
# Cell 3 - Dependencies: the project needs no Python packages. Only build tools, and only if they are missing.
# Kaggle's own CUDA / PyTorch are left exactly as they are (nothing is pip-installed or upgraded here).
import shutil, subprocess

need = {"git": "git", "curl": "curl", "make": "build-essential", "gcc": "build-essential", "python3": "python3"}
missing = sorted({pkg for tool, pkg in need.items() if shutil.which(tool) is None})
if missing:
    print("installing:", ", ".join(missing))
    subprocess.run("apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq " + " ".join(missing), shell=True, check=True)
else:
    print("nothing to install: git, curl, make, gcc and python3 are already here")
'''),
# ------------------------------------------------------------------------------------------------------------------------------
("4 - Configuration", r'''
# Cell 4 - Configuration. Secrets come from Kaggle Secrets (Add-ons > Secrets), never from this file.
#   NGROK_AUTHTOKEN  (required)  the tunnel authtoken from dashboard.ngrok.com
#   COLIBRI_PASSWORD (recommended) the password for the address; if missing, one is generated and printed (this notebook version keeps its output)
#   NGROK_DOMAIN     (optional)  your free static domain, e.g. my-name.ngrok-free.app: the address is then always the same
#   COLIBRI_API_KEY  (optional)  lets YOUR LAPTOP's Colibri use this model (Colibri Code then works on your local files); >= 24 characters
#   HF_TOKEN         (optional)  only for private Hugging Face models
import os

QUANT = "IQ2_XS"      # IQ2_XS (24 GB download, fastest) or IQ3_S (31 GB, better quality)
CTX = 16384           # context window: 8192, 16384, 32768 or 65536
GPU = "all"           # "all", "0" (one card) or "none"

def secret(name):
    try:
        from kaggle_secrets import UserSecretsClient
        return UserSecretsClient().get_secret(name)
    except Exception:
        return os.environ.get(name) or ""

for name in ("NGROK_AUTHTOKEN", "COLIBRI_PASSWORD", "COLIBRI_API_KEY", "NGROK_DOMAIN", "HF_TOKEN"):
    value = secret(name)
    if value:
        os.environ[name] = value

if not os.environ.get("NGROK_AUTHTOKEN"):
    raise SystemExit("NGROK_AUTHTOKEN is missing: add it under Add-ons > Secrets, attach it to this notebook, and run this cell again.")
os.environ.update(COLIBRI_QUANT=QUANT, COLIBRI_CTX=str(CTX), COLIBRI_GPU=GPU)
print("quant", QUANT, "| context", CTX, "| gpu", GPU)
print("NGROK_AUTHTOKEN: set | COLIBRI_PASSWORD:", "set" if os.environ.get("COLIBRI_PASSWORD") else "NOT set (one will be generated)",
      "| COLIBRI_API_KEY:", "set" if os.environ.get("COLIBRI_API_KEY") else "not set (the laptop-side model mode stays off)",
      "| NGROK_DOMAIN:", os.environ.get("NGROK_DOMAIN") or "not set (a random address)", "| HF_TOKEN:", "set" if os.environ.get("HF_TOKEN") else "not set")
'''),
# ------------------------------------------------------------------------------------------------------------------------------
("5 - Launch the application", r'''
# Cell 5 - Launch the application: build, download the model, start the engine, the page's server and the password gate.
# start.sh starts them in their own sessions and returns when everything answers, so this cell finishes.
import os, subprocess, sys, urllib.request

p = subprocess.Popen(["bash", "/tmp/colibri/deployment/kaggle/start.sh"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=os.environ.copy())
for line in p.stdout:
    sys.stdout.write(line)
    sys.stdout.flush()
if p.wait() != 0:
    raise SystemExit("start.sh failed: read the last lines above, then Cell 7 shows the logs")
print("port 8090 (the gate) answers:", urllib.request.urlopen("http://127.0.0.1:8090/healthz", timeout=10).read().decode())
'''),
# ------------------------------------------------------------------------------------------------------------------------------
("6 - ngrok tunnel", r'''
# Cell 6 - ngrok tunnel: opens the public HTTPS address and returns (ngrok keeps running in the background).
import os, subprocess

cmd = ["python3", "/tmp/colibri/deployment/kaggle/ngrok.py", "start", "--port", "8090"]
if os.environ.get("NGROK_DOMAIN"):
    cmd += ["--domain", os.environ["NGROK_DOMAIN"]]
r = subprocess.run(cmd, env=os.environ.copy())
if r.returncode != 0:
    raise SystemExit("the tunnel did not start: read the message above")
print("\nOpen that address on your laptop and log in with COLIBRI_PASSWORD. Keep this notebook running: Cell 7 watches it.")
if os.environ.get("COLIBRI_API_KEY"):
    try:
        address = open("/tmp/colibri-work/run/ngrok.url").read().strip()
    except OSError:
        address = "<the address above>"
    print("\nTo use this model from Colibri on YOUR laptop (Colibri Code then edits your local files; only the prompts come here), run on the laptop:")
    print("    colibri-web remote set " + address + "      # paste the same COLIBRI_API_KEY when it asks")
    print("    colibri-web start --remote               # then open http://127.0.0.1:8090")
'''),
# ------------------------------------------------------------------------------------------------------------------------------
("7 - Health monitoring", r'''
# Cell 7 - Health monitoring. This is the one cell that keeps running: it checks the app every 30 seconds and shows the logs if something fails.
# Stop it (Interrupt) to leave the app running, or set MAX_HOURS: after that the app and the tunnel are stopped.
import subprocess, time, urllib.request

MAX_HOURS = 10
WORK = "/tmp/colibri-work"

def ok(url, headers=None):
    try:
        return urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=10).status == 200
    except Exception:
        return False

def logs():
    for name in ("engine", "gate", "ngrok", "build"):
        print("----- %s.log (last 25 lines)" % name)
        print(subprocess.run("tail -25 %s/logs/%s.log 2>/dev/null" % (WORK, name), shell=True, capture_output=True, text=True).stdout)

try:
    public = open(WORK + "/run/ngrok.url").read().strip()
except OSError:
    public = ""
end, bad = time.time() + MAX_HOURS * 3600, 0
try:
    while time.time() < end:
        local = ok("http://127.0.0.1:8090/healthz")
        tunnel = ok(public + "/healthz", {"ngrok-skip-browser-warning": "1"}) if public else False
        gpu = subprocess.run("nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader", shell=True, capture_output=True, text=True).stdout.strip().replace("\n", " | ")
        print(time.strftime("%H:%M:%S"), "app:", "ok" if local else "DOWN", "| tunnel:", "ok" if tunnel else "DOWN", "| gpu:", gpu or "n/a", "|", public, flush=True)
        bad = 0 if (local and tunnel) else bad + 1
        if bad == 2:
            logs()
        time.sleep(30)
except KeyboardInterrupt:
    print("monitor stopped; the app keeps running")
else:
    subprocess.run(["bash", "/tmp/colibri/deployment/kaggle/start.sh", "stop"])
    subprocess.run(["python3", "/tmp/colibri/deployment/kaggle/ngrok.py", "stop"])
    print("MAX_HOURS reached: the app and the tunnel were stopped")
'''),
]


def build():
    cells = []
    for title, src in CELLS:
        lines = src.strip("\n").split("\n")
        cells.append({"cell_type": "code", "execution_count": None, "metadata": {"title": title}, "outputs": [],
                      "source": [l + "\n" for l in lines[:-1]] + [lines[-1]]})
    return {"cells": cells, "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                                         "language_info": {"name": "python"}}, "nbformat": 4, "nbformat_minor": 5}


def text():
    return json.dumps(build(), indent=1, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    if "--check" in sys.argv:
        try:
            same = open(OUT, encoding="utf-8").read() == text()
        except OSError:
            same = False
        sys.exit(0 if same else 1)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(text())
    print("wrote", os.path.relpath(OUT))
