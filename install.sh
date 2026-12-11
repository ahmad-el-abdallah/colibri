#!/usr/bin/env bash
# colibri-setup: one command to set colibri up on Arch / Omarchy or on Debian / Ubuntu, as a desktop app, a web service, or both.
#
#   curl -fsSL https://raw.githubusercontent.com/ahmad-el-abdallah/colibri/main/install.sh | bash
#   curl -fsSL https://raw.githubusercontent.com/ahmad-el-abdallah/colibri/main/install.sh | bash -s -- --mode web --yes     # a server / cloud box
#
# What it does, in order:
#   1. installs the build packages it needs (pacman or apt, only what is missing; the GTK/WebKit ones only for the desktop app)
#   2. checks the NVIDIA driver and CUDA toolkit; installs CUDA if missing; builds colibri with CUDA
#      (falls back to a CPU build if CUDA is not usable)
#   3. optionally downloads the Qwen4-35B-A3B Uncensored model from Hugging Face (resumable, checksum-verified)
#      and imports it, in one or both of two sizes:
#        fast     IQ2_XS  24 GB download  about 3x faster on an 8 GB GPU (31 vs 11 tok/s on an RTX 4060 laptop)
#        quality  IQ3_S   31 GB download  best quality, slower when the GPU is small
#        both     44 GB (the 11.5 GB second file is shared); switch between them in the app's model picker
#   4. installs what you chose with --mode:
#        app   the colibri window, the `colibri-app` command and a menu entry (needs a desktop session)
#        web   the `colibri-web` command: the page on http://127.0.0.1:8090 in your browser, no window, no GTK (works headless)
#        both  both of them
#      Without --mode: `app` when this is a desktop session (as before), `web` otherwise. No question is asked about it.
#
# Flags:  --yes (no questions)   --model fast|quality|both|none (default: fast)   --no-model (= --model none)
#         --mode app|web|both   --service (web: also install and enable a systemd user service)   --cpu (skip CUDA)   --help
# Safe to run again: it only does what is still missing.
set -Eeuo pipefail

REPO_URL=${COLIBRI_SETUP_REPO:-https://github.com/ahmad-el-abdallah/colibri.git}
DIR=${COLIBRI_SETUP_DIR:-$HOME/colibri}
DATA=$HOME/.local/share/colibri-app
STATUS=$DATA/setup.status
LOG=$DATA/install.log
MODELS=${COLIBRI_MODELS_DIR:-$HOME/models}
# the import folders live in colibri's default models folder, so the model picker (which lists that folder) always shows
# them, whichever model is running; the big GGUFs stay in $MODELS
MODELS_ROOT=${COLIBRI_MODELS_ROOT:-$HOME/colibri-models}
HF=https://huggingface.co/AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF/resolve/main
# the second file (the n-gram table) is the same bytes in every quant of this repo: downloaded once, linked for the other
SHA2=49b857ad091ade192fedea77effbb613853803ec78cfef2a021d0502106ad089
SIZE2=11520258240

# SHA1 is a list: the repository re-uploaded the first file of each quant (same size, new bytes) after the first install was verified (Dec 2026),
# so both the old and the current SHA-256 are accepted (the current one is Hugging Face's own LFS value for the file).
# variant <fast|quality>: sets Q (quant), SRC (GGUF folder), OUT (import folder), SHARD1/SHARD2, SIZE1, SHA1, PNAME (picker name)
variant() {
  case $1 in
    fast)    Q=IQ2_XS; SRC=$MODELS/qwen4-35b-a3b-uncensored-iq2xs; OUT=$MODELS_ROOT/qwen4-uncensored-iq2xs.colibri
             SIZE1=12709689632; SHA1="c64444d6549f81d9674738cbde2f65433dc4fa8e84e9c8f7f8ac1e0a5698eee8 ea8aebb0039f5473b6c36191a45b71465df6c14935201aea24a77a38cac508ba"
             PNAME="Qwen4-35B Uncensored IQ2_XS (fast, ~31 tok/s)" ;;
    quality) Q=IQ3_S;  SRC=$MODELS/qwen4-35b-a3b-uncensored;       OUT=$MODELS_ROOT/qwen4-uncensored.colibri
             SIZE1=19568091424; SHA1="01b51176e0db57c35c32a3c4b82f7119fb02a32f7a0f81fdfc7ff222693cb75f 62aff77b4b3e26b23c6e1e50c3e9eb6f185585a4b9d5f2361789377de966d0dc"
             PNAME="Qwen4-35B Uncensored IQ3_S (best quality, ~11 tok/s)" ;;
    *) return 1 ;;
  esac
  SHARD1=Qwen4-35B-A3B-Uncensored-AD-$Q-00001-of-00002.gguf
  SHARD2=Qwen4-35B-A3B-Uncensored-AD-$Q-00002-of-00002.gguf
}

