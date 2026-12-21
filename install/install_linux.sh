#!/usr/bin/env bash
# ios-perf: no-sudo installer for Linux (Ubuntu 22.04+).
#
# Installs everything into your home folder and this repository:
#   * uv (Python package manager) into ~/.local/bin, if it is not installed yet
#   * a virtual environment in <repo>/.venv (Python >= 3.11; uv downloads one if the system has none)
#   * ios-perf with the `tools` extra (ffmpeg and mitmproxy as pip packages, so no apt)
#   * a link ~/.local/bin/ios-perf -> <repo>/.venv/bin/ios-perf
# then runs `ios-perf doctor` against the connected iPhone.
#
# The only system piece is usbmuxd (the USB service for iPhones); it needs an administrator once.
# Safe to run again: every step checks what is already there.
#
# Usage: install/install_linux.sh [--dev] [--pair] [--no-doctor] [--python <version>]
#   --dev        also install the developer tools (pytest, ruff, black, mypy)
#   --pair       let doctor show the Trust dialog on the iPhone if it is not paired yet
#   --no-doctor  skip the final device check (e.g. no iPhone connected)
#   --python V   Python version for the venv (default: system Python if >= 3.11, else uv's)

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="$REPO/.venv"
BIN_DIR="${XDG_BIN_HOME:-$HOME/.local/bin}"
USBMUXD_SOCKET="${USBMUXD_SOCKET_ADDRESS:-/var/run/usbmuxd}"
EXTRAS="tools"
RUN_DOCTOR=1
DOCTOR_ARGS=()
PYTHON_REQUEST=">=3.11"
ORIG_PATH="$PATH"

if [ -t 1 ]; then B=$'\033[1m' Y=$'\033[33m' R=$'\033[31m' N=$'\033[0m'; else B='' Y='' R='' N=''; fi
say() { printf '%s==>%s %s\n' "$B" "$N" "$*"; }
warn() { printf '%sWARN:%s %s\n' "$Y" "$N" "$*" >&2; }
die() { printf '%sERROR:%s %s\n' "$R" "$N" "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --dev) EXTRAS="tools,dev" ;;
    --pair) DOCTOR_ARGS+=(--pair) ;;
    --no-doctor) RUN_DOCTOR=0 ;;
    --python) [ $# -ge 2 ] || die "--python needs a version, e.g. --python 3.12"; PYTHON_REQUEST="$2"; shift ;;
    -h|--help) sed -n '2,21p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown option: $1 (see --help)" ;;
  esac
  shift
done

[ "$(uname -s)" = "Linux" ] || die "this installer is for Linux; on macOS follow README 'Development'."
if [ "$(id -u)" -eq 0 ]; then
  warn "running as root is not needed and puts files in root's home; run it as the tester's own user."
fi
[ -f "$REPO/pyproject.toml" ] || die "cannot find pyproject.toml in $REPO (run the script from the ios-perf checkout)."

