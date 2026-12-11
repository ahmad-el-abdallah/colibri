<p align="center">
  <img src="assets/colibri-logo.svg" width="460" alt="Colibri — tiny engine, immense model">
</p>

<h3 align="center">A local-first AI engine and coding assistant for ordinary hardware.</h3>

<p align="center">
  Run a 35B-parameter mixture-of-experts model on an 8 GB laptop GPU.<br>
  Then let Colibri Code read, edit and run your project — with the model on your machine.
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/github/license/ahmad-el-abdallah/colibri?color=2ea043" alt="License: Apache-2.0"></a>
  <a href="https://github.com/ahmad-el-abdallah/colibri"><img src="https://img.shields.io/github/languages/top/ahmad-el-abdallah/colibri?color=00599c" alt="Top language"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-3776ab" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/platform-Linux%20%C2%B7%20Arch%20%7C%20Debian-5b5b5b" alt="Linux: Arch and Debian">
  <img src="https://img.shields.io/badge/engine-C%20%2F%20CUDA%20%2F%20HIP-00599c" alt="Engine: C, CUDA and HIP">
  <a href="deployment/kaggle/README.md"><img src="https://img.shields.io/badge/Kaggle-experimental-orange" alt="Kaggle: experimental"></a>
</p>

<p align="center"><sub><b>colibri v2.4.0</b> · built on the <a href="docs/UPSTREAM-README.md">upstream engine</a></sub></p>

<p align="center">
  <a href="#installation">Install</a> ·
  <a href="#features">Features</a> ·
  <a href="#how-it-fits-together">Architecture</a> ·
  <a href="#benchmarks">Benchmarks</a> ·
  <a href="#run-it-on-a-kaggle-gpu-experimental">Kaggle</a> ·
  <a href="#documentation">Docs</a> ·
  <a href="CONTRIBUTING.md">Contributing</a>
</p>

<p align="center">
  <img src="docs/images/readme/chat.png" width="900" alt="Colibri chat: a locally generated answer from Qwen4-35B, with prompt-processing and generation speed">
</p>
<p align="center"><sub>Qwen4-35B-A3B (IQ2_XS), running locally on the reference laptop.</sub></p>

**Colibri** runs large open models on the computer you already have. A mixture-of-experts model uses only a fraction of its weights for each token, so the engine keeps the hottest experts in GPU memory, the next in system RAM, and reads the rest from the SSD. That is how a 35B-parameter model with about 3B active parameters runs on an 8 GB laptop GPU — and why the same trick does not help dense models.

On top of that engine, this fork adds the pieces that make it a usable local assistant: a one-command installer, a GTK desktop window, a headless web service, **Colibri Code** (a coding agent with approvals, Undo and a sandbox), model and context management, and an optional Kaggle GPU deployment.

In local mode there is no hosted model behind it: inference runs through the engine on the machine you installed it on.

**The engine is upstream's work.** Colibri is a fork of [JustVugg/colibri](https://github.com/JustVugg/colibri); all credit for the C/CUDA engine, the MoE tiering and the model support goes to its authors. This fork does not reimplement inference.

| Upstream engine (`JustVugg/colibri`) | This fork adds |
|---|---|
| C/CUDA inference, GPU → RAM → SSD expert tiering | One-command installer for Arch/Omarchy and Debian/Ubuntu |
| Model families: GLM, Kimi, DeepSeek, Qwen, MiMo, … | GTK3/WebKit desktop window and `colibri-web` service |
| OpenAI-compatible gateway and chat page | **Colibri Code**, the coding agent |
| CUDA, Vulkan, HIP/ROCm and Windows builds | Per-model settings, context choice, Kaggle notebook |

## Why Colibri

- **A big model on a small card.** The default 35B model keeps about 3B parameters active per token. The engine holds the hot experts in VRAM, the warm ones in RAM, and streams the rest from the SSD.
- **An agent, not just a chat box.** Colibri Code reads and searches files, edits them, runs commands, shows every change as a card, and gives you **Undo** for every edit.
- **Desktop or browser.** Use the GTK window on your machine, or `colibri-web` on a headless server and reach it through an SSH tunnel.
- **Local by default.** Locally, the page and the agent bind to loopback only. Prompts and files stay on your machine unless you turn on online search or choose the Kaggle deployment.
- **A cloud GPU when you need one.** The Kaggle notebook runs the whole app on a Kaggle GPU behind a password gate and an ngrok address.