usage() {
  echo "colibri-setup: installs CUDA if needed, builds colibri, optionally downloads the model, installs the app."
  echo "Options: --yes (no questions)  --model fast|quality|both|none  --no-model  --cpu (skip CUDA)"
  echo "         --mode app|web|both (desktop window, web page on 127.0.0.1:8090, or both)  --service (web: a systemd user service)"
  echo "Models (Qwen4-35B-A3B Uncensored):"
  echo "  fast     IQ2_XS  24 GB download  about 3x faster on an 8 GB GPU (31 vs 11 tok/s on an RTX 4060 laptop), slightly lower quality"
  echo "  quality  IQ3_S   31 GB download  best quality, slower when the GPU is small"
  echo "  both     44 GB download (the 11.5 GB second file is shared); switch in the app's model picker"
}

yes=0; want_model=ask; use_cuda=1; mode=""; want_service=0
args=("$@")   # kept for the re-exec below (the loop shifts them away)
while [ $# -gt 0 ]; do
  case $1 in
    --yes|-y) yes=1 ;;
    --no-model) want_model=none ;;
    --model) [ $# -ge 2 ] || { echo "--model needs fast, quality, both or none" >&2; exit 2; }; want_model=$2; shift ;;
    --model=*) want_model=${1#--model=} ;;
    --cpu) use_cuda=0 ;;
    --mode) [ $# -ge 2 ] || { echo "--mode needs app, web or both" >&2; exit 2; }; mode=$2; shift ;;
    --mode=*) mode=${1#--mode=} ;;
    --service) want_service=1 ;;
    --help|-h) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done
case $want_model in ask|fast|quality|both|none) ;; *) echo "--model must be fast, quality, both or none (got: $want_model)" >&2; exit 2 ;; esac
case $mode in ""|app|web|both) ;; *) echo "--mode must be app, web or both (got: $mode)" >&2; exit 2 ;; esac

say()  { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[33mwarning:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }

# --- which system is this: package manager, root or sudo, desktop or not -----------------------------
if command -v pacman >/dev/null; then PM=pacman
elif command -v apt-get >/dev/null; then PM=apt
else PM=""; fi
unsupported() { die "this installer supports Arch / Omarchy (pacman) and Debian / Ubuntu (apt). On another system use upstream's own setup: ./start-here.sh (see docs/UPSTREAM-README.md)"; }
if [ "$(id -u)" = 0 ]; then SUDO=""; elif command -v sudo >/dev/null; then SUDO=sudo; else SUDO="__none__"; fi
have_display() { [ -n "${WAYLAND_DISPLAY:-}" ] || [ -n "${DISPLAY:-}" ]; }
pm_install() {  # packages...
  [ -n "$PM" ] || unsupported
  [ "$SUDO" != "__none__" ] || die "installing packages needs root or sudo (neither is available). Install these yourself, then run this again: $*"
  case $PM in
    pacman) $SUDO pacman -S --needed --noconfirm "$@" ;;
    # `env` because sudo drops DEBIAN_FRONTEND; </dev/null because under `curl | bash` a prompt (tzdata) would otherwise read the script itself
    apt)    $SUDO apt-get update -qq </dev/null && $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "$@" </dev/null ;;
  esac
}
pm_missing() {  # packages... -> the ones not installed, one per line
  case $PM in
    pacman) pacman -T "$@" || true ;;
    apt)    local p; for p in "$@"; do dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q 'install ok installed' || echo "$p"; done ;;
  esac
}
find_cuda() {   # the CUDA toolkit directory (one with bin/nvcc), from PATH or the usual places
  local d
  for d in "$(dirname "$(dirname "$(command -v nvcc 2>/dev/null || echo /nonexistent/bin/nvcc)")")" /opt/cuda /usr/local/cuda /usr/local/cuda-*; do
    [ -x "$d/bin/nvcc" ] && { echo "$d"; return 0; }
  done
  return 1
}

