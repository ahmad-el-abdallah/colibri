#!/usr/bin/env bash
# Colibri on a machine you rent or borrow (a Kaggle GPU notebook, or any Ubuntu/Debian box): one command starts everything.
#
#   COLIBRI_PASSWORD='a long password' deployment/kaggle/start.sh          # build if needed, download the model, start, print READY
#   deployment/kaggle/start.sh --check                                      # validate the machine and the settings; download and start nothing
#   deployment/kaggle/start.sh status | stop
#
# What it starts:   browser --> gate.py (password, 0.0.0.0:8090 on Kaggle, 127.0.0.1:8090 elsewhere) --> ui/server.py (127.0.0.1:8091)
#                   --> the engine's gateway (127.0.0.1:8100) --> the engine (CUDA when a GPU and nvcc are there, else CPU)
# Settings (environment): COLIBRI_PASSWORD (>= 8 chars; else one is generated and printed once; COLIBRI_AUTH=off removes it, with a warning)
#   COLIBRI_QUANT IQ2_XS (default, 24 GB) | IQ3_S (31 GB)      COLIBRI_CTX 16384      COLIBRI_GPU all | 0 | none
#   COLIBRI_PORT 8090  COLIBRI_UI_PORT 8091  COLIBRI_API_PORT 8100 on Kaggle, 8101 elsewhere (8100 belongs to the desktop window's engine)   COLIBRI_BIND (default 0.0.0.0 on Kaggle, else 127.0.0.1; --public = 0.0.0.0)
#   COLIBRI_WORK (default /tmp/colibri-work: models, logs, pids)   HF_TOKEN (optional, only for the download)
#   COLIBRI_API_KEY (optional, >= 24 chars): lets your laptop's Colibri use this machine's MODEL through the gate (never the page or Colibri Code)
#   COLIBRI_RAM_GB (default 70% of RAM)   COLIBRI_RUNTIME kaggle|linux (default: detected)   COLIBRI_CUDA_DIRS (where to look for nvcc)   COLIBRI_MIN_FREE_GB (replaces the computed disk need)
# Never in /kaggle/working: a batch run saves that folder as output, and it is limited to 20 GB.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
say()  { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[33mwarning:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }

MODE=start; CPU=0; PUBLIC=0
for a in "$@"; do
  case $a in
    --check|check) MODE=check ;; stop) MODE=stop ;; status) MODE=status ;; start) MODE=start ;;
    --cpu) CPU=1 ;; --public) PUBLIC=1 ;;
    -h|--help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $a (see --help)" >&2; exit 2 ;;
  esac
done

