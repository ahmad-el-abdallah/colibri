# Architecture

How the pieces fit together: the engine, the gateway, the page server, Colibri Code, and the two ways to run them (desktop window or web service).

## Components

```
┌──────────────────────────────────────────────────────────────────┐
│  c/coli web  (Python launcher)                                    │
│                                                                   │
│  c/qwen38, c/qwen36 …   ── C/CUDA engine, holds the model         │
│           ▲                                                       │
│           │ local HTTP                                            │
│  c/openai_server.py     ── OpenAI-compatible gateway (/v1, /health)│
│           ▲                                                       │
│  ui/server.py           ── chat page, Models page, Colibri Code   │
│           ▲                 (stdlib only, 127.0.0.1:8890)          │
└───────────┼──────────────────────────────────────────────────────┘
            │
   ┌────────┴─────────┐
   │                  │
omarchy/colibri_app.py   omarchy/colibri_web.py
GTK3 + WebKit window     headless page on 127.0.0.1:8090
(starts/stops the        (same page in a browser; never takes
 service with it)         over an engine it did not start)
```

- **Engine** (`c/`): upstream colibri. MoE models keep hot experts in VRAM, warm ones in RAM, cold ones on SSD.
- **Gateway** (`c/openai_server.py`): OpenAI-compatible API, plus the UI's own routes (models, health, proxy).
- **Page server** (`ui/server.py`): the chat UI, Models page and the `/agent/*` routes for Colibri Code. Standard library only.
- **Colibri Code** (`ui/agent/`): a server-side tool loop; the page is a viewer and approver (see [AGENT.md](AGENT.md)).
- **Window / web service** (`omarchy/`): thin front ends that own the process lifecycle.

## Ports

| Port | Default | What |
|---|---|---|
| API | **8100** | gateway (`/health`, `/v1/chat/completions`, `/models/*`) |
| Page | **8890** | `ui/server.py`, used by the desktop window |
| Web | **8090** | `colibri-web`'s page (it proxies to the API) |

Port 8000 is deliberately avoided: something else on the reference machine already uses it.

## Desktop window (`omarchy/colibri_app.py`)

A GTK3 + WebKit2 (4.1) window around `ui/server.py`. `omarchy/colibri-app` is a launcher; the installer copies both to `~/.local/share/colibri-app/` and `~/.local/bin/`. It is **not** the upstream Tauri app in `desktop/`.

**Lifecycle**

1. If `/health` already answers on the API port, **attach** (do not stop the engine on close).
2. Otherwise start `c/coli web --model M --vram V --ctx C --ram R --port P --ui-port U --no-browser` in its own session (`start_new_session=True`, `PR_SET_PDEATHSIG`), logging to `~/.local/share/colibri-app/server.log`. Free ports are chosen if the configured ones are taken.
3. Show a "loading the model" page while `/health` returns 503 (about 5–10 s), then load `http://127.0.0.1:<ui_port>/`.
4. On close (window, SIGINT, SIGTERM): `coli stop --port P`, then `killpg` as a fallback. Measured ~3.6 s; engine, ports and pidfile all gone.
5. If `coli` or `model` is missing: "Colibri is not set up", and **Set up / repair** runs `setup_cmd` in a terminal (`xdg-terminal-exec`) and polls `setup.status` (`running` / `ok` / `failed`).

**Page recovery.** Attaching to a running engine used to load the page without checking that `ui/server.py` was up. `poll()` now checks the page too and starts `ui/server.py` itself as a child (up to 5 tries); a failed page load triggers the same repair. Tested with GTK stubbed (`ui/tests/test_app_recover.py`).

**Things that matter**

- Run with **`/usr/bin/python3`**: the mise Python cannot import `gi`.
- `WEBKIT_DISABLE_DMABUF_RENDERER=1` is set; without it WebKit fails on this Wayland setup.
- Chats and settings live in WebKit storage under `~/.local/share/colibri-app/webdata` (persistent).
- After updating the repo, copy `omarchy/colibri_app.py` to `~/.local/share/colibri-app/` (the window runs that copy).

## Web service (`omarchy/colibri_web.py`)

`colibri-web` serves the same page on **http://127.0.0.1:8090** with no window and no GTK: for servers, cloud machines and containers.