# no --mode, no question: the window where it always was (a desktop session, or a window already installed here: an upgrade never flips), the web service otherwise
if [ -z "$mode" ]; then if have_display || [ -f "$HOME/.local/share/colibri-app/colibri_app.py" ]; then mode=app; else mode=web; fi; fi

# --- 0. get the repo (when run through curl | bash) -------------------------------------------
here=$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)
if [ ! -f "$here/c/Makefile" ] || [ ! -d "$here/omarchy" ]; then
  command -v git >/dev/null || { say "Installing git"; pm_install git ca-certificates; }
  say "Fetching colibri into $DIR"
  if [ -d "$DIR/.git" ]; then git -C "$DIR" pull --ff-only; else git clone --depth 1 "$REPO_URL" "$DIR"; fi
  exec "$DIR/install.sh" ${args[@]+"${args[@]}"}
fi
DIR=$here

mkdir -p "$DATA"
exec > >(tee -a "$LOG") 2>&1
echo "running" > "$STATUS"
trap 'rc=$?; if [ $rc -eq 0 ]; then echo ok > "$STATUS"; else echo failed > "$STATUS"; fi' EXIT
echo "colibri-setup $(date -Is)  dir=$DIR"

[ -n "$PM" ] || unsupported       # (after the status trap above, so setup.status says "failed")
echo "system: $PM, mode: $mode$([ -n "$SUDO" ] || echo ', running as root')"

# --- 1. packages -------------------------------------------------------------------------------
say "Checking packages"
case $PM in
  pacman) pkgs=(base-devel git python curl pciutils)
          case $mode in app|both) pkgs+=(python-gobject gtk3 webkit2gtk-4.1 shaderc glslang vulkan-icd-loader xdg-terminal-exec) ;; esac ;;
  apt)    pkgs=(build-essential git python3 curl pciutils ca-certificates)
          case $mode in app|both) pkgs+=(python3-gi gir1.2-gtk-3.0 gir1.2-webkit2-4.1) ;; esac ;;
esac
mapfile -t miss < <(pm_missing "${pkgs[@]}")
if [ "${#miss[@]}" -gt 0 ]; then
  echo "installing: ${miss[*]}"
  pm_install "${miss[@]}"
else
  echo "all present"
fi

# python3 is on the package list above, so only now can it be required (a minimal Debian / Ubuntu image has none before this point)
PY=$(command -v python3 || true); [ -n "$PY" ] || die "python3 is needed (it runs the colibri launcher) and could not be installed"

# --- 2. NVIDIA / CUDA --------------------------------------------------------------------------
if [ "$use_cuda" = 1 ]; then
  say "Checking NVIDIA and CUDA"
  if ! lspci | grep -qi nvidia; then
    echo "no NVIDIA GPU found: CPU build"; use_cuda=0
  elif ! nvidia-smi -L >/dev/null 2>&1; then
    warn "an NVIDIA GPU is present but the driver does not answer (nvidia-smi fails)."
    warn "Install or repair the driver (nvidia-open-dkms + nvidia-utils), reboot, and run this again."
    warn "Building CPU-only for now."
    use_cuda=0
  else
    nvidia-smi -L | head -2
    CUDA_DIR=$(find_cuda || true)
    if [ -z "$CUDA_DIR" ]; then
      if [ "$PM" = pacman ]; then
        echo "CUDA toolkit missing: installing the 'cuda' package (several GB)"
        pm_install cuda
        CUDA_DIR=$(find_cuda || true)
      else
        warn "a GPU is present but the CUDA toolkit (nvcc) was not found. Install it, then run this again:"
        warn "  Ubuntu/Debian: sudo apt-get install -y nvidia-cuda-toolkit     (or NVIDIA's own repository: https://developer.nvidia.com/cuda-downloads)"
        warn "Building for the CPU for now."
      fi
    fi
    [ -n "${CUDA_DIR:-}" ] || { warn "nvcc not found: CPU build"; use_cuda=0; }
  fi
