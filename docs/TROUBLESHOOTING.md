# Troubleshooting

Each item cost real time once. Check here before debugging.

## Running colibri

| Symptom | Cause and fix |
|---|---|
| `coli web` fails with `Address already in use` | Something else listens on **port 8000** (and an old instance may hold 8100/8890). We use `--port 8100 --ui-port 8890`. Check with `ss -ltnp \| grep :81`. |
| `coli stop` says "nothing running" | It defaults to port 8000. Use `coli stop --port 8100`. |
| A second `coli web` fails right after the first | The first instance (often started in the background) still owns the ports. |
| CUDA not found / build says nvcc missing | CUDA is at `/opt/cuda`, not `/usr/local/cuda`. `export CUDA_HOME=/opt/cuda PATH=/opt/cuda/bin:$PATH`. |
| Engine is slow or swapping | The resident part is too big for 14 GB: lower `--ram` (9, not 8), cap `COLI_CUDA_CHAIN_POOL_GB`, lower `--ctx`. Details in [DEVELOPMENT.md](DEVELOPMENT.md#reference-machine-and-performance). |
| A dense 27B model is slow | Dense models read every weight per token; colibri's streaming only helps MoE models. |
| A picture request returns 400 | The model was imported without its `mmproj` vision file. |
| A switched model sits at "waiting for the model" for minutes | Check `~/.local/share/colibri-app/server.log` for `[CUDA] tensor allocation: out of memory` and `killed by signal 9`, and `curl :8100/health`. A model that does not fit VRAM + RAM re-reads experts from the SSD on every prompt. The window's flags are for Qwen4; switch back with the model picker. |
| A model is missing from the picker / Models page | The list shows `--models-dir` (the window passes none, and `coli web` has no such option) or colibri's default `~/colibri-models`, plus the running model's folder. Keep import folders in `~/colibri-models`; the big GGUFs can stay anywhere. The list is cached for 30 s. |
| "Could not connect to 127.0.0.1: Connection refused" (chat page gone, engine fine) | Two causes, both fixed: a second model switch ended the UI server (it now follows the gateway an earlier switch started), and the window attached without checking the page (it now starts `ui/server.py` itself). Manual repair: `c/coli stop --port 8100`, then reopen the window. |

## The desktop window

- GTK/WebKit needs `/usr/bin/python3`; the mise Python shim cannot import `gi`.
- A blank or crashing WebKit window on Wayland: `WEBKIT_DISABLE_DMABUF_RENDERER=1` (already set by the app).
- "Right model for this machine" dialog on every launch: an informational welcome dialog from the upstream UI; it shows the imported model as "In use".
- After updating the repo, copy `omarchy/colibri_app.py` to `~/.local/share/colibri-app/` (the window runs that copy).

## Testing and tooling traps

- `pgrep -f "colibri_app.py"` inside a `bash -c` whose command line contains that text **matches itself**, so wait loops never end. Record PIDs (`$!`) or use `pgrep -x`.
- `bc` is not installed: time with `$EPOCHREALTIME`. `df -B1G` prints "775G" with a suffix: use `df -k`.
- On this Hyprland the dispatcher syntax is Lua-like: `hyprctl dispatch 'hl.dsp.window.close({ window = "class:colibri_app.py" })'`. The old `closewindow class:...` form fails with a Lua syntax error (easy to miss when output goes to /dev/null).
- `wtype` types into whichever window has focus, which was the terminal running the assistant. Do not use it for UI tests.
- Background tasks launched with `&` inside a tool call can outlive it: stop them explicitly.
- The assistant scratch directory is a tmpfs under `/tmp` with only about 7 GB free: fine for a shallow clone and a build, never a model.
- Saving a hash with an unquoted `echo $h > file` collapses `md5sum`'s double space, so a later comparison always fails. Quote it, or compare mtimes.
- A piped installer only gets arguments through `bash -s --`.

## Screenshots capture whatever is on top

`grim -g <geometry>` photographs the screen area, not the window: another window (a browser) in front of the colibri window is captured instead. Before a shot, check `hyprctl activewindow -j` reports the colibri window, skip the shot otherwise, and never describe or keep what was captured from other applications.

## Tests that run the real server write to your real home

The agent saves its workspace and mode to `~/.local/share/colibri-agent/state.json` whenever `/agent/config` is called. A real-model test that sets Auto through the real server leaves that file behind, and your real app then opens in Auto on a temp folder. Run such tests with `COLI_AGENT_STATE=<scratch file>` (the unit tests already isolate it) and check the file afterwards. `real_tasks.py` now restores the workspace and settings it found when it ends.

## WebKit (the colibri window) vs Chromium

A page that **reads a streamed response** (fetch streaming, SSE) can see the newest chunk one keepalive late in the colibri window: WebKitGTK holds it back until the next chunk arrives. Chromium, `curl` and Python clients do not, so tests in Chromium will not catch it. Use a long poll (complete responses) for anything that must show up at once — that is why Colibri Code long-polls — and verify in the real window (a scratch copy of `colibri_app.py` that loads `/#agent`, or load the page in `WebKit2.WebView` and read state with `evaluate_javascript`).

## Downloads

- Hugging Face downloads: `curl -fL -C - --retry 5` resumes; verify with the `x-linked-etag` (SHA-256) from `curl -sIL <url>`. A browser's `.crdownload` that stops growing is dead; resume with curl instead.

## Browser crash while the engine ran

One Chromium crash happened with the engine resident (11 of 14 GB used). No OOM kill or core dump was found; keep the engine under about 7–8 GB RSS and the browser light. If it recurs, note the time and read `journalctl -k` within minutes.

## Kaggle

See the troubleshooting table in [`deployment/kaggle/README.md`](../deployment/kaggle/README.md#8-troubleshooting): missing GPU/Internet, `NGROK_AUTHTOKEN` errors (`ERR_NGROK_105` / `4018` is an API key instead of the tunnel authtoken), `ERR_NGROK_108` (one free session at a time), `ERR_NGROK_334` (static domain busy), 502 while the app starts, checksum or wrong-size downloads, and out-of-memory while loading (lower `CTX` or set `GPU="0"`).
