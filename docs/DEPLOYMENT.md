# Deployment

Ways to run this fork beyond the default desktop window: a headless web service (see [ARCHITECTURE.md](ARCHITECTURE.md#web-service-omarchycolibri_webpy)), the Kaggle notebook, a remote model, and the coolpilot control panel.

## Kaggle GPU notebook

The full guide is **[`deployment/kaggle/README.md`](../deployment/kaggle/README.md)** — it stays next to the scripts it describes. Summary:

1. Put the repo on GitHub; `deployment/kaggle/` and `notebooks/kaggle_gpu.ipynb` must be there.
2. On Kaggle: **New Notebook → File, Import Notebook**, upload `notebooks/kaggle_gpu.ipynb`. In **Settings**, pick **GPU T4 x2** and switch **Internet On**.
3. **Add-ons → Secrets**: `NGROK_AUTHTOKEN` (required), `COLIBRI_PASSWORD` (recommended), optionally `NGROK_DOMAIN` and `COLIBRI_API_KEY`. Switch each on for the notebook; never type a token into a cell.
4. **Run All**. Cell 5 (`start.sh`) builds the engine, downloads/checks the model, imports it, and starts the engine, page server and gate (10–15 min the first time). Cell 6 prints the public HTTPS address. Cell 7 keeps the run alive.
5. Open the address, click through ngrok's "Visit Site" page, log in with `COLIBRI_PASSWORD`. Colibri Code's folder is on the **Kaggle machine** (use something under `/tmp`, not `/kaggle/working`).

```
laptop browser --HTTPS--> ngrok --> gate.py (password, 0.0.0.0:8090)
       --> page server (127.0.0.1:8091) --> engine (CUDA, Kaggle GPU)
```

**Why a gate?** The app only lets a same-machine caller open its Models page and Colibri Code. Behind a tunnel that check would refuse the user, and `--allow-remote-ui` opens those pages to everyone with no key. `gate.py` asks for the password, then presents each request to the app as a same-machine request, so the app's checks stay as they are. The cookie is `HttpOnly; SameSite=Strict` (`Secure` over HTTPS); failed logins are slowed and then blocked; the password is never logged.

**Security**: the password is the only protection of a shell in the notebook. Do not use `COLIBRI_AUTH=off` on Kaggle. Secrets are removed from the engine's, the page's and every agent command's environment; the agent still runs as the same user as the tunnel, so prefer **Build** mode, keep **Search** off unless needed, and reset the ngrok authtoken afterwards. A saved notebook version keeps whatever was printed, including a generated password.

**Files**: `start.sh` (single entry point: build, model, engine, page, gate; `--check`, `status`, `stop`), `gate.py`, `ngrok.py`, `make_notebook.py`, `notebooks/kaggle_gpu.ipynb`. Tests: `ui/tests/test_kaggle_gate.py`, `test_kaggle_notebook.py`.

**Limits**: a Kaggle session lasts about 12 hours (about 30 GPU hours/week), and everything outside `/kaggle/working` is deleted when it ends, so the model is downloaded again each time. GPU queue waits of 20–55 minutes were measured. Speed is not guaranteed: an earlier 2×T4 test wrote about 5 tok/s.

## Remote model mode

Use a Kaggle (or any) Colibri gateway as the model while files, commands, approvals and Undo stay on your laptop:

1. On Kaggle, add `COLIBRI_API_KEY` (≥24 characters, e.g. `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`) and switch it on; set `NGROK_DOMAIN` so the address is stable. Cell 6 prints the two commands below (never the key).
2. On the laptop: `colibri-web remote set https://<your-address>` and paste the key at the hidden prompt (or `COLIBRI_REMOTE_KEY=… colibri-web remote set <address>`). It checks the address and key and keeps the key in `~/.config/colibri-app/remote.key` (mode 600); the config holds only the address.
3. `colibri-web start --remote` (the first time for an address it asks for confirmation), then open <http://127.0.0.1:8090>. Colibri Code shows **"model on \<address\>"**. `colibri-web status` shows the remote's state; `stop` stops only the local page; `colibri-web remote clear` forgets the address and key.

- **Files and commands stay local**; **every prompt goes to the remote, including the text of files the agent reads**: do not point it at folders with secrets. Use **Build** mode.
- The key opens **only** text generation, the model list and read-only status — never the notebook's page, Colibri Code, images or a shell. Wrong keys are counted separately from wrong passwords.
- No local engine runs in this mode; the Models page is not available (choose the model in the notebook).
- Each request pays about 0.9 s through the tunnel, and the local page polls the remote `/health` every few seconds (about 500 calls in ten minutes in the test), which counts against an ngrok plan.
- Verified on a laptop with the real engine behind the real gate and a second local Colibri in remote mode (the "remote" was `127.0.0.2`, so no internet): chat, streaming and two complete Colibri Code tasks that fixed a bug in a **local** folder. **Not verified through real Kaggle and ngrok.**

## coolpilot

**coolpilot** is the owner's separate project (`~/Documents/coolpilot`, repo `ahmad-el-abdallah/coolpilot`, public): a local control panel for the ASUS laptop (power modes, fans, GPU, battery, displays, Docker…). It is a Flask backend (Waitress, runs as **root** on `127.0.0.1:8787`) plus a React 19 / TypeScript / Vite frontend. It is **not** the colibri window; if a request says "coolpilot", it means this project.

### The Colibri page

A sidebar section "Local AI" with a **Colibri** page (also in Ctrl+K search):

- status badges: NVIDIA driver, CUDA toolkit (`/opt/cuda/bin/nvcc`), engine built, default model present, app installed, running now (`GET http://127.0.0.1:8100/health`);
- a **Models** card: every folder of `~/colibri-models` with its picker name and size, badges *default* (the window config's `model`) and *running now* (`/tmp/coli-serve-<port>.pid`, written by `coli serve` and by `coli web`, so it follows a picker switch), and **Make default** (rewrites only `model` in `~/.config/colibri-app/config.json`, to a listed folder only);
- the model choice for Set up (`install.sh --model fast|quality|both|none`, a segmented control with the differences table), "CPU only", a confirm dialog; **Set up / repair** and **Open Colibri**;
- the tail of `install.sh`'s log.

Backend: `backend/coolpilot/colibri.py` with `GET /api/colibri`, `POST /api/colibri/setup` (`{variant, cpu}`, `variant` whitelisted to `none|fast|quality|both`; the old `{model: bool}` still works), `POST /api/colibri/default` (`{path}`) and `POST /api/colibri/open`. Because the backend is root and the installer needs a password for `pacman`, **it does not run the installer itself**: it opens `xdg-terminal-exec bash -lc <wrapper>` in the desktop user's session (`diag._as_user`) and only reads `~/.local/share/colibri-app/setup.status` and `install.log`. If the launcher dies, the status becomes `failed` instead of staying `running`.

It finds the installer at `~/colibri/install.sh` or `~/Documents/colibri/install.sh`, else downloads it from the raw GitHub URL. Page: `frontend/src/pages/Colibri.tsx`; tests: `backend/tests/test_colibri.py` (`cd backend && uv run pytest`); docs: coolpilot's `docs/pages.md`.

### Changing it, and deploying

- If `install.sh`'s location, flags (`--model` values), the status-file contract, the import folder names or the `coli-serve-<port>.pid` format change here, update `colibri.py` and its tests there.
- coolpilot's installed copy is `/opt/coolpilot` (a stale snapshot until redeployed): run `sudo ./install.sh` in `~/Documents/coolpilot` (needs the owner's password; an assistant cannot do it). After frontend changes run `npm run build` (the built `frontend/dist/` is committed).
- Visual check without root: `cd backend && uv run python tests/demo_server.py` serves the UI on port 8790.
- Not verified end to end: pressing Set up in the deployed service, and "Open Colibri" launched from the root service.