fi
if [ "$use_cuda" = 1 ]; then
  export CUDA_HOME=$CUDA_DIR PATH=$CUDA_DIR/bin:$PATH
  "$CUDA_DIR/bin/nvcc" --version | tail -1
fi

# --- 3. build ----------------------------------------------------------------------------------
say "Building colibri ($([ "$use_cuda" = 1 ] && echo CUDA || echo CPU))"
cd "$DIR/c"
# qwen36 + qwen38 run the Qwen models; they decide whether the whole build is CUDA or CPU.
# colibri (the GLM engine) is built after them and is optional: its failure never changes the others.
main=(qwen36 qwen38)
if [ "$use_cuda" = 1 ]; then
  if ! make -j"$(nproc)" "${main[@]}" ARCH=native CUDA=1 CUDA_HOME="$CUDA_DIR" CUDA_ARCH=native; then
    warn "the CUDA build failed: rebuilding for the CPU"
    make clean >/dev/null 2>&1 || true
    use_cuda=0
    make -j"$(nproc)" "${main[@]}" ARCH=native
  fi
else
  make -j"$(nproc)" "${main[@]}" ARCH=native
fi
for t in "${main[@]}"; do [ -x "$DIR/c/$t" ] || die "build did not produce $t"; done
if [ "$use_cuda" = 1 ]; then
  make -j"$(nproc)" colibri ARCH=native CUDA=1 CUDA_HOME="$CUDA_DIR" CUDA_ARCH=native || warn "the GLM engine (colibri) did not build; the Qwen engines are fine"
else
  make -j"$(nproc)" colibri ARCH=native || warn "the GLM engine (colibri) did not build; the Qwen engines are fine"
fi
if ldd "$DIR/c/qwen38" 2>/dev/null | grep -q libcudart; then backend=CUDA; else backend=CPU; fi
echo "build ok: qwen38 is a $backend build"

# --- 4. model (optional) -------------------------------------------------------------------------
fetch() {  # dir file size sha(s: one or several, space separated)
  local f=$2 size=$3 sha=$4 p=$1/$2 actual
  if [ -f "$p" ] && [ "$(stat -c %s "$p")" = "$size" ] && [ -f "$p.sha-ok" ]; then echo "$f: already verified"; return; fi
  if ! { [ -f "$p" ] && [ "$(stat -c %s "$p")" = "$size" ]; }; then   # missing or partial: (resume the) download
    local i; for i in 1 2 3 4 5 6 7 8; do
      curl -fL -C - --retry 5 --retry-delay 3 -o "$p" "$HF/$f" && break
      sleep 5
    done
  fi
  [ "$(stat -c %s "$p")" = "$size" ] || die "$f: wrong size after download (run again to resume)"
  echo "verifying $f ..."
  actual=$(sha256sum "$p" | cut -d' ' -f1)
  case " $sha " in *" $actual "*) ;; *) rm -f "$p"; die "$f: checksum mismatch (file removed). Got $actual, accepted: $sha. A damaged download: run again. If it repeats, Hugging Face may have published a new version of the file: check its page, then add the new SHA-256 to this script.";; esac
  touch "$p.sha-ok"
}

# the shared second file of another variant already on disk, if any (its path)
shared_shard2() {
  local v; for v in fast quality; do
    [ "$v" = "$1" ] && continue
    ( variant "$v"; p=$SRC/$SHARD2; [ -f "$p" ] && [ "$(stat -c %s "$p")" = "$SIZE2" ] && echo "$p" ) && return 0
  done
  return 1
}

