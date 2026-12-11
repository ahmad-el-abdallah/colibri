# Development Setup

Complete guide for installing, running, updating, and developing this fork on Arch/Omarchy or Debian/Ubuntu with NVIDIA.

## Requirements

| | |
|---|---|
| **System** | Arch Linux / Omarchy (`pacman`) or Debian / Ubuntu (`apt`). Other systems: use [upstream's setup](UPSTREAM-README.md#get-started-in-one-step) |
| **GPU** | NVIDIA card with working driver (`nvidia-smi` answers). Tested on 8 GB VRAM. Without GPU: add `--cpu` (much slower) |
| **RAM** | 16 GB (about 14 usable) tested |
| **Disk** | Fast model 24 GB, Quality 31 GB, both 44 GB (share one 11.5 GB file); plus a few GB for build |
| **Internet** | Model download (resumable) and optional online search |
| **`sudo`** | Only for package installs (`pacman`/`apt`: build tools, GTK/WebKit for window, CUDA toolkit on Arch) |
| **Python** | 3.10+ (stdlib only; tested on 3.13, 3.14) |
| **Optional** | `bubblewrap` (`sudo pacman -S bubblewrap`): sandbox for unattended agent commands |

## Install

### One-line (recommended)

```sh
curl -fsSL https://raw.githubusercontent.com/ahmad-el-abdallah/colibri/main/install.sh | bash
```

### From a clone (read the script first)

```sh
git clone https://github.com/ahmad-el-abdallah/colibri ~/colibri
cd ~/colibri && ./install.sh
```

### Options

| Option | Effect |
|--------|--------|
| `--model fast` (default) | IQ2_XS: 24 GB, ~31 tok/s |
| `--model quality` | IQ3_S: 31 GB, ~11 tok/s |
| `--model both` | Both (44 GB, shared 11.5 GB file) |
| `--model none` / `--no-model` | Build and install app only |
| `--yes` | No questions (defaults to Fast) |
| `--cpu` | Skip CUDA, build for CPU |
| `--mode app\|web\|both` | Desktop app, web service, or both (default: app on desktop, web without display) |
| `--service` | With `--mode web`: install systemd user service |

The installer is **idempotent**: run again safely; it only does what's missing.

### What the installer does (in order)

1. **Get repo** (only for `curl | bash`): shallow-clone to `~/colibri`, re-execute that copy's `install.sh`.
2. **Packages**: `pacman -T` or `apt` finds missing packages; installs with `sudo pacman -S --needed --noconfirm` or `apt-get install -y`.
   - Arch: `base-devel git python python-gobject gtk3 webkit2gtk-4.1 shaderc glslang vulkan-icd-loader curl pciutils xdg-terminal-exec`
   - Debian/Ubuntu: `build-essential git python3 curl pciutils ca-certificates` (+ GTK/WebKit for `app`/`both`)
3. **NVIDIA / CUDA**: Checks `lspci` + `nvidia-smi -L`. If driver fails, warns and builds CPU-only. If `/opt/cuda/bin/nvcc` missing, installs Arch `cuda` package (or prints `sudo apt-get install -y nvidia-cuda-toolkit` on Debian/Ubuntu). Exports `CUDA_HOME=/opt/cuda`.
4. **Build** in `c/`: `qwen36` and `qwen38` with `make ... ARCH=native CUDA=1 CUDA_HOME=/opt/cuda CUDA_ARCH=native`; falls back to CPU on failure. GLM engine `colibri` built after (optional).
5. **Model** (optional): Downloads Qwen4-35B-A3B Uncensored from Hugging Face (AtomicChat), resumable with `curl -C -`, verified against pinned SHA-256. Second shard (11.5 GB n-gram table) is byte-identical across quants → hardlinked, not downloaded twice. Imports via `c/coli import` into `~/colibri-models/`.
6. **App**: Copies `omarchy/colibri_app.py` → `~/.local/share/colibri-app/`, launcher → `~/.local/bin/colibri-app`, menu entry → `~/.local/share/applications/colibri.desktop`. Writes `~/.config/colibri-app/config.json` with defaults.

### Where things go

| Path | Purpose |
|------|---------|
| `~/colibri` | Repository (when installed via `curl \| bash`) |
| `~/models/` | Downloaded GGUF files |
| `~/colibri-models/` | Imported models (read GGUFs in place) |
| `~/.config/colibri-app/config.json` | App settings: model, memory split, context, ports |
| `~/.local/share/colibri-app/` | Window copy, logs, browser storage |
| `~/.local/share/colibri-agent/` | Colibri Code sessions, skills, notes, state |
| `~/.local/bin/colibri-app`, `~/.local/bin/colibri-web` | Commands |
| `~/.local/share/applications/colibri.desktop` | Menu entry |

## Run

### Desktop app

- Open **Colibri** from the application menu, or run `colibri-app`.
- Window starts engine (~10 s), shows chat. **Closing the window stops the engine** and frees memory.
- Ports: engine on **8100**, page on **8890**. If taken, picks free ones.
- "Set up / repair" button opens `install.sh` in a terminal if config missing.

### Web service (headless / server / container)

```sh
# Install
./install.sh --mode web --yes         # or --mode both for both

# Run
colibri-web start                     # background, prints READY http://127.0.0.1:8090
colibri-web status                    # running? address, engine state, model, log path
colibri-web logs -n 50                # last lines of ~/.local/share/colibri-app/web.log
colibri-web stop                      # stops what it started
colibri-web run                       # foreground (for systemd / containers)
```

- Same settings as window: `~/.config/colibri-app/config.json` (`model`, `vram`, `ctx`, `ram`, `api_port` 8100, `web_port` 8090, per-model profiles).
- **Local only**: listens on `127.0.0.1` only. For remote machine: `ssh -L 8090:127.0.0.1:8090 user@host` (same port both ends).
- If engine already running on API port, `colibri-web` attaches to it and `stop` stops only the page.
- `--service`: installs `~/.config/systemd/user/colibri-web.service` (`ExecStart=colibri-web run`), enables it. On server: `loginctl enable-linger $USER`.

### Engine directly (what the app runs for you)

```sh
# Always export on Arch with CUDA:
export CUDA_HOME=/opt/cuda PATH=/opt/cuda/bin:$PATH

# Start engine + page
c/coli web --model ~/colibri-models/qwen4-uncensored-iq2xs.colibri \
  --vram 8 --ctx 16384 --ram 9 --port 8100 --ui-port 8890 --no-browser

# Stop (always pass --port, default is 8000)
c/coli stop --port 8100

# Other commands
c/coli status              # what is set up, running, URLs, speed
c/coli logs -n 50          # last log lines
c/coli doctor              # read-only check
c/coli plan --model <dir> --vram 8 --ctx 16384   # VRAM/RAM/SSD split
c/coli tune --model <dir>  # measure and save fastest profile
c/coli import <first-shard>.gguf --out ~/colibri-models/<name>.colibri
c/coli tui --model <dir>   # terminal chat
```

### Build engine by hand

```sh
# CUDA (Arch)
make -C c qwen38 qwen36 ARCH=native CUDA=1 CUDA_HOME=/opt/cuda CUDA_ARCH=native

# CPU only
make -C c qwen38 qwen36 ARCH=native
```

## Settings

`~/.config/colibri-app/config.json` (shared by window and `colibri-web`):

```json
{
  "coli": "~/colibri/c/coli",
  "model": "~/colibri-models/qwen4-uncensored-iq2xs.colibri",
  "vram": 8,
  "ctx": 16384,
  "ram": 9,
  "api_port": 8100,
  "ui_port": 8890,
  "web_port": 8090,
  "env": { "CUDA_HOME": "/opt/cuda", "COLI_CUDA_CHAIN_POOL_GB": "1.5" },
  "extra_args": [],
  "setup_cmd": "~/colibri/install.sh",
  "models": {
    "/home/you/colibri-models/qwen3-coder-30b": { "vram": 7, "ctx": 8192, "ram": 8, "env": { "COLI_CUDA_CHAIN_POOL_GB": "1.0" } }
  }
}
```

- `models`: per-model overrides (vram, ctx, ram, env). Applied by `ui/model_profiles.py` on engine start and model switch.
- Context window also choosable from Models page (8k/16k/32k/64k per model).

## Update

```sh
cd ~/colibri && git pull && ./install.sh
```

- Rebuilds only what changed, keeps models and settings, copies new window.

### Pull upstream changes

```sh
git fetch upstream
git log --oneline main..upstream/main   # what's new
git merge upstream/main                  # README.md will conflict: keep ours
```

- We only touch a few upstream files (small patches in `ui/models.py`, `ui/server.py`, `ui/index.html`). After merge, rebuild and re-check app starts. If `c/coli web` flags change, re-read `docs/SETTINGS.md` and compare with `omarchy/colibri_app.py`.

## Uninstall

```sh
# Stop if running
~/colibri/c/coli stop --port 8100

# Remove fork data
rm -rf ~/colibri ~/models/qwen4-35b-a3b-uncensored ~/models/qwen4-35b-a3b-uncensored-iq2xs ~/colibri-models
rm -rf ~/.config/colibri-app ~/.local/share/colibri-app ~/.local/share/colibri-agent
rm -f ~/.local/bin/colibri-app ~/.local/bin/colibri-web ~/.local/share/applications/colibri.desktop
```

**Check each path first**, especially if you keep other models in `~/models` or `~/colibri-models`. Model files are 24–44 GB.

## Testing

| Test | Command |
|------|---------|
| All unit tests (~464 tests, ~4 min) | `python3 -m unittest discover -s ui/tests` |
| Browser tests (needs node, Playwright, Chromium) | `python3 ui/tests/browser_skills.py`, `browser_options.py`, `browser_smoke.py` |
| Graded tasks against real model (needs running engine) | `python3 ui/tests/real_tasks.py` |
| Upstream README checks (families, banner) | `cd c && python3 -m unittest tests.test_family_registry` |
| Installer tests | `python3 ui/tests/test_installer.py` |
| Remote model / web service tests | `python3 ui/tests/test_colibri_web.py`, `test_remote_model.py` |
| Kaggle gate / notebook tests | `python3 ui/tests/test_kaggle_gate.py`, `test_kaggle_notebook.py` |

**Important**: Run tests with `COLI_AGENT_STATE=<scratch file>` set — the agent keeps its settings/skills next to that path. A test talking to the real server would otherwise write into your real `~/.local/share/colibri-agent/`.

### Testing the installer

Never test against the real home. Use an isolated fake `$HOME` (a CUDA build takes about 8–10 minutes):

```sh
S=<scratch>/e2e; mkdir -p $S/home && cd $S; REAL_MODELS=$HOME/models   # capture before HOME changes
HOME=$S/home COLIBRI_MODELS_DIR=$REAL_MODELS \
  bash -c 'curl -fsSL https://raw.githubusercontent.com/ahmad-el-abdallah/colibri/main/install.sh | bash -s -- --yes'
```

Expect: clone to `$S/home/colibri`, `build ok: qwen38 is a CUDA build`, `setup.status` = `ok`, the menu entry and config in the fake home, and the real model files byte-for-byte unchanged (compare `stat` before and after). Arguments reach a piped script only through `bash -s --`. The scratch tmpfs has about 7 GB: enough for a shallow clone plus the build, not a model. Not verified: the paths that install packages or CUDA, and the model download branch (this machine already has them).

**Model choice without downloading** (how `--model fast|quality|both` was tested): run the checkout's own `install.sh` (it reuses the already-built `c/`, about a minute) with a fake `HOME`, `COLIBRI_MODELS_ROOT` inside it, and `COLIBRI_MODELS_DIR` pointing at a test folder **on the same disk as the real GGUFs** (e.g. `~/models/.installtest`, not the tmpfs) holding hardlinks of the real shards: the size matches, so nothing is downloaded, but every SHA-256 is really checked. Checked: `fast`, then `both` (fast untouched, quality's second shard linked), then `quality` alone in a fresh home; picker names set, `setup.status` `ok`, real files' size and mtime unchanged. Delete the test folder afterwards (only links). The numbered question: `printf '4\n' | script -qefc 'HOME=<fake> bash install.sh' /dev/null`.