## Quick start

```sh
curl -fsSL https://raw.githubusercontent.com/ahmad-el-abdallah/colibri/main/install.sh | bash
```

The installer asks which model to download, checks the NVIDIA driver and CUDA, builds the engine, verifies the model against pinned SHA-256 values, and adds **Colibri** to your application menu. It is safe to run again: it only does what is still missing.

| | Desktop app | Web service |
|---|---|---|
| Start | the **Colibri** menu entry, or `colibri-app` | `colibri-web start` |
| Open it | its own window | **http://127.0.0.1:8090** |
| Needs | a desktop session (GTK + WebKit) | nothing graphical — a server or container is fine |
| Stop | close the window (the engine stops) | `colibri-web stop` |
| Install with | `install.sh --mode app` | `install.sh --mode web` (or `--mode both`) |

The first run takes about **10–15 minutes**: build, then a **24 GB** (Fast) or **31 GB** (Quality) download. Step-by-step instructions, every path the installer writes, and the uninstall commands are in [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).

## Features

### Local inference, three tiers

A mixture-of-experts layer has many small "experts" and uses only a few of them for each token. Colibri exploits that: the experts used most stay on the GPU, the next ones in RAM, and the cold ones are read from the SSD when they are needed. The dense "trunk" of the model stays in memory.

This is tiering, not a smaller model. The full 35B weights are on disk; the engine chooses where each expert lives. It only helps **MoE** models — a dense model reads every weight for every token, which is why the dense Qwen3.8-27B was dropped on this hardware.

<details>
<summary><b>Model families supported by the engine</b></summary>

This fork uses one of them (Qwen4-35B-A3B). The engine runs thirteen model families today: ten for language models, **GLM-5.2/5.3** (which also runs **Mistral-Large-4**), **GLM-5.3-Flash**, **Inkling**, **Kimi K3** (and K3.1 Pro), **DeepSeek V4 Flash**, **DeepSeek V4.1 Flash**, **MiMo-V2.6 Flash** (and Pro), **Qwen3.8-Flash-Next** (which also runs **Qwen4-35B-A3B**), **Qwen3.6** (which also runs Qwen3-Coder, the dense Qwen3.8-27B, **Flint**, **Muse Spark Open** and **LFM3-VL**) and **OLMoE**; one that draws pictures, **Qwen-Image-2.1**; and two that answer decisions, **Laya** and **GLiNER2.5-Decide**, with a third decision model, **Clef**, on the Qwen3.6 engine. Upstream's [README](docs/UPSTREAM-README.md) describes all of them, the GPUs, the benchmarks and the APIs.

</details>

### Colibri Code

<p align="center">
  <img src="docs/images/colibri-code.png" width="820" alt="Colibri Code: a Plan answer, a Build request, and an edit waiting for approval">
</p>
<p align="center"><sub>Colibri Code: a Plan answer, then a Build request, with the edit waiting for approval.</sub></p>

Colibri Code is the second item in the left rail. Choose a project folder and ask for a task. The agent reads files, searches the folder, edits or creates files, runs commands, and shows each step as a card. It runs **on the UI server, not in the page**, so reloading the page never kills a run.

| Mode | Color | What it may do |
|---|---|---|
| **Plan** | blue | read, search and run read-only commands; answer with a plan. **Build this plan** carries it out |
| **Build** | teal | ask before every edit and every command |
| **Auto** (default) | amber | work inside the folder without asking; still ask for risky commands, anything outside the folder, secrets, broad deletes, and running a file it just wrote |

| Tool | What it does |
|---|---|
| `read_file`, `grep`, `glob` | read and search the folder; searches run in a separate process with a deadline and never read keys or `.env` files |
| `edit_file`, `write_file` | change or create files; every change has an **Undo** |
| `delete_path` | delete into a trash that Undo can restore; never follows a symlink; never the folder itself or anything above it |
| `bash` | run a command in its own process group, with a timeout, an output cap, and an environment without your secrets |
| `web_search`, `web_fetch` | online search and page reading (off by default, budgeted per run) |
| `save_skill`, `use_skill` | the model's side of skills and project memory |