| Command | Does |
|---|---|
| `start [--port 8090] [--no-wait]` | background; waits for the page; prints `READY http://127.0.0.1:8090` |
| `run` | foreground (systemd / container) |
| `stop` | stops what it started |
| `status` | running?, address, engine state, model, log path |
| `logs [-n 50]` | tail of `~/.local/share/colibri-app/web.log` |

**Behaviour**

- Same settings as the window (`~/.config/colibri-app/config.json`); `web_port` (8090) is optional.
- If 8090 is taken it refuses (you asked for that address). A busy API port that is not an engine is skipped to the next free one.
- **An engine that already runs is used, not taken over**: it starts only the page in front of it, and `stop` stops only that. An engine it started itself is stopped with `coli stop --port`.
- **Local only**: every address is `127.0.0.1`; there is no listen-elsewhere option (the agent can run commands). For a remote machine use an SSH tunnel with the same port on both ends: `ssh -L 8090:127.0.0.1:8090 user@host`.
- Not set up: says exactly what is missing and exits 3.

**Remote model mode.** `colibri-web remote set <https-address>` saves another gateway's address and key (for example the Kaggle notebook's); `colibri-web start --remote` runs only the local page with `--backend <address>` and `COLI_API_KEY` in its environment, so files, commands, approvals and Undo stay local while the model is remote. Only `https://` is accepted (plain `http://` for loopback). The key is kept in `~/.config/colibri-app/remote.key` (mode 600). See [DEPLOYMENT.md](DEPLOYMENT.md#remote-model-mode).

**systemd.** `--service` installs and enables `~/.config/systemd/user/colibri-web.service` (`ExecStart=colibri-web run`). On a server, `loginctl enable-linger $USER` keeps it running after logout.

## Per-model engine settings (`ui/model_profiles.py`)

Settings tuned for one model can crash the next. The config can hold per-model overrides:

```json
"models": {
  "/home/you/colibri-models/qwen3-coder-30b": {
    "vram": 7, "ctx": 8192, "ram": 8,
    "env": { "COLI_CUDA_CHAIN_POOL_GB": "1.0" }
  }
}
```

`model_profiles.apply()` rewrites `--vram/--ctx/--ram` and the environment for the model being started: its own profile, else the defaults. Used by `ui/models.py` `switch_model` and `omarchy/colibri_app.py` `start_service`. Paths are compared by real location. The context window chosen on the Models page is saved the same way (`model_profiles.set_ctx`).

## How upstream code is patched

Everything for the window, web service, agent and Kaggle is **new files** (`omarchy/`, `ui/agent/`, `ui/agent.js`, `ui/agent.css`, `ui/model_profiles.py`, `install.sh`, `deployment/kaggle/`), plus a handful of small edits:

- `ui/models.py`: survive repeated model switches; apply per-model profiles; save/read the chosen context window.
- `ui/server.py`: agent routes/static files; skip the ngrok browser warning for non-loopback backends.
- `ui/index.html`: stylesheet link, rail button, agent section, script tag.
- `ui/agent/tools.py`: secret filter also strips names ending in `TOKEN`.

No upstream model, engine or doc file is rewritten. Details and merge policy: [FORK.md](FORK.md).

## Repo map

```
c/                     upstream engine + launcher (coli, openai_server.py, qwen36.c, qwen38.c, …)
ui/                    upstream chat UI (server.py, index.html, models.py) + our agent
  agent/               Colibri Code server side (see AGENT.md)
  agent.js, agent.css  Colibri Code page
  model_profiles.py    per-model engine flags
  tests/               unit, browser and real-model tests
omarchy/               GTK window, web service, launchers, systemd unit
install.sh             one-command installer (pacman/apt; app/web/both)
deployment/kaggle/     Kaggle start.sh, gate.py, ngrok.py, make_notebook.py, README
notebooks/             kaggle_gpu.ipynb (generated)
docs/                  upstream docs + this fork's docs
desktop/, docker/, site/, tests/   upstream
```

## Tests that cover this

- `ui/tests/test_app_recover.py`: the window starts the page when it is down.
- `ui/tests/test_colibri_web.py`, `test_remote_model.py`: web service lifecycle, attach, remote mode.
- `ui/tests/test_installer.py`: installer syntax, options, package lists, root without sudo.
- `ui/tests/test_kaggle_gate.py`, `test_kaggle_notebook.py`: gate auth and notebook structure.