**Checksums changed upstream** (Dec 2026): Hugging Face re-uploaded the first file of each quant (same size, different bytes). `install.sh` and `deployment/kaggle/start.sh` accept **two** SHA-256 values per first file (the old one and HF's current LFS value). If it happens again, the error prints the hash it got and the ones it accepts; compare with the file's page on Hugging Face before adding a new value.

## Reference machine and performance

The numbers below are from the machine this fork was built on; treat them as a baseline, not a promise.

**Hardware**: ASUS TUF Gaming A15 (FA507NVR), AMD Ryzen 7 with a Radeon 680M iGPU, **NVIDIA RTX 4060 Laptop, 8188 MiB**, 16 GB RAM (about 14 GiB usable), 952 GB SSD, 16 threads. Omarchy (Arch) + Hyprland on Wayland, `nvidia-open-dkms` 615.x, **CUDA 13.4 at `/opt/cuda`**, system Python 3.14. The desktop uses about 0.3 GB of VRAM, so about 7.3 GB is free when the engine starts.

**Model on disk**

| Path | What |
|---|---|
| `~/models/qwen4-35b-a3b-uncensored-iq2xs/` | AtomicChat's Qwen4-35B-A3B-Uncensored **AD-IQ2_XS** (12.7 + 11.5 GB), the default |
| `~/models/qwen4-35b-a3b-uncensored/` | the same model's **AD-IQ3_S** (19.6 + 11.5 GB; the second shard is the n-gram table) |
| `~/colibri-models/qwen4-uncensored-iq2xs.colibri`, `~/colibri-models/qwen4-uncensored.colibri` | import directories (`coli import`, link mode: GGUFs read in place); picker names set in each `config.json` |

The second shard is byte-identical in every quant (same SHA-256), so the two folders share one hardlinked file. Both imports resolve to the same API model id (`qwen4-35b-a3b-colibri`). Architecture `qwen4exp`, 40 layers, 256 routed experts (8 per token) + 1 shared, about 3B active parameters. Text only (the 0.9 GB `mmproj` was not downloaded, so picture requests return 400).

**Why this model**: colibri's SSD/RAM streaming only helps **MoE** models. The dense Qwen3.8-27B fine-tunes were considered and dropped: dense models read all weights every token, so on 8 GB VRAM + 14 GB RAM the best case was about 4–7 tok/s.

**Launch flags**: `--vram 8 --ctx 16384 --ram 9`, env `COLI_CUDA_CHAIN_POOL_GB=1.5` (all in the app config).

| Item | Result |
|---|---|
| Decode speed (short answers) | **8–12 tok/s**, improving as the expert cache warms |
| VRAM | allowance 8.0 GB, about 2.7 GB of experts after the dense "trunk" |
| Experts served from the card | about 85% of routes after warm-up |
| Engine memory | RSS about 8.6 GB with defaults; about 7.1 GB with `--ram 9` + pool 1.5 GB |
| MTP speculative decoding | switches itself **off** (fewer than 50% of main experts fit); never force `Q38_MTP=1` |
| `coli tune` | "baseline retained": nothing beat the defaults by 3% |
| `--ram 8` | too small: 0 warm experts, projected hit rate 38%, warns; do not use |

**Speed levers measured Dec 2026** (each run 2–4 times alternating with the baseline, fixed prompts with a random prefix, 256 tokens at temperature 0):

| Change | Decode tok/s | Prompt tok/s | Verdict |
|---|---|---|---|
| IQ3_S (baseline) | 11.1–11.8 | 168 | |
| **IQ2_XS** (smaller quant) | **30.2–32.3 (2.8×)** | 162 | adopted: about 3,700 experts on the card instead of 1,900, almost no SSD reads |
| `COLI_CUDA_CHAIN_POOL_GB=3` | 13.3–13.8 | 106–114 | no: prompts 35% slower, 2.4 GB RAM left |
| `--ctx 8192` | 11.8–12.5 | 172 | no: noise-level, halves the agent's window |
| `powerprofilesctl set performance` | 11.0–12.2 | same | no effect |
| `Q38_MTP=1` on IQ3_S | 5.4–6.3 | 7.5 | never: the verify copies run on the CPU |
| `Q38_MTP=1` on IQ2_XS | 38.9–41.9 short | 159 | **never**: on a 9k prompt it loses VRAM, the device is lost and the engine falls to 0.3 tok/s |

**Tried and dropped: Qwen3-Coder-30B-A3B** (Dec 2026). `~/colibri-models/qwen3-coder-30b` (qwen36 engine, int4, 19.4 GB on disk, 8.1–8.3 GB of cold experts). With Qwen4's flags the GPU ran out of memory and the OOM killer killed the engine. With `--vram 7 --ctx 8192 --ram 8` and pool 1.0 GB it no longer crashes, but a cold 822–1197-token prompt takes 190–335 s (3.6–4.7 prompt tok/s), decode about 4 tok/s, and prefill reads about 900 MB/s from the SSD. Qwen4 on the same machine reads a cold 994-token prompt in 14.5 s. Not usable for the agent on this hardware; its profile remains as the per-model override example.

**Context costs**: a 16k window takes 5.2 GB, 32k 5.8–6.0 GB, 64k 6.2 GB of the 9 GB RAM budget, and the warm-expert cache shrinks to none, so decode drops about 29% at 32k and 50% at 64k (see [AGENT.md](AGENT.md#context-window-size)).

## Project structure (fork additions only)

```
install.sh                    # one-command installer (pacman/apt; app/web/both; idempotent)
omarchy/
  colibri_app.py              # GTK/WebKit window (starts coli web, stops on close)
  colibri-app                 # 3-line launcher
  colibri_web.py              # web service (same page on 127.0.0.1:8090)
  colibri-web                 # 2-line launcher
  colibri-web.service         # systemd user service template
ui/agent/                     # Colibri Code server side
  runner.py                   # Session: loop, event log, approvals, Stop
  llm.py                      # streaming gateway client
  tools.py                    # read_file, edit_file, bash (own pg, timeout, output cap)
  permissions.py              # mode x tool x inside/outside, sensitive paths, command classifier
  prompts.py                  # stable system prompt
  store.py                    # saved sessions on disk
  toolcalls.py                # tolerant tool-call reader, argument repair, probe, fallback
  sandbox.py                  # bubblewrap sandbox
  changes.py, search.py       # change journal / Undo, grep/glob worker
  server_glue.py              # /agent/* routes, CSRF token, state.json
  skills.py                   # skills (always-on / on-request), save_skill / use_skill
  notes.py                    # .colibri/PROJECT.md project notes
  context.py                  # compaction (prune + digest)
  speed.py                    # slow-model detection
  model_profiles.py           # per-model engine flags
ui/agent.js, ui/agent.css     # Colibri Code page
ui/model_profiles.py          # per-model engine flags (also used by window)
ui/tests/                     # unit, browser, and real-model tests
deployment/kaggle/            # Kaggle notebook support
  start.sh                    # build, model, engine, page, gate (--check, status, stop)
  gate.py                     # password front door + reverse proxy (stdlib)
  ngrok.py                    # downloads ngrok, opens tunnel
  make_notebook.py            # generates notebooks/kaggle_gpu.ipynb
notebooks/kaggle_gpu.ipynb    # 7-cell notebook (generated)
```

Everything else (`c/`, `ui/` rest, `docs/` upstream, `desktop/`, `docker/`, `site/`, `tests/`) is **upstream colibri**.