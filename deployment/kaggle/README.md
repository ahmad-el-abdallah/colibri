# Run Colibri on a Kaggle GPU and open it from your laptop

You open a Kaggle notebook, press **Run All**, get an HTTPS address from ngrok, open it in your laptop's browser, log in with a password, and use the
whole app (chat, Models page, Colibri Code) while the model runs on Kaggle's GPU. Your own computer is not involved, and your local setup is not changed.

```
laptop browser --HTTPS--> ngrok --> gate.py (password, 0.0.0.0:8090) --> the page's server (127.0.0.1:8091) --> the engine (CUDA, Kaggle GPU)
```

**Read this first**

- Anyone who has the address **and** the password can use the model **and run commands in the notebook** (Colibri Code runs a shell). Use a long password and do not share the address.
- **Speed is not guaranteed.** An earlier test on 2x Tesla T4 (IQ3_S) wrote about 5 tokens a second and read prompts at 6-10 tokens a second, far below the RTX 4060 laptop this project was tuned on
  (11 and 168). The measured numbers of this notebook are in [What was measured](#what-was-measured). Judge it on your own work.
- Kaggle's rules on tunnels were not read and not verified. Check them yourself.
- **This notebook has not been run on Kaggle yet.** What was run: the engine build and an earlier model test on Kaggle's T4s (a different launcher), and this whole flow (`start.sh`, `gate.py`, a browser logging in, the Models page, a Colibri Code task, a streamed chat) **on a laptop**, on ports 8090, 8091 and 8101. The first Kaggle run of the finished notebook, and running it in Kaggle's interactive editor (and any idle timeout the editor has), are untested.

## 1. Put the project on GitHub

The notebook clones your repository, so these files must be there: `deployment/kaggle/`, `notebooks/kaggle_gpu.ipynb`.

```sh
git status                 # check what you are about to publish: no models, tokens or logs
git push origin main
```

If you moved or renamed the repository, change `REPO_URL` (and `REF`) at the top of Cell 2.

## 2. Create the Kaggle notebook

1. kaggle.com, **Code**, **New Notebook**, then **File, Import Notebook** and upload `notebooks/kaggle_gpu.ipynb` (download it from GitHub first).
2. In the right panel, **Settings**: **Accelerator**, choose **GPU T4 x2** (or the one that works for you); **Internet**, switch **On**. Internet and GPU both need a phone-verified Kaggle account.

## 3. Add the secrets (never type them into a cell)

**Add-ons, Secrets, Add secret**, then switch each one **on for this notebook**:

| Secret | Needed | What |
|---|---|---|
| `NGROK_AUTHTOKEN` | yes | the tunnel authtoken from dashboard.ngrok.com, *Getting Started, Your Authtoken* (not an `ngrok_pat_...` API key) |
| `COLIBRI_PASSWORD` | recommended | the password for the address, at least 8 characters. If it is missing the notebook generates one and **prints it in the output, which the saved notebook keeps** |
| `NGROK_DOMAIN` | optional | your free static domain from dashboard.ngrok.com, *Domains* (for example `my-name.ngrok-free.app`): the address is then the same every time |
| `COLIBRI_API_KEY` | optional | a key (at least 24 characters) that lets **your laptop's Colibri use this model**, so Colibri Code can work on your local files ([how](#11-colibri-code-on-your-own-files-with-the-kaggle-model)). Make one with `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'` |
| `HF_TOKEN` | optional | only for private Hugging Face models; the default model is public |

## 4. Run it

Press **Run All**. Cell by cell:

| Cell | Does | Takes |
|---|---|---|
| 1 | shows Python, the GPU, CUDA, RAM, disk, whether the Internet is on | seconds |
| 2 | clones the repository into `/tmp/colibri` | seconds |
| 3 | checks for git, curl, make, gcc and python3 (installs only what is missing; never touches Kaggle's CUDA or PyTorch) | seconds |
| 4 | reads the secrets, sets quant (`IQ2_XS` or `IQ3_S`), context window and GPU choice | seconds |
| 5 | `start.sh`: builds the engine (about 5 minutes the first time), downloads and checks the model, imports it, starts the engine, the page's server and the gate; returns when all answer | 10-15 minutes the first time |
| 6 | opens the ngrok tunnel and **prints the public address** | seconds |
| 7 | keeps running: every 30 seconds checks the app and the tunnel, and prints the log tails if something fails | until you stop it or `MAX_HOURS` (10) |

Cell 7 is the one that stays busy, on purpose: it is what keeps a notebook run alive.

## 5. Open it from your laptop

Open the address Cell 6 printed (with `NGROK_DOMAIN` it is the same every time). ngrok's free plan first shows a **"Visit Site"** page: click it. Then the Colibri login: type `COLIBRI_PASSWORD`.
Everything works as on your own machine: chat, the Models page, Colibri Code. Colibri Code's folder is a folder **on the Kaggle machine**; give it one under `/tmp` (for example `/tmp/work`), not `/kaggle/working`.

## 6. What it starts, and the settings

`deployment/kaggle/start.sh` is the single entry point (`--check` validates without downloading or starting; `status`; `stop`). It reads environment variables (the notebook sets them in Cell 4):

| Variable | Default | Meaning |
|---|---|---|
| `COLIBRI_PASSWORD` | generated | gate password (at least 8 characters); `COLIBRI_AUTH=off` removes it, with a loud warning |
| `COLIBRI_QUANT` | `IQ2_XS` | `IQ2_XS` (24 GB download) or `IQ3_S` (31 GB, better quality); the two with pinned SHA-256 checks |
| `COLIBRI_CTX` | `16384` | context window |
| `COLIBRI_GPU` | `all` | `all`, one device like `0`, or `none` for the CPU |
| `COLIBRI_PORT` / `COLIBRI_UI_PORT` / `COLIBRI_API_PORT` | `8090` / `8091` / `8100` on Kaggle (`8101` elsewhere: 8100 is the desktop window's engine) | the gate (public side), the page's server and the engine's API (both loopback only). It refuses to start when one is already in use by something it did not start, and `stop` only stops what it started |
| `COLIBRI_BIND` | `0.0.0.0` on Kaggle, else `127.0.0.1` | where the gate listens; `--public` forces `0.0.0.0` |
| `COLIBRI_WORK` | `/tmp/colibri-work` | models, logs, pids. Refused inside `/kaggle/working` |

Run elsewhere (any Ubuntu/Debian machine with a GPU and CUDA, or without one): `COLIBRI_PASSWORD='...' deployment/kaggle/start.sh`. Locally it listens on `127.0.0.1:8090` only, and your existing local installation (`colibri-app`, `install.sh`) is not touched.

**Why a gate?** The app only lets a caller on the same machine open its Models page and Colibri Code. Behind a tunnel that check would refuse you, and the app's own switch for it (`--allow-remote-ui`) opens those pages to everyone with no key.
`gate.py` asks for the password first, then presents each request to the app as a same-machine request, so the app's own checks stay as they are. The login cookie is `HttpOnly; SameSite=Strict` (and `Secure` over HTTPS); failed logins are slowed down and then blocked; the password is never logged.

## 7. Security notes

- The password is the only protection of a shell in the notebook. Do not use `COLIBRI_AUTH=off` on Kaggle.
- The secrets are removed from the environment of the engine, the page's server and every command Colibri Code runs. Colibri Code still runs as the same user as the tunnel program, so a command it is *tricked* into running (for example by a web page it read with Search on) could read that program's memory. Prefer **Build** mode (it asks before every command) over **Auto** here, keep **Search** off unless you need it, and **reset the ngrok authtoken** when you are done.
- Nothing is committed: tokens come from Kaggle Secrets, and the notebook stores no output. Do not paste a token into a cell.
- A notebook version saved with its output keeps whatever was printed, including a generated password.

## 8. Troubleshooting

| What you see | Why, and what to do |
|---|---|
| Cell 1: "GPU none found" | Settings, Accelerator, choose a GPU, and restart the session |
| Cell 1: Internet OFF | Settings, Internet, On (needs a phone-verified account) |
| Cell 4 stops: `NGROK_AUTHTOKEN is missing` | add the secret **and** switch it on for this notebook; run Cell 4 again |
| Cell 5: `nvcc was not found` | the GPU is there but no CUDA toolkit: it builds for the CPU (very slow). Pick a different accelerator image |
| Cell 5: the build fails | the log is `/tmp/colibri-work/logs/build.log`; `start.sh` already retries with the Pascal/Turing preset (`portable-pre-ampere NO_TC=1`). Cell 7 prints the tail |
| Cell 5: `wrong size` or `checksum mismatch` | an interrupted download: run Cell 5 again, it resumes and verifies |
| Cell 5: `only N GB free` | `/tmp` is too small for the model: use `IQ2_XS` |
| Cell 5: the engine stops while loading | out of GPU memory: lower `CTX` (8192) or set `GPU = "0"`; read `engine.log` |
| Cell 6: `ERR_NGROK_105` / `4018` | wrong authtoken (use the tunnel authtoken, not an API key) |
| Cell 6: `ERR_NGROK_108` | your free ngrok account allows one session at a time: stop the other tunnel |
| Cell 6: `ERR_NGROK_334` | the static domain is in use by another running tunnel |
| the address shows 502 | the app is still starting or stopped: Cell 7 shows the logs |
| "Too many attempts" at login | wait; each wrong password slows the next, and five wrong ones block that address for a while |
| very slow answers | see the speed note at the top; try `IQ2_XS`, `GPU = "0"`, or a smaller context |

## 9. Limits of a Kaggle session

- A session runs for **about 12 hours at most**, GPU time is limited per week (about 30 hours), and **everything outside `/kaggle/working` is deleted when the session ends** (the model is downloaded again each time; on the test it took a few minutes).
  The notebook keeps its big files in `/tmp` on purpose: `/kaggle/working` is limited to 20 GB and is saved as the notebook's output.
- Starting a GPU run can wait in Kaggle's queue: **about 20 to 55 minutes** were measured.
- Kaggle's log of a *batch* run is only readable after it ends; that is why the address should be fixed with `NGROK_DOMAIN`.

## 10. After a session ends

Run the notebook again (Run All). With `NGROK_DOMAIN` the address is the same; the model is downloaded again and the engine rebuilt (the build is about 5 minutes). Nothing is kept between sessions.

## 11. Colibri Code on your own files with the Kaggle model

On the notebook's own address, Colibri Code works on folders **on the Kaggle machine** (it runs there). To use Kaggle's GPU for the model while Colibri Code edits and runs commands on **your laptop's files**, run a normal Colibri on the laptop and point it at the notebook's model:

```
laptop: Colibri (browser, 127.0.0.1:8090) = the page, Colibri Code, YOUR files, YOUR approvals, Undo, sandbox
            | only model requests: HTTPS + the model key
            v
        ngrok -> gate.py (the key opens text generation, the model list and read-only status: never the page, Colibri Code, images or a shell) -> the engine on Kaggle's GPU
```

1. In Kaggle's Secrets add **`COLIBRI_API_KEY`** (a long random value) and switch it on for the notebook; also set `NGROK_DOMAIN` so the address is the same every session. Run the notebook as usual. Cell 6 prints the two commands below (never the key).
2. On the laptop, once: `colibri-web remote set https://<your-address>` and paste the same key at the hidden prompt (or `COLIBRI_REMOTE_KEY=... colibri-web remote set <address>`). It checks the address and the key, saves the key in `~/.config/colibri-app/remote.key` (mode 600; the config file holds only the address).
3. `colibri-web start --remote` (the first time for an address it asks you to confirm), then open <http://127.0.0.1:8090>. Colibri Code now shows **"model on <address>"** next to the folder. `colibri-web status` shows the remote's state; `colibri-web stop` stops only the local page; `colibri-web remote clear` forgets the address and key.

What this means:
- **Your files and commands stay on the laptop.** Reading, editing, running commands, approvals, Undo, the sandbox and the project notes are all local. **Every prompt goes to Kaggle, including the text of files the agent reads**: do not point it at folders with secrets. Use **Build** mode (it asks before every command).
- The key lets someone use your **model** (and your Kaggle GPU time) but **never** the notebook's page, its Colibri Code or a shell: the gate refuses those paths with a valid key. Wrong keys are counted separately from wrong passwords. To rotate it, change the Kaggle Secret and run `colibri-web remote set` again.
- The model's output can contain commands that the local Colibri Code will *propose*: the approvals and the command classifier still apply. Read the cards.
- The local server starts with the key in its environment only (never on a command line), and there is **no local engine** in this mode (nothing is loaded on your GPU). The Models page is not available (the model is chosen in the notebook).
- **It will be slow if the notebook's engine is slow** (every request also pays about 0.9 s through the tunnel, and Colibri Code sends long prompts: see the speed notes above).
- Verified on a laptop with the real engine behind the real gate, the model key and a second local Colibri in remote mode (the "remote" was `127.0.0.2`, so no internet was involved): the chat view's calls, streaming, and two complete Colibri Code tasks that fixed a bug in a **local** folder (one ran to `done` in 92 s). The gate refused the key for `/agent/state`, `/`, images and everything else outside the model's routes. **Not verified through real Kaggle and ngrok.**
- The local page polls the remote's `/health` every few seconds (about 500 calls in ten minutes in the test). Through ngrok each is a round trip that counts against your ngrok plan's request allowance: check it, and close the page when you are not using it.

## What was measured

(Kaggle, Dec 2026, 2x Tesla T4 15 GB, CUDA 13.0, 4 cores, 31 GB RAM, Ubuntu 24.04, a phone-verified account.)

| | |
|---|---|
| Engine build with CUDA (`CUDA_ARCH=native`) | 286 s |
| ngrok tunnel | streams piece by piece; 105 s of silence and 150 s of keepalives pass; about 0.9 s added to each request |
| Cloudflare quick tunnels | rate limited (HTTP 429) on a second try and buffered the stream: not used |
| Earlier engine test (IQ3_S, both T4) | about 5 tok/s writing, 6-10 tok/s reading a prompt, 5-50 s to the first word |
| Queue before a GPU run | about 20 to 55 minutes |
| Unit tests on the Kaggle machine | 365 ran; 2 failed because the notebook runs as root (folder-permission tests), not because of the engine |
| This notebook, end to end on Kaggle | *not yet measured, see the notes at the top* |

On a laptop (not on Kaggle), the same code path (`start.sh` and `gate.py` for real, a browser logging in, the Models page, a Colibri Code task, a streamed chat) was run end to end through the gate: it worked.

## Files

| File | |
|---|---|
| `deployment/kaggle/start.sh` | the one command that starts everything (`--check`, `status`, `stop`) |
| `deployment/kaggle/gate.py` | the password front door and reverse proxy (standard library only) |
| `deployment/kaggle/ngrok.py` | downloads ngrok, opens the tunnel in the background, prints the address |
| `deployment/kaggle/make_notebook.py` | writes `notebooks/kaggle_gpu.ipynb` (so its structure can be tested) |
| `notebooks/kaggle_gpu.ipynb` | the seven-cell notebook |
| `ui/tests/test_kaggle_gate.py`, `ui/tests/test_kaggle_notebook.py` | tests (run by `python3 -m unittest discover -s ui/tests`) |