install_variant() {  # fast|quality
  variant "$1"
  say "Model: Qwen4-35B-A3B Uncensored $Q ($1)"
  if [ -f "$OUT/config.json" ] && [ -f "$OUT/gguf.json" ] \
     && [ "$(stat -c %s "$SRC/$SHARD1" 2>/dev/null)" = "$SIZE1" ] \
     && [ "$(stat -c %s "$SRC/$SHARD2" 2>/dev/null)" = "$SIZE2" ]; then
    echo "already downloaded and imported: $OUT (left untouched)"
    return
  fi
  mkdir -p "$SRC"
  local other need_kb avail_kb
  if [ ! -f "$SRC/$SHARD2" ] && other=$(shared_shard2 "$1"); then
    echo "the second file is shared with $other: linking it instead of downloading 11.5 GB again"
    ln "$other" "$SRC/$SHARD2" 2>/dev/null || cp --reflink=auto "$other" "$SRC/$SHARD2"
    if [ -f "$other.sha-ok" ]; then touch "$SRC/$SHARD2.sha-ok"; fi
  fi
  need_kb=$(( (SIZE1 + 4 * 1024 * 1024 * 1024) / 1024 ))           # the first file plus room to import and breathe
  [ -f "$SRC/$SHARD2" ] || need_kb=$(( need_kb + SIZE2 / 1024 ))
  avail_kb=$(df --output=avail -k "$MODELS" 2>/dev/null | tail -1 | tr -d ' ')
  [ "${avail_kb:-0}" -ge "$need_kb" ] || die "only $(( ${avail_kb:-0} / 1024 / 1024 )) GB free in $MODELS: need about $(( need_kb / 1024 / 1024 )) GB for $Q"
  fetch "$SRC" "$SHARD1" "$SIZE1" "$SHA1"
  fetch "$SRC" "$SHARD2" "$SIZE2" "$SHA2"
  mkdir -p "$MODELS_ROOT"
  "$DIR/c/coli" import "$SRC/$SHARD1" --out "$OUT"
  # a name the model picker can tell apart (both quants carry the same name inside the GGUF)
  "$PY" - "$OUT/config.json" "$PNAME" <<'PY' || warn "could not set the picker name of $OUT"
import json, os, sys
path, name = sys.argv[1:3]
cfg = json.load(open(path))
cfg.setdefault("colibri_gguf", {})["name"] = name
tmp = path + ".tmp"
json.dump(cfg, open(tmp, "w"), indent=2)
os.replace(tmp, path)
PY
}

if [ "$want_model" = ask ]; then
  if [ "$yes" = 1 ]; then want_model=fast
  elif [ -r /dev/tty ]; then
    echo
    echo "Which Qwen4-35B-A3B Uncensored model should be downloaded from Hugging Face?"
    echo "  1) fast     IQ2_XS  24 GB  about 3x faster on an 8 GB GPU (31 vs 11 tok/s on an RTX 4060 laptop), slightly lower quality"
    echo "  2) quality  IQ3_S   31 GB  best quality, slower when the GPU is small"
    echo "  3) both             44 GB  the 11.5 GB second file is shared; switch in the app's model picker"
    echo "  4) none             skip the download (run this again later to add one)"
    read -rp "Choice [1]: " ans </dev/tty || ans=1
    case ${ans:-1} in 2|q*) want_model=quality ;; 3|b*) want_model=both ;; 4|n*) want_model=none ;; *) want_model=fast ;; esac
  else want_model=fast; fi
fi

case $want_model in
  fast|quality) install_variant "$want_model" ;;
  both) install_variant fast; install_variant quality ;;
  *) echo "skipping the model download (add one later: re-run with --model fast, quality or both)" ;;