# ---- runtime and settings ------------------------------------------------------------------------
if [ -n "${COLIBRI_RUNTIME:-}" ]; then RUNTIME=$COLIBRI_RUNTIME        # explicit: kaggle | linux
elif [ -n "${KAGGLE_KERNEL_RUN_TYPE:-}" ] || [ -d /kaggle ]; then RUNTIME=kaggle; else RUNTIME=linux; fi
case $RUNTIME in kaggle|linux) ;; *) die "COLIBRI_RUNTIME must be kaggle or linux" ;; esac
WORK=${COLIBRI_WORK:-/tmp/colibri-work}
case $WORK in /kaggle/working|/kaggle/working/*) die "COLIBRI_WORK must not be inside /kaggle/working (20 GB limit; a batch run saves it as output). Use /tmp." ;; esac
QUANT=${COLIBRI_QUANT:-IQ2_XS}; CTX=${COLIBRI_CTX:-16384}; GPUSEL=${COLIBRI_GPU:-all}
# the engine's API port: 8100 on Kaggle; 8101 elsewhere, because 8100 is the desktop window's engine on a machine that has it (this script must never touch that one)
PORT=${COLIBRI_PORT:-8090}; UIPORT=${COLIBRI_UI_PORT:-8091}; APIPORT=${COLIBRI_API_PORT:-$([ "$RUNTIME" = kaggle ] && echo 8100 || echo 8101)}
if [ "$PUBLIC" = 1 ]; then BIND=0.0.0.0; elif [ -n "${COLIBRI_BIND:-}" ]; then BIND=$COLIBRI_BIND; elif [ "$RUNTIME" = kaggle ]; then BIND=0.0.0.0; else BIND=127.0.0.1; fi
AUTH=${COLIBRI_AUTH:-on}
if [ "$BIND" = 0.0.0.0 ] || [ "$BIND" = :: ]; then PROBE=127.0.0.1; else PROBE=$BIND; fi      # where the gate can be reached from this machine
MODELS=$WORK/models; OUT=$WORK/import/$QUANT.colibri; LOGS=$WORK/logs; RUN=$WORK/run
HF=https://huggingface.co/AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF/resolve/main
# the same pinned sizes and SHA-256 values as install.sh (the second file is identical in every quant of the repo)
SHARD2=Qwen4-35B-A3B-Uncensored-AD-$QUANT-00002-of-00002.gguf; SIZE2=11520258240; SHA2=49b857ad091ade192fedea77effbb613853803ec78cfef2a021d0502106ad089
SHARD1=Qwen4-35B-A3B-Uncensored-AD-$QUANT-00001-of-00002.gguf
case $QUANT in
  IQ2_XS) SIZE1=12709689632; SHA1="c64444d6549f81d9674738cbde2f65433dc4fa8e84e9c8f7f8ac1e0a5698eee8 ea8aebb0039f5473b6c36191a45b71465df6c14935201aea24a77a38cac508ba" ;;
  IQ3_S)  SIZE1=19568091424; SHA1="01b51176e0db57c35c32a3c4b82f7119fb02a32f7a0f81fdfc7ff222693cb75f 62aff77b4b3e26b23c6e1e50c3e9eb6f185585a4b9d5f2361789377de966d0dc" ;;
  *) die "COLIBRI_QUANT must be IQ2_XS or IQ3_S (the two quants with pinned checksums), not '$QUANT'" ;;
esac
for v in PORT UIPORT APIPORT CTX; do [[ ${!v} =~ ^[0-9]+$ ]] || die "$v must be a number (got '${!v}')"; done
case $GPUSEL in all|none|[0-9]|[0-9],[0-9]*) ;; *) die "COLIBRI_GPU must be all, none or a device list like 0 or 0,1 (got '$GPUSEL')" ;; esac
case $AUTH in on|off) ;; *) die "COLIBRI_AUTH must be on or off" ;; esac
APIKEY=${COLIBRI_API_KEY:-}
[ -z "$APIKEY" ] || [ "${#APIKEY}" -ge 24 ] || die "COLIBRI_API_KEY must be at least 24 characters (python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"

# ---- stop / status --------------------------------------------------------------------------------
stop_all() {   # only what THIS script started (its pid files); a engine started by anything else, on any port, is never touched
  local n p ours=0
  for n in gate engine; do
    if [ -f "$RUN/$n.pid" ]; then
      p=$(cat "$RUN/$n.pid"); [ "$n" = engine ] && ours=1
      kill -- -"$p" 2>/dev/null || kill "$p" 2>/dev/null || true; rm -f "$RUN/$n.pid"
    fi
  done
  if [ "$ours" = 1 ]; then python3 "$REPO/c/coli" stop --port "$APIPORT" >/dev/null 2>&1 || true; fi
}
port_busy() { python3 - "$1" <<'PY'
import socket, sys
s = socket.socket(); s.settimeout(1)
sys.exit(0 if s.connect_ex(("127.0.0.1", int(sys.argv[1]))) == 0 else 1)
PY
}
need_free_ports() {   # a port that answers and is not ours is somebody else's: refuse instead of colliding with it
  local label port
  for label in "gate:$PORT" "page server:$UIPORT" "engine API:$APIPORT"; do
    port=${label##*:}
    if port_busy "$port"; then die "port $port (${label%%:*}) is already in use by something this script did not start. Stop that program, or choose another port with COLIBRI_PORT / COLIBRI_UI_PORT / COLIBRI_API_PORT."; fi
  done
}
if [ "$MODE" = stop ]; then stop_all; echo "stopped"; exit 0; fi
if [ "$MODE" = status ]; then
  for n in engine gate; do if [ -f "$RUN/$n.pid" ] && kill -0 "$(cat "$RUN/$n.pid")" 2>/dev/null; then echo "$n: running (pid $(cat "$RUN/$n.pid"))"; else echo "$n: not running"; fi; done
  curl -fsS -m 5 "http://$PROBE:$PORT/healthz" 2>/dev/null && echo " <- gate answers" || echo "gate: no answer on port $PORT"; exit 0
fi

# ---- what this machine has ------------------------------------------------------------------------
say "Machine ($RUNTIME)"
echo "python: $(python3 --version 2>&1)   cores: $(nproc)   RAM: $(awk '/MemTotal/{printf "%.0f", $2/1048576}' /proc/meminfo) GB"
for t in git curl make gcc python3; do command -v "$t" >/dev/null || die "$t is missing (Ubuntu/Debian: apt-get install -y build-essential git curl python3)"; done
GPU_N=0; GPU_GB=0
if [ "$CPU" = 0 ] && [ "$GPUSEL" != none ] && command -v nvidia-smi >/dev/null && nvidia-smi -L >/dev/null 2>&1; then
  mapfile -t gpus < <(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits)
  GPU_N=${#gpus[@]}; printf 'GPU: %s\n' "${gpus[@]}"
  if [ "$GPUSEL" = all ]; then GPU_GB=$(printf '%s\n' "${gpus[@]}" | awk -F, '{s+=$2} END{printf "%d", s/1024}')
  else GPU_GB=$(printf '%s\n' "${gpus[@]}" | awk -F, '{s+=$2} END{printf "%d", s/1024/NR}'); fi
fi
CUDA_HOME_FOUND=""
if [ "$GPU_N" -gt 0 ]; then
  # CUDA_HOME, then nvcc on the PATH, then the usual places (COLIBRI_CUDA_DIRS replaces that last list)
  for d in "${CUDA_HOME:-}" "$(dirname "$(dirname "$(command -v nvcc 2>/dev/null || echo /nonexistent/bin/nvcc)")")" ${COLIBRI_CUDA_DIRS-/usr/local/cuda /usr/local/cuda-* /opt/cuda}; do
    [ -n "$d" ] && [ -x "$d/bin/nvcc" ] && { CUDA_HOME_FOUND=$d; break; }
  done
  if [ -n "$CUDA_HOME_FOUND" ]; then echo "CUDA: $CUDA_HOME_FOUND ($("$CUDA_HOME_FOUND/bin/nvcc" --version | tail -1))"
  else warn "a GPU is present but nvcc was not found: building for the CPU (install the CUDA toolkit for GPU speed)"; GPU_N=0; fi
fi
if [ "$GPU_N" -eq 0 ]; then echo "backend: CPU"; BACKEND=CPU; else echo "backend: CUDA ($GPU_N GPU, $GPU_GB GB total)"; BACKEND=CUDA; fi
VRAM=$(( GPU_GB * 92 / 100 )); RAM=${COLIBRI_RAM_GB:-$(awk '/MemTotal/{printf "%d", $2/1048576*0.7}' /proc/meminfo)}
[ "$VRAM" -ge 1 ] || VRAM=0

# ---- settings check -------------------------------------------------------------------------------
say "Settings"
mkdir -p "$MODELS" "$LOGS" "$RUN" "$(dirname "$OUT")"; chmod 700 "$WORK" "$RUN" 2>/dev/null || true
PASSWORD=${COLIBRI_PASSWORD:-}
if [ "$AUTH" = on ] && [ "${#PASSWORD}" -lt 8 ]; then
  if [ -f "$RUN/password" ]; then PASSWORD=$(cat "$RUN/password"); echo "password: reusing the one generated earlier ($RUN/password)"
  else
    PASSWORD=$(python3 -c 'import secrets; print(secrets.token_urlsafe(15))'); ( umask 077; printf '%s' "$PASSWORD" > "$RUN/password" )
    warn "COLIBRI_PASSWORD was not set (or shorter than 8 characters): generated one. Prefer a Kaggle Secret named COLIBRI_PASSWORD."
    GENERATED=1
  fi
fi
[ "$AUTH" = off ] && warn "COLIBRI_AUTH=off: NO PASSWORD. Anyone who can reach port $PORT can use the model and run commands through Colibri Code."
[ -z "$APIKEY" ] || echo "model API key: enabled (for another Colibri; it opens the model only)"
echo "quant $QUANT  ctx $CTX  vram budget ${VRAM} GB  ram budget ${RAM} GB  bind $BIND:$PORT  ui 127.0.0.1:$UIPORT  api 127.0.0.1:$APIPORT  work $WORK"
for f in "$REPO/c/Makefile" "$REPO/c/coli" "$REPO/ui/server.py" "$HERE/gate.py"; do [ -f "$f" ] || die "missing $f: is this the whole repository?"; done
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || die "Python 3.10 or newer is needed"
need_kb=$(( (SIZE1 + SIZE2 + 4 * 1024 * 1024 * 1024) / 1024 )); avail_kb=$(df --output=avail -k "$WORK" | tail -1 | tr -d ' ')
[ -f "$MODELS/$SHARD1" ] && [ -f "$MODELS/$SHARD2" ] && need_kb=$((4 * 1024 * 1024))
[ -n "${COLIBRI_MIN_FREE_GB:-}" ] && need_kb=$(( COLIBRI_MIN_FREE_GB * 1024 * 1024 ))                # replaces the computed need (a smaller or larger disk allowance)
[ "$avail_kb" -ge "$need_kb" ] || die "only $((avail_kb / 1024 / 1024)) GB free in $WORK: need about $((need_kb / 1024 / 1024)) GB for $QUANT"
if [ "$MODE" = check ]; then
  if [ -f "$RUN/gate.pid" ] && kill -0 "$(cat "$RUN/gate.pid")" 2>/dev/null; then echo "ports: in use by this script's own running instance"; else need_free_ports; fi
  say "Check passed (nothing was downloaded or started)"; exit 0
fi

# ---- build ----------------------------------------------------------------------------------------
COMMIT=$(git -C "$REPO" rev-parse HEAD 2>/dev/null || echo unknown); MARK="$RUN/built"
if [ -x "$REPO/c/qwen38" ] && [ "$(cat "$MARK" 2>/dev/null)" = "$BACKEND $COMMIT" ]; then
  say "Engine already built for $BACKEND at this commit"
else
  say "Building the engine ($BACKEND; about 5 minutes with CUDA)"
  if [ "$BACKEND" = CUDA ]; then
    export CUDA_HOME=$CUDA_HOME_FOUND PATH=$CUDA_HOME_FOUND/bin:$PATH
    make -C "$REPO/c" qwen38 ARCH=native CUDA=1 CUDA_HOME="$CUDA_HOME" CUDA_ARCH=native -j"$(nproc)" >"$LOGS/build.log" 2>&1 || {
      warn "native CUDA build failed; trying the Pascal/Turing preset"; make -C "$REPO/c" clean >/dev/null 2>&1 || true
      make -C "$REPO/c" qwen38 ARCH=native CUDA=1 CUDA_HOME="$CUDA_HOME" CUDA_ARCH=portable-pre-ampere NO_TC=1 -j"$(nproc)" >>"$LOGS/build.log" 2>&1 || { tail -30 "$LOGS/build.log"; die "the engine did not build (log: $LOGS/build.log)"; }; }
  else
    make -C "$REPO/c" qwen38 ARCH=native -j"$(nproc)" >"$LOGS/build.log" 2>&1 || { tail -30 "$LOGS/build.log"; die "the engine did not build (log: $LOGS/build.log)"; }
  fi
  echo "$BACKEND $COMMIT" > "$MARK"
  if [ "$BACKEND" = CUDA ] && ! ldd "$REPO/c/qwen38" | grep -q libcudart; then warn "qwen38 was built without CUDA: it will run on the CPU"; fi
fi

# ---- model ----------------------------------------------------------------------------------------
fetch() {  # file size sha(s: one or several, space separated; the first file of a quant was re-uploaded upstream, so two are accepted)
  local f=$1 size=$2 sha=$3 p=$MODELS/$1 auth=() i actual
  [ -n "${HF_TOKEN:-}" ] && auth=(-H "Authorization: Bearer $HF_TOKEN")
  if [ -f "$p" ] && [ "$(stat -L -c %s "$p")" = "$size" ] && [ -f "$p.sha-ok" ]; then echo "$f: already verified"; return; fi
  if ! { [ -f "$p" ] && [ "$(stat -L -c %s "$p")" = "$size" ]; }; then
    for i in 1 2 3 4 5 6; do curl -fL -C - --retry 5 --retry-delay 3 "${auth[@]}" -o "$p" "$HF/$f" && break; sleep 5; done
  fi
  [ "$(stat -L -c %s "$p")" = "$size" ] || die "$f: wrong size after download (run again to resume)"
  echo "verifying $f ..."; actual=$(sha256sum "$p" | cut -d' ' -f1)
  case " $sha " in *" $actual "*) ;; *) rm -f "$p"; die "$f: checksum mismatch (removed). Got $actual, accepted: $sha. A damaged download: run again; if it repeats, Hugging Face may have published a new version of the file." ;; esac
  touch "$p.sha-ok"
}
say "Model $QUANT"
fetch "$SHARD1" "$SIZE1" "$SHA1"; fetch "$SHARD2" "$SIZE2" "$SHA2"
if [ ! -f "$OUT/config.json" ]; then say "Importing"; python3 "$REPO/c/coli" import "$MODELS/$SHARD1" --out "$OUT" >"$LOGS/import.log" 2>&1 || { tail -20 "$LOGS/import.log"; die "import failed"; }; fi

# ---- start ----------------------------------------------------------------------------------------
say "Starting"
stop_all
need_free_ports
SECRETS_OFF=(-u COLIBRI_PASSWORD -u COLIBRI_API_KEY -u NGROK_AUTHTOKEN -u HF_TOKEN -u KAGGLE_USERNAME -u KAGGLE_KEY -u KAGGLE_API_TOKEN -u NGROK_API_KEY)   # the engine, the page's server and the agent's commands never see them
GPUARG=(); [ "$BACKEND" = CPU ] && GPUARG=(--gpu none) || { [ "$GPUSEL" != all ] && GPUARG=(--gpu "$GPUSEL"); }
VRAMARG=(); [ "$VRAM" -ge 1 ] && VRAMARG=(--vram "$VRAM")
setsid env "${SECRETS_OFF[@]}" ${CUDA_HOME_FOUND:+CUDA_HOME=$CUDA_HOME_FOUND} python3 "$REPO/c/coli" web --model "$OUT" --ctx "$CTX" "${VRAMARG[@]}" --ram "$RAM" "${GPUARG[@]}" \
  --host 127.0.0.1 --port "$APIPORT" --ui-port "$UIPORT" --no-browser >"$LOGS/engine.log" 2>&1 < /dev/null &
echo $! > "$RUN/engine.pid"
GATE_ENV=(COLIBRI_AUTH="$AUTH"); [ "$AUTH" = on ] && GATE_ENV+=(COLIBRI_PASSWORD="$PASSWORD")
[ -z "$APIKEY" ] || GATE_ENV+=(COLIBRI_API_KEY="$APIKEY")                                     # only the gate gets it
setsid env "${GATE_ENV[@]}" python3 "$HERE/gate.py" --listen "$BIND:$PORT" --upstream "127.0.0.1:$UIPORT" >"$LOGS/gate.log" 2>&1 < /dev/null &
echo $! > "$RUN/gate.pid"

show_logs() { for f in engine gate; do echo "--- $f.log (last 25 lines)"; tail -25 "$LOGS/$f.log" 2>/dev/null || true; done; }
wait_for() {  # name url seconds
  local t=0; until curl -fsS -m 5 -o /dev/null "$2" 2>/dev/null; do
    sleep 3; t=$((t + 3))
    for n in engine gate; do kill -0 "$(cat "$RUN/$n.pid")" 2>/dev/null || { show_logs; die "$n stopped while waiting for $1"; }; done
    [ "$t" -lt "$3" ] || { show_logs; die "$1 did not answer within $3 s"; }
  done; echo "$1: up after ${t}s"
}
wait_for "engine (loading the model can take a few minutes)" "http://127.0.0.1:$APIPORT/health" 1500
wait_for "page server" "http://127.0.0.1:$UIPORT/" 60
wait_for "gate" "http://$PROBE:$PORT/healthz" 60
say "READY"
echo "local address:  http://$PROBE:$PORT   (gate listening on $BIND)"
echo "logs:           $LOGS/{engine,gate,build}.log   stop with: $HERE/start.sh stop"
if [ "${GENERATED:-0}" = 1 ]; then echo "PASSWORD (generated, shown once; also saved in $RUN/password): $PASSWORD"; fi