# 1. usbmuxd: the only system package. We cannot install it without root, so explain the request.
say "Checking usbmuxd (USB service for iPhones)"
if [ -S "$USBMUXD_SOCKET" ]; then
  if [ -r "$USBMUXD_SOCKET" ] && [ -w "$USBMUXD_SOCKET" ]; then
    echo "    ok: $USBMUXD_SOCKET is running and usable by $(id -un)"
  else
    warn "$USBMUXD_SOCKET exists but $(id -un) cannot use it."
    cat >&2 <<EOF
    Ask your IT / system administrator to let your user reach usbmuxd, e.g. make the socket
    world-writable (Ubuntu's default: srw-rw-rw-) or add you to the group that owns it:
        ls -l $USBMUXD_SOCKET
EOF
  fi
else
  warn "usbmuxd is not running ($USBMUXD_SOCKET not found). The install continues, but no iPhone will be seen."
  cat >&2 <<EOF
    Ask your IT / system administrator to run, once:
        sudo apt install usbmuxd
        sudo systemctl enable --now usbmuxd    # usually starts by itself when an iPhone is plugged in
    It is the standard Ubuntu package for talking to iPhones over USB (Ubuntu desktop ships it).
    Nothing else in ios-perf needs root.
EOF
fi

# 2. uv
say "Checking uv"
export PATH="$BIN_DIR:$HOME/.cargo/bin:$PATH"
if command -v uv >/dev/null 2>&1; then
  echo "    ok: $(uv --version) at $(command -v uv)"
else
  say "Installing uv into $BIN_DIR (no root)"
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' EXIT
  if command -v curl >/dev/null 2>&1; then
    curl -LsSf https://astral.sh/uv/install.sh -o "$tmp/uv-install.sh"
  elif command -v wget >/dev/null 2>&1; then
    wget -qO "$tmp/uv-install.sh" https://astral.sh/uv/install.sh
  else
    die "neither curl nor wget is available to download uv; install uv by hand: https://docs.astral.sh/uv/"
  fi
  # UV_NO_MODIFY_PATH: do not edit shell profiles; we tell the user about PATH below.
  UV_INSTALL_DIR="$BIN_DIR" UV_NO_MODIFY_PATH=1 sh "$tmp/uv-install.sh"
  command -v uv >/dev/null 2>&1 || die "uv was installed but is not found in $BIN_DIR"
  echo "    ok: $(uv --version)"
fi

# 3. Virtual environment (kept if it already exists and works)
say "Preparing the virtual environment in $VENV"
if [ -x "$VENV/bin/python" ] && "$VENV/bin/python" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
  echo "    ok: reusing $("$VENV/bin/python" --version)"
else
  [ -e "$VENV" ] && warn "replacing an unusable environment at $VENV"
  # uv uses the system Python when it satisfies the request, otherwise it downloads its own.
  uv venv --clear --python "$PYTHON_REQUEST" "$VENV"
fi

# 4. Install ios-perf (re-running upgrades in place; pinned versions stay pinned)
say "Installing ios-perf[$EXTRAS] (this can take a minute the first time)"
# --compile-bytecode: without .pyc files every ios-perf command recompiles its imports (~6 s on
# the test machine) when Python may not write them (PYTHONDONTWRITEBYTECODE, read-only venv).
( cd "$REPO" && VIRTUAL_ENV="$VENV" uv pip install --compile-bytecode --python "$VENV/bin/python" -e ".[$EXTRAS]" )

# 5. Command on PATH
mkdir -p "$BIN_DIR"
LINK="$BIN_DIR/ios-perf"
if [ -L "$LINK" ] || [ ! -e "$LINK" ]; then
  ln -sfn "$VENV/bin/ios-perf" "$LINK"
  echo "    linked $LINK -> $VENV/bin/ios-perf"
else
  warn "$LINK exists and is not a link; left alone. Use $VENV/bin/ios-perf directly."
fi
case ":$ORIG_PATH:" in
  *":$BIN_DIR:"*) ;;
  *) warn "$BIN_DIR is not on your PATH; add it (e.g. in ~/.bashrc): export PATH=\"$BIN_DIR:\$PATH\"" ;;
esac

# 6. Device check
if [ "$RUN_DOCTOR" -eq 1 ]; then
  say "Checking the iPhone: ios-perf doctor ${DOCTOR_ARGS[*]:-}"
  echo "    Unlock the iPhone. If it asks 'Trust This Computer?', tap Trust and enter the passcode."
  if "$VENV/bin/ios-perf" doctor "${DOCTOR_ARGS[@]}"; then
    say "Done. Start a run with: ios-perf run --app <bundle id> --name <run name>"
  else
    warn "doctor reported a FAIL above; fix it and run 'ios-perf doctor' again (the install itself is complete)."
    exit 1
  fi
else
  say "Done (doctor skipped). Check the phone later with: ios-perf doctor"
fi