The agent also has **Think** with a real effort setting (Low, High, Max), saved sessions, automatic compaction when the context fills, a slow-model mode, tolerant tool-call parsing, and a **context meter** next to the writing speed.

<details>
<summary><b>Safety layers (and their limits)</b></summary>

1. **Modes are enforced in code**, not only in the prompt: Plan cannot write, whatever the model says.
2. **A command classifier** sorts every shell command into read-only, ordinary, "ask", or dangerous (`sudo`, package managers, `kill`, `curl | sh`, `git push --force`, `git reset --hard`, running a file the agent just wrote, and more).
3. **"Always allow"** on a card allows *that exact command* again for the session and the folder. Dangerous ones never offer it; they ask every time.
4. **A sandbox** (bubblewrap, when installed) runs commands the agent starts on its own with the folder writable, the rest of the machine read-only, and no network.
5. **Undo** for every edit, new file and delete. It only goes through if the file is exactly as the agent left it, so it never overwrites something you changed later.
6. **Untrusted text stays text.** A tool call quoted back from a tool result or a web page is not run without asking, and project notes written after the agent read such text are not trusted by the next session.
7. **Routes are locked down**: loopback only, Host and Origin checks, and a per-process token on everything that can run a command.

These checks are best-effort. Use Auto on work you can undo, such as a git repository. The full model is in [docs/AGENT.md](docs/AGENT.md#security-model).

</details>

<details>
<summary><b>Skills and project notes: memory that survives a session</b></summary>

A model's weights never change, so each new session would repeat the last one's mistakes. Colibri Code has three kinds of memory:

| | **Always-on skills** | **On-request skills** | **Project notes** |
|---|---|---|---|
| What it is | a lesson or convention: "run the tests with `PYTHONPATH=src ...`" | a longer recipe you need now and then | a map of one project, in `.colibri/PROJECT.md` |
| When it is read | every new session, before it starts | only when you attach it with `/skills` | every new session in that folder |
| Who writes it | the model offers it after fixing a mistake, **you approve** | you, or the model offers it and you choose the kind | the agent rewrites it after each task |
| Does the model see it? | yes: an index in the prompt, and `use_skill` opens the full text | **no**, until you attach it to a message | yes, up to 1,800 characters |
| After compaction | **still there** | travels with the message it was attached to | still there |

Sessions are saved under `~/.local/share/colibri-agent/sessions/`; skills live in `~/.local/share/colibri-agent/skills/`. Project notes are plain text in your repository, and a notes file the agent did not write in a clean run is not injected.

</details>

<p align="center">
  <img src="docs/images/toolbar.png" width="620" alt="The Colibri Code toolbar: modes, Think with its effort menu, Search, context and speed">
</p>

Everything else — route hardening, the decision matrix, compaction, tool-call parsing, the tests — is in **[docs/AGENT.md](docs/AGENT.md)**.

### Desktop and web interfaces

| | **Desktop app** | **Web service** |
|---|---|---|
| What it is | a small GTK3 + WebKit window around the same page | the same page served by `colibri-web` |
| Starts | the engine, the gateway and the page | the engine, the gateway and the page |
| On close | runs `coli stop`, then frees the memory | `colibri-web stop` stops only what it started |
| Reach | local desktop | `http://127.0.0.1:8090`; use an SSH tunnel for a remote machine |
| Extra | **Set up / repair** button | optional systemd user service (`--service`) |

The web service listens on **127.0.0.1 only**, on purpose: Colibri Code can run commands. To use a remote machine, forward the port with the same number on both ends:

```sh
ssh -L 8090:127.0.0.1:8090 user@host
```

The desktop window here is **not** the upstream Tauri shell in `desktop/`; it is the GTK/WebKit window in `omarchy/`, built for this fork.

### Models and context

<p align="center">
  <img src="docs/images/readme/models.png" width="900" alt="The Models page: context-window choice and the best models for this machine">
</p>
<p align="center"><sub>The Models page. Context is per model — this machine is running 32k here — and the cards separate measured speeds from estimates.</sub></p>

Both bundled models are AtomicChat's **Qwen4-35B-A3B Uncensored**, in two sizes:

| | Quant | Download | Decode | Prompt processing | Choose it when |
|---|---|---|---|---|---|
| **Fast** (default) | IQ2_XS | 24 GB | **30–32 tok/s** | 160 tok/s | you want quick answers and agent steps |
| **Quality** | IQ3_S | 31 GB | 11–12 tok/s | 168 tok/s | you want the best quality and can wait |

Fast is almost three times quicker because about twice as many experts fit on the GPU and almost nothing has to be read from the SSD. On the seven graded agent tasks (both pass), Fast took **231 s** and Quality **419 s**: an agent also spends time reading prompts and running tools, so it gains less than raw decode speed does.

Choose a context window **per model** on the Models page: **8k, 16k, 32k or 64k**. A bigger window leaves less RAM for warm experts, so it costs decode speed (IQ2_XS, same laptop):

| Window | 16k (default) | 32k | 64k |
|---|---|---|---|
| Decode | 31.5 tok/s | 22.7 tok/s (−29%) | 15.9 tok/s (−50%) |

You can also switch models, import an existing GGUF (`c/coli import <first-shard>.gguf --out …`), ask `c/coli plan` what the VRAM/RAM/SSD split would be, and keep per-model engine overrides in `~/.config/colibri-app/config.json`. Settings tuned for one model can crash the next; the profile system applies them only to the model they belong to. Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#per-model-engine-settings-uimodel_profilespy).

### Run it on a Kaggle GPU (experimental)

Kaggle is a **temporary, experimental** deployment path, not hosting. The notebook clones the repo, builds the engine, downloads the model, starts the app, and opens an ngrok tunnel.

```mermaid
flowchart LR
  browser["Your browser"] -->|HTTPS| ngrok["ngrok tunnel"]
  ngrok --> gate["gate.py<br/>password · 0.0.0.0:8090"]
  gate --> page["ui/server.py<br/>127.0.0.1:8091"]
  page --> gw["openai_server.py<br/>127.0.0.1:8100"]
  gw --> eng["C / CUDA engine"]
  eng --> gpu[("Kaggle GPU<br/>T4 x2 tested")]
```

1. Open [`notebooks/kaggle_gpu.ipynb`](https://github.com/ahmad-el-abdallah/colibri/blob/main/notebooks/kaggle_gpu.ipynb) on Kaggle (*Code → New Notebook → File → Import Notebook*).
2. Settings: a **GPU** accelerator (T4 x2 was tested) and **Internet On** — both need a phone-verified account.
3. Secrets (*Add-ons → Secrets*): `NGROK_AUTHTOKEN` (required), `COLIBRI_PASSWORD` (recommended), optionally `NGROK_DOMAIN` and `COLIBRI_API_KEY`.
4. **Run All.** The first run takes about **10–15 minutes**; Cell 6 prints the public address and Cell 7 keeps the run alive.
5. Open the address, click through ngrok's *Visit Site* page, and log in with the password.

**Security.** Anyone with the address **and** the password can use the model **and run commands in the notebook**. Use a long password, prefer **Build** mode, keep **Search** off unless you need it, and reset the ngrok token when you are done. The secrets are removed from the engine's and the agent's environment, but the agent runs as the same user as the tunnel program.

**Limits.** A session lasts about **12 hours**, GPU time is limited per week (about 30 hours), a GPU run can wait **20–55 minutes** in the queue, and everything outside `/kaggle/working` is deleted when the session ends — so the model is downloaded again next time.

**Status.** The engine build and an earlier model test ran on Kaggle's 2×T4s. The **finished notebook has not been run end-to-end on Kaggle**; the complete flow was tested on a laptop. Speed is not guaranteed: the earlier T4 test wrote about **5 tok/s** and read prompts at 6–10 tok/s. Full guide, settings, security notes and troubleshooting: **[`deployment/kaggle/README.md`](deployment/kaggle/README.md)**.

**Colibri Code on your own files, with Kaggle's model.** Add `COLIBRI_API_KEY`, run the notebook, then on your laptop:

```sh
colibri-web remote set https://<your-address>
colibri-web start --remote
```

The page and the agent stay local (your files, your commands, your approvals); only the model is remote. Prompts, including file text the agent reads, go to Kaggle. [Steps and limits](deployment/kaggle/README.md#11-colibri-code-on-your-own-files-with-the-kaggle-model).

## How it fits together

```mermaid
flowchart TB
  subgraph host["Your machine · loopback only"]
    app["colibri-app<br/>GTK3 + WebKit window"]
    web["colibri-web<br/>headless launcher"]
    page["ui/server.py<br/>chat · Models · Colibri Code"]
    gw["openai_server.py<br/>OpenAI-compatible gateway"]
    eng["C / CUDA engine<br/>qwen38 · qwen36 · colibri"]
    vram[("GPU VRAM<br/>hot experts")]
    ram[("System RAM<br/>warm experts")]
    ssd[("SSD<br/>cold experts · model files")]
  end
  app -->|"page on :8890"| page
  web -->|"page on :8090"| page
  page -->|"streamed requests"| gw
  gw -->|"API on :8100"| eng
  eng <--> vram
  eng <--> ram
  eng <--> ssd
```

`c/coli web` starts three things: the engine, the OpenAI-compatible gateway, and `ui/server.py`. The desktop window starts it and stops it on close; `colibri-web` starts it too, but never stops an engine it did not start. Colibri Code's routes live on `ui/server.py`, and every model request is streamed through the gateway.

| Port | Process | Used by |
|---|---|---|
| **8100** | `openai_server.py` | the desktop app and `colibri-web` |
| **8890** | `ui/server.py` | the desktop window |
| **8090** | `ui/server.py` | `colibri-web` |
| **8090 / 8091 / 8100** | gate / page server / gateway | Kaggle (gate first, the other two loopback) |

`ui/server.py` defaults to **8790** when run on its own; the app config sets 8890 for the window and `colibri-web` uses 8090.

**Why not port 8000?** Something else on the reference machine already uses it. Ports are configurable in `~/.config/colibri-app/config.json`.

## Benchmarks

The laptop numbers below were measured on one machine, in **December 2026**. They are a baseline, not a promise: hardware, quantization, context size and the expert cache all change the result.

**Hardware:** ASUS TUF Gaming A15, AMD Ryzen 7 (16 threads, Radeon 680M iGPU), **NVIDIA RTX 4060 Laptop, 8 GB VRAM**, **16 GB RAM** (about 14 GiB usable), 952 GB SSD, Omarchy (Arch) + Hyprland, CUDA 13.4. Launch flags: `--vram 8 --ctx 16384 --ram 9`.

| Model | Quant | Download | Decode (short answers, warmed) | Prompt processing | Context |
|---|---|---|---|---|---|
| Qwen4-35B-A3B Uncensored | IQ2_XS | 24 GB | **30.2–32.3 tok/s** | **160 tok/s** | 16k default |
| Qwen4-35B-A3B Uncensored | IQ3_S | 31 GB | **11.1–11.8 tok/s** | **168 tok/s** | 16k default |

Prompt processing is the `coli tune` measurement on short prompts. A cold ~1,000-token prompt takes about **14.5 s** on this machine (≈69 tok/s), and the page's per-turn "pp/s" includes first-token latency, so it reads lower.

**What did not help** (each measured against the baseline): a performance power profile, GPU boost, a larger CUDA chain pool (prompts got 35% slower), and MTP speculative decoding. `Q38_MTP=1` can look faster on a short answer and then lose VRAM on a long prompt; **never force it**. A bigger context costs speed: −29% at 32k and −50% at 64k. Details: [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#reference-machine-and-performance).

**Kaggle measurements are separate.** The earlier 2×T4 test used a different launcher and IQ3_S:

| Kaggle test | Decode | Prompt processing | What it proves |
|---|---|---|---|
| Earlier engine test (2×T4, IQ3_S) | ~5 tok/s | 6–10 tok/s | the engine builds and runs on T4s |
| Finished notebook, end to end | — | — | **not yet measured** |

## Installation

### Requirements

| | |
|---|---|
| **System** | Arch Linux / Omarchy (`pacman`) or Debian / Ubuntu (`apt`). Other systems: use [upstream's setup](docs/UPSTREAM-README.md#get-started-in-one-step) |
| **GPU** | an NVIDIA card with a working driver (`nvidia-smi` answers). The numbers here are from **8 GB of VRAM**; without a GPU, use `--cpu` (much slower) |
| **RAM** | 16 GB (about 14 usable) was tested |
| **Disk** | Fast 24 GB, Quality 31 GB, both 44 GB (they share one 11.5 GB file); plus a few GB for the build |
| **Python** | 3.10 or newer (the app and agent are standard-library only) |
| **`sudo`** | only for packages: build tools, GTK/WebKit for the window, and on Arch the CUDA toolkit |
| **Optional** | `bubblewrap` — Colibri Code then runs unattended commands in a sandbox |

### Arch Linux / Omarchy

```sh
curl -fsSL https://raw.githubusercontent.com/ahmad-el-abdallah/colibri/main/install.sh | bash
```

The installer uses `pacman`, installs CUDA if `nvcc` is missing, builds with CUDA, downloads and verifies the model, and installs the desktop app. Add `--mode web` for a headless server, or `--mode both` for both.

### Debian / Ubuntu

```sh
curl -fsSL https://raw.githubusercontent.com/ahmad-el-abdallah/colibri/main/install.sh | bash -s -- --mode web --yes
~/.local/bin/colibri-web start
# open http://127.0.0.1:8090 (through an SSH tunnel on a remote machine)
```

On Debian/Ubuntu the installer looks for `nvcc` (cloud GPU images usually have it) and otherwise prints the command to install CUDA and falls back to a CPU build. **It has not yet been run on a clean Debian/Ubuntu image**; its package logic is covered by tests.

### Desktop, web, or both

| Command | Result |
|---|---|
| `./install.sh` | the desktop app on a desktop session, the web service otherwise |
| `./install.sh --mode app` | the **Colibri** menu entry, `colibri-app`, and the GTK/WebKit window |
| `./install.sh --mode web` | `colibri-web`; add `--service` for a systemd user service |
| `./install.sh --mode both` | both front ends, sharing one config, one set of models and one engine |

**CPU-only:** add `--cpu` to skip the NVIDIA/CUDA check and build for the CPU. It works, but it is much slower; no CPU benchmark is claimed here.

**Other platforms:** the engine also supports macOS, Windows, AMD GPUs through HIP/ROCm, and Vulkan. Those paths are upstream's and are **not** set up by this fork's installer — use `start-here.sh` (Linux/macOS), `START-HERE.bat` (Windows), and [GPU_BACKENDS.md](GPU_BACKENDS.md).

### Installer options

| Option | Effect |
|---|---|
| `--model fast` (default) | IQ2_XS: 24 GB, ~31 tok/s |
| `--model quality` | IQ3_S: 31 GB, ~11 tok/s |
| `--model both` | both (44 GB; the shared 11.5 GB file is stored once) |
| `--model none` / `--no-model` | build and install, download nothing |
| `--yes` | no questions |
| `--cpu` | skip CUDA and build for the CPU |
| `--mode app\|web\|both` | which front end to install |
| `--service` | with `--mode web`, install a systemd user service |

<details>
<summary><b>Run the engine directly</b></summary>

```sh
export CUDA_HOME=/opt/cuda PATH=/opt/cuda/bin:$PATH          # Arch + CUDA

c/coli web --model ~/colibri-models/qwen4-uncensored-iq2xs.colibri \
  --vram 8 --ctx 16384 --ram 9 --port 8100 --ui-port 8890 --no-browser
c/coli stop --port 8100                                       # always pass --port
c/coli status · c/coli logs -n 50 · c/coli doctor
c/coli plan --model <dir> --vram 8 --ctx 16384
c/coli tune --model <dir>
c/coli tui  --model <dir>
make -C c qwen38 qwen36 ARCH=native CUDA=1 CUDA_HOME=/opt/cuda CUDA_ARCH=native
```

</details>

## Documentation

| Document | What it covers |
|---|---|
| **[Project overview](docs/PROJECT_OVERVIEW.md)** | what the fork adds, quick start, model and context choices |
| **[Development](docs/DEVELOPMENT.md)** | install, run, update, uninstall, build/test commands, the reference machine and measurements |
| **[Architecture](docs/ARCHITECTURE.md)** | components, ports, window lifecycle, web service, remote mode, per-model settings |
| **[Colibri Code](docs/AGENT.md)** | architecture, all tools, permissions, hard-deny list, sandbox, skills, notes, tests |
| **[Safety model](docs/AGENT.md#security-model)** | route hardening, approvals, the command classifier, what is best-effort |
| **[Deployment](docs/DEPLOYMENT.md)** | Kaggle summary, remote model mode, coolpilot |
| **[Kaggle guide](deployment/kaggle/README.md)** | the notebook, password gate, ngrok, limits, troubleshooting |
| **[Troubleshooting](docs/TROUBLESHOOTING.md)** | problems that each cost real time once |
| **[Fork notes](docs/FORK.md)** | remotes, upstream merge policy, patched files, publishing checklist |
| **[GPU backends](GPU_BACKENDS.md)** | CUDA and HIP/ROCm builds, Windows DLL notes |
| **[Contributing](CONTRIBUTING.md)** | upstream's development and oracle-check rules |
| **[Upstream README](docs/UPSTREAM-README.md)** | the engine: model families, GPUs, benchmarks, APIs |

## Project status

| Check | Result |
|---|---|
| UI/agent suite (fake model, gate, web service, installer, notebook) | **464 tests, pass** |
| Upstream README/family and settings-doc tests | **67 tests, pass** |
| Installer tests | **8 tests, pass** |
| Graded agent tasks against the real model | **7/7**, both quantizations |
| Installer on a clean Arch install | **not run** (tested in an isolated home on Arch) |
| Installer on a clean Debian/Ubuntu image | **not run** (package logic tested only) |
| Finished Kaggle notebook, end to end | **not run** (engine build and an earlier model test ran on T4s) |
| Windows/macOS through this fork's installer | **not supported** (use upstream's setup) |
| Image input | **not downloaded** (the model runs text-only here) |

Known limitations: compressed models can be a little less accurate; a 35B model with ~3B active parameters is not a frontier model; Auto mode is best-effort and should be used on work you can undo; online search sends your search words to DuckDuckGo (or your SearXNG). The full list is in [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

## Repository layout

<details>
<summary><b>Show the tree</b></summary>

```text
install.sh                  one-command installer (pacman/apt; app/web/both; idempotent)
omarchy/                    GTK window, colibri-web service, launchers, systemd unit
ui/                         upstream chat page + this fork's agent
  agent/                    Colibri Code server side: runner, tools, permissions, sandbox, skills, notes, store
  agent.js, agent.css       Colibri Code page
  model_profiles.py         per-model engine flags
  tests/                    unit, browser and real-model tests
c/                          upstream engine and launcher: coli, openai_server.py, qwen36.c, qwen38.c, colibri.c, backend_cuda.cu
colibri/                    pip-installable `coli` entry point
deployment/kaggle/          start.sh, gate.py, ngrok.py, make_notebook.py, guide
notebooks/                  kaggle_gpu.ipynb (generated by deployment/kaggle/make_notebook.py)
docs/                       upstream docs + this fork's docs
desktop/                    upstream Tauri shell (not used by this fork)
site/, docker/, assets/     upstream site, container files and logo
```

</details>

## Credits and licence

The engine is **[JustVugg/colibri](https://github.com/JustVugg/colibri)** by Vincenzo Fornaro and its contributors. This fork keeps the engine under the same **Apache-2.0** licence; see [LICENSE](LICENSE), [NOTICE](NOTICE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

The bundled models are Qwen4-35B-A3B by the Qwen team, quantized by AtomicChat. Each model has its own licence — check it before you use or redistribute it. This fork's additions (installer, window, web service, Colibri Code, Kaggle scripts) are by [ahmad-el-abdallah](https://github.com/ahmad-el-abdallah) and are under the same Apache-2.0 licence.
