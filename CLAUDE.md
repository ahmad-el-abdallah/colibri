# CLAUDE.md

Read this first in a new session. It is short on purpose: details live in the fork docs under `docs/`.

## What this repo is

A **fork of [JustVugg/colibri](https://github.com/JustVugg/colibri)** — a dependency-light local LLM engine in C with a Python launcher (`c/coli`) — plus an Omarchy/Arch installer, a desktop window, a coding agent and a Kaggle deployment. The owner is `ahmad-el-abdallah`.

- `origin` = https://github.com/ahmad-el-abdallah/colibri (public, branch `main`)
- `upstream` = https://github.com/JustVugg/colibri (`git fetch upstream && git merge upstream/main`)
- Old snapshot layout kept as tag `colibri-setup-v1`.

Upstream code is untouched except `README.md` (ours now; upstream's whole README is `docs/UPSTREAM-README.md`) and small patches in `ui/models.py`, `ui/server.py`, `ui/index.html` and `ui/agent/tools.py`. Full list: [docs/FORK.md](docs/FORK.md).

## What we added (everything else is upstream)

| Path | What |
|---|---|
| `install.sh` | One-command setup on Arch/Omarchy or Debian/Ubuntu: packages, NVIDIA/CUDA check, build, optional model, app install. Idempotent. |
| `omarchy/colibri_app.py`, `omarchy/colibri-app` | GTK3 + WebKit window: starts `coli web`, shows the chat, **stops the service when closed**, repairs the page if a switch ends it. |
| `omarchy/colibri_web.py`, `omarchy/colibri-web` | `colibri-web`: same page on `127.0.0.1:8090`, headless, for servers/containers; uses a running engine without stopping it; optional systemd unit. |
| `ui/agent/`, `ui/agent.js`, `ui/agent.css` | **Colibri Code**, the coding agent: a server-side tool loop with Plan/Build/Auto modes, approvals, sandbox, Undo, saved sessions, skills (always-on / on-request), `.colibri/PROJECT.md` notes, compaction, Think/effort, online search, slow-model mode. |
| `deployment/kaggle/`, `notebooks/kaggle_gpu.ipynb` | **Run the app on a Kaggle GPU** behind a password gate (`gate.py`) and an ngrok tunnel; optional remote-model mode. Never put a token in a cell or a file in the repo. |
| `docs/` | This fork's docs (below) + upstream's docs, untouched. |

## Documentation index

| File | Contents |
|---|---|
| [docs/PROJECT_OVERVIEW.md](docs/PROJECT_OVERVIEW.md) | what the fork is, quick start, model/context choices, feature list |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | requirements, install/run/update/uninstall, build and test commands, installer testing, reference machine and speed levers |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | components and data flow, ports, window lifecycle, web service, remote mode, per-model settings, repo map |
| [docs/AGENT.md](docs/AGENT.md) | Colibri Code reference: architecture, all tools, permissions matrix, hard-deny list, always-allow, sandbox, tool-call parsing, compaction, skills, notes, sessions, route hardening, tests |
| [docs/FORK.md](docs/FORK.md) | remotes, upstream merge policy, patched upstream files, git conventions, publishing checklist |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | Kaggle summary (full guide: [`deployment/kaggle/README.md`](deployment/kaggle/README.md)), remote model mode, coolpilot integration |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | problems that each cost real time once, testing traps, WebKit vs Chromium |
| [docs/UPSTREAM-README.md](docs/UPSTREAM-README.md) | upstream engine: model families, GPUs, benchmarks, APIs (unmodified apart from links) |

Upstream docs (`docs/SETTINGS.md`, `docs/ENVIRONMENT.md`, `docs/FORMATS.md`, `docs/qwen36.md`, …) are left where upstream expects them.

## The machine this runs on

ASUS TUF Gaming A15, Omarchy (Arch) + Hyprland on Wayland, **RTX 4060 Laptop 8 GB**, 16 GB RAM (about 14 usable), CUDA 13.4 at `/opt/cuda`, system Python 3.14. Models (Qwen4-35B-A3B Uncensored, MoE): **IQ2_XS, the default** (`~/colibri-models/qwen4-uncensored-iq2xs.colibri`, **30–32 tok/s**) and IQ3_S (`~/colibri-models/qwen4-uncensored.colibri`, 11–12 tok/s). GGUFs are in `~/models/`; their 11.5 GB second shard is one hardlinked file. Never force `Q38_MTP=1`. Context window (8k/16k/32k/64k) is per model, chosen on the Models page; 32k costs about 29% of decode speed, 64k about 50%. Details: [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#reference-machine-and-performance).

## Repo map

- `c/` engine and launcher: `coli`, `openai_server.py` (gateway), `setup_flow.py`, `Makefile`, engines `qwen36.c` / `qwen38.c` / `colibri.c` (GLM), `backend_cuda.cu`, `tests/`.
- `ui/` chat UI (`server.py`, `index.html`, `models.py`, stdlib only) + our agent; `desktop/` is upstream's Tauri shell (unused).
- `omarchy/` window and web service; `install.sh`; `deployment/kaggle/`; `notebooks/`.
- `docs/` upstream docs + this fork's docs; `site/`, `docker/`, `assets/`, `tests/` are minor upstream.

## Everyday commands

Run from the repo root; on Arch with CUDA, `export CUDA_HOME=/opt/cuda PATH=/opt/cuda/bin:$PATH` first.

```sh
make -C c qwen38 qwen36 ARCH=native CUDA=1 CUDA_HOME=/opt/cuda CUDA_ARCH=native   # build (GLM: target `colibri`)
c/coli import <first-shard>.gguf --out ~/colibri-models/<name>.colibri            # GGUF -> model dir (links, no copy)
c/coli plan --model <dir> --vram 8 --ctx 16384                                    # VRAM/RAM/SSD split
c/coli web  --model <dir> --vram 8 --ctx 16384 --ram 9 --port 8100 --ui-port 8890 --no-browser
c/coli stop --port 8100                      # stop defaults to 8000: always pass --port
c/coli tune --model <dir>                    # measure; last run kept the defaults
colibri-app                                  # the window (also in the Omarchy menu): starts and stops everything
make -C c test                               # upstream suite (see CONTRIBUTING.md for oracle checks)
```

Settings: `~/.config/colibri-app/config.json` (`model`, `vram` 8, `ctx` 16384, `ram` 9, ports 8100/8890, env `COLI_CUDA_CHAIN_POOL_GB=1.5`; `models` holds per-model overrides). Tests: `python3 -m unittest discover -s ui/tests` (also `ui/tests/real_tasks.py` against the live model; run with `COLI_AGENT_STATE=<scratch>`).

## Working agreements (the owner's preferences)

- **Ask before anything outward-facing or destructive**: pushing, creating or renaming repos, force pushes, deleting folders, `sudo`. Push to `origin` only when asked.
- **Commit identity** is the repo-local GitHub noreply email, never the personal Gmail. End commit messages with the attribution line the harness gives.
- Use the **advisor tool after every task**, before reporting done. Plan mode for bigger changes.
- Keep answers short and honest: say what was verified and what was not. Prefer fixing root causes over workarounds.
- Do not edit upstream files beyond what is needed; new notes go in this fork's `docs/` so `git merge upstream/main` stays conflict-free. Keep this file under 200 lines.

## Gotchas that cost time (full list: [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md))

- Port **8000 is already used** on this machine; we use 8100 (API) and 8890 (UI), 8090 for `colibri-web`.
- Dense models (e.g. Qwen3.8-27B) cannot stream experts from SSD: only MoE models benefit from colibri's tiering.
- Use `/usr/bin/python3` for GTK/WebKit: the mise Python cannot import `gi`.
- Never test with `pgrep -f "<script name>"` inside a shell whose own command line contains it: it matches itself.
- The assistant scratch directory (a tmpfs under `/tmp`) has about 7 GB free: do not build a model there.
- Closing the window runs `coli stop --port 8100`; `colibri-web` never stops an engine it did not start.

## Related projects

- **coolpilot** (`~/Documents/coolpilot`, repo `ahmad-el-abdallah/coolpilot`): the owner's laptop control panel (Flask + React). Its **Colibri page** opens `install.sh` in a terminal, lists models, sets the default and shows status. Details: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#coolpilot).