esac
# the model the app starts with when its config has none (or a missing one): fast if it is here, else quality
variant fast; MODEL_OUT=$OUT
if [ ! -f "$MODEL_OUT/config.json" ]; then
  variant quality
  if [ -f "$OUT/config.json" ]; then MODEL_OUT=$OUT; else variant fast; MODEL_OUT=$OUT; fi
fi

# --- 5. what you chose: the window, the web command, or both ----------------------------------------
mkdir -p "$HOME/.local/bin" "$HOME/.config/colibri-app" "$DATA"
if [ "$mode" = app ] || [ "$mode" = both ]; then
  say "Installing the colibri app (window and menu entry)"
  mkdir -p "$HOME/.local/share/applications"
  install -m755 "$DIR/omarchy/colibri_app.py" "$DATA/colibri_app.py"
  install -m755 "$DIR/omarchy/colibri-app" "$HOME/.local/bin/colibri-app"
  cat > "$HOME/.local/share/applications/colibri.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Colibri
Comment=Local LLM chat (starts and stops the colibri service)
Exec=$HOME/.local/bin/colibri-app
Icon=utilities-terminal
Terminal=false
Categories=Utility;Development;
StartupWMClass=colibri_app.py
EOF
  command -v update-desktop-database >/dev/null && update-desktop-database "$HOME/.local/share/applications" || true
fi
if [ "$mode" = web ] || [ "$mode" = both ]; then
  say "Installing colibri-web (the page on http://127.0.0.1:8090)"
  install -m755 "$DIR/omarchy/colibri_web.py" "$DATA/colibri_web.py"
  install -m755 "$DIR/omarchy/colibri-web" "$HOME/.local/bin/colibri-web"
  if [ "$want_service" = 1 ]; then
    if command -v systemctl >/dev/null && systemctl --user show-environment >/dev/null 2>&1; then
      mkdir -p "$HOME/.config/systemd/user"
      install -m644 "$DIR/omarchy/colibri-web.service" "$HOME/.config/systemd/user/colibri-web.service"
      systemctl --user daemon-reload && systemctl --user enable --now colibri-web.service \
        && echo "service enabled: systemctl --user status colibri-web   (on a server: loginctl enable-linger $USER keeps it running after you log out)" \
        || warn "the systemd user service could not be enabled; start it by hand with: colibri-web start"
    else
      warn "--service needs a systemd user session, and there is none here; use: colibri-web start"
    fi
  fi
fi

# config: point it at this install (keep the user's other settings; a CUDA_HOME other than the Arch default is recorded)
"$PY" - "$HOME/.config/colibri-app/config.json" "$DIR/c/coli" "$MODEL_OUT" "${CUDA_DIR:-}" <<'PY'
import json, os, sys
path, coli, model, cuda = sys.argv[1:5]
try:
    cfg = json.load(open(path))
except (OSError, ValueError):
    cfg = {}
if not os.path.exists(cfg.get("coli", "")):
    cfg["coli"] = coli
if not os.path.exists(cfg.get("model", "")):
    cfg["model"] = model
if cuda and cuda != "/opt/cuda" and "CUDA_HOME" not in cfg.get("env", {}):
    cfg.setdefault("env", {})["CUDA_HOME"] = cuda
json.dump(cfg, open(path, "w"), indent=2)
PY

say "Done ($backend build)"
case ":$PATH:" in *":$HOME/.local/bin:"*) onpath=1 ;; *) onpath=0 ;; esac
if [ "$mode" = app ] || [ "$mode" = both ]; then echo "Start the window from the application menu (Colibri) or run:  $HOME/.local/bin/colibri-app"; fi
if [ "$mode" = web ] || [ "$mode" = both ]; then
  echo "Start the web service:  $HOME/.local/bin/colibri-web start      then open  http://127.0.0.1:8090"
  echo "   (status / stop / logs: colibri-web status | stop | logs).  It listens on this machine only; on a remote one use an SSH tunnel with the same port: ssh -L 8090:127.0.0.1:8090 <host>"
fi
[ "$onpath" = 1 ] || echo "Add ~/.local/bin to your PATH to use the short names:  echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.bashrc"
echo "Log: $LOG"
