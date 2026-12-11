#!/usr/bin/env sh
set -eu

# Zero-Python bootstrap installer for ULTRON (macOS / Linux).
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/ERamaM/ULTRON/main/install.sh | sh
#   ./install.sh [--project DIR] [--platforms claude,codex] [--update] [--uninstall]

ULTRON_REPO="${ULTRON_REPO:-https://github.com/ERamaM/ULTRON}"
ULTRON_REF="${ULTRON_REF:-main}"

fail() {
    trap '' INT TERM HUP
    # All callers pass fixed messages without JSON metacharacters.
    printf '{"error":"bootstrap_failed","detail":"%s"}\n' "$1"
    exit 1
}

prepend_path() {
    [ -n "${HOME:-}" ] || return 0
    for bin_dir in "$HOME/.local/bin" "$HOME/.cargo/bin"; do
        case ":${PATH-}:" in
            *":$bin_dir:"*) ;;
            *) [ -d "$bin_dir" ] && PATH="$bin_dir${PATH:+:$PATH}" ;;
        esac
    done
    export PATH
}

is_source_dir() {
    [ -f "$1/install.py" ] && [ -f "$1/skill/ultron/SKILL.md" ]
}

find_python() {
    for candidate in python3 python; do
        if command -v "$candidate" >/dev/null 2>&1; then
            if "$candidate" -c "import sys, venv, ensurepip; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >/dev/null 2>&1; then
                printf '%s\n' "$candidate"
                return 0
            fi
        fi
    done
    return 1
}

download_to() {
    url="$1"
    dest="$2"
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL "$url" -o "$dest"
    elif command -v wget >/dev/null 2>&1; then
        wget -qO "$dest" "$url"
    else
        fail "curl or wget is required to download ULTRON."
    fi
}

install_uv() {
    echo "[ultron] Python 3.12+ with venv not found; bootstrapping standalone uv + Python 3.12..." >&2
    ensure_tmp_dir
    uv_installer="$TMP_DIR/install-uv.sh"
    if command -v curl >/dev/null 2>&1; then
        curl -LsSf --proto '=https' --tlsv1.2 https://astral.sh/uv/install.sh -o "$uv_installer" ||
            fail "Could not download the standalone uv installer."
    elif command -v wget >/dev/null 2>&1; then
        wget -qO "$uv_installer" --https-only --max-redirect=0 https://releases.astral.sh/installers/uv/latest/uv-installer.sh ||
            fail "Could not download the standalone uv installer."
    else
        fail "curl or wget is required to install uv."
    fi
    sh "$uv_installer" >&2 || fail "The standalone uv installer failed."
    prepend_path
    if ! command -v uv >/dev/null 2>&1; then
        fail "Standalone uv installed but was not found on PATH."
    fi
}

TMP_DIR=""
ensure_tmp_dir() {
    if [ -z "$TMP_DIR" ]; then
        TMP_DIR=$(mktemp -d) || fail "Could not create a temporary directory for ULTRON."
    fi
}

# shellcheck disable=SC2329 # invoked from a trap
cleanup() {
    if [ -n "$TMP_DIR" ] && [ -d "$TMP_DIR" ]; then
        rm -rf "$TMP_DIR"
    fi
}

# shellcheck disable=SC2329 # invoked from a trap
stop_bootstrap() {
    trap '' INT TERM HUP
    printf '%s\n' '{"error":"terminated","detail":"ULTRON bootstrap was interrupted."}'
    exit "$1"
}

trap_bootstrap_signals() {
    trap 'stop_bootstrap 130' INT
    trap 'stop_bootstrap 143' TERM
    trap 'stop_bootstrap 129' HUP
}

trap cleanup EXIT
trap_bootstrap_signals

prepend_path

SRC_DIR=""
# A piped invocation has the shell's name as $0. Only an invoked file can select local sources.
case "$0" in
    */*|install.sh)
        if [ -f "$0" ]; then
            SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd) ||
                fail "Could not locate the directory containing install.sh."
            if is_source_dir "$SCRIPT_DIR"; then
                SRC_DIR="$SCRIPT_DIR"
            fi
        fi
        ;;
esac

if [ -z "$SRC_DIR" ]; then
    # --dev links the skill and an editable runtime to the source folder, but a downloaded source is removed
    # when this script exits. ("--de" is argparse's unambiguous abbreviation of --dev.)
    for arg in "$@"; do
        case "$arg" in
            --de|--dev)
                printf '%s\n' '{"error": "usage", "detail": "--dev needs a git checkout of ULTRON; clone the repository and run ./install.sh --dev there"}'
                exit 2
                ;;
        esac
    done
    if ! command -v tar >/dev/null 2>&1; then
        fail "tar is required to unpack the ULTRON archive."
    fi
    ensure_tmp_dir
    ARCHIVE="$TMP_DIR/ultron.tar.gz"
    ARCHIVE_URL="${ULTRON_REPO}/archive/refs/heads/${ULTRON_REF}.tar.gz"
    echo "[ultron] Downloading ULTRON (${ULTRON_REF}) from ${ULTRON_REPO}..." >&2
    download_to "$ARCHIVE_URL" "$ARCHIVE" || fail "Could not download the ULTRON archive."
    tar -xzf "$ARCHIVE" -C "$TMP_DIR" || fail "Could not unpack the ULTRON archive."
    for dir in "$TMP_DIR"/*; do
        if [ -d "$dir" ] && is_source_dir "$dir"; then
            SRC_DIR="$dir"
            break
        fi
    done
    if [ -z "$SRC_DIR" ]; then
        fail "The ULTRON archive did not contain install.py and skill/ultron/SKILL.md."
    fi
fi

# Runs the installer as a background child so the shell can forward termination signals to it (a trap in
# the shell only runs after a foreground child exits) and still survive it, so the EXIT trap removes the
# downloaded source. fd 3 keeps the child's stdin: an asynchronous command otherwise gets /dev/null. A
# non-interactive shell starts background children with SIGINT ignored, so INT is forwarded as TERM; HUP
# too, so install.py stops a running pip/venv step before this shell removes the source it uses.
INSTALLER_PID=""
INSTALLER_SIGNALED=0
# shellcheck disable=SC2329 # invoked from a trap
forward_signal() {
    INSTALLER_SIGNALED=1
    if [ -n "$INSTALLER_PID" ]; then
        kill -s "$1" "$INSTALLER_PID" 2>/dev/null || true
    fi
}
run_installer() {
    # Traps first, so no signal can reach the plain cleanup trap while the installer runs.
    INSTALLER_SIGNALED=0
    trap 'forward_signal TERM' INT TERM HUP
    if [ "$INSTALLER_SIGNALED" -eq 1 ]; then
        stop_bootstrap 143
    fi
    { "$@" <&3 3<&- >"$INSTALLER_REPORT" & } 3<&0
    INSTALLER_PID=$!
    if [ "$INSTALLER_SIGNALED" -eq 1 ]; then
        forward_signal TERM  # the signal arrived before INSTALLER_PID was known
    fi
    # A trapped signal interrupts wait, which then returns > 128 without the installer's status. Only then wait
    # again: the shell keeps the status of a background child until a wait reports it, so the next wait returns
    # the installer's own status (127 included), even if the child has already been reaped.
    while :; do
        INSTALLER_SIGNALED=0
        status=0
        wait "$INSTALLER_PID" || status=$?
        if [ "$INSTALLER_SIGNALED" -eq 0 ] || [ "$status" -le 128 ]; then
            break
        fi
    done
    INSTALLER_PID=""
    trap_bootstrap_signals
    return "$status"
}

validate_report() {
    [ -s "$INSTALLER_REPORT" ] || return 1
    # Open the report by path so the validator does not redirect the piped shell's stdin.
    # Match the PowerShell bootstrap's strict JSON validation using the selected runtime.
    "$@" -I -c '
import json
import sys
from pathlib import Path

def reject_constant(value):
    raise ValueError(value)

try:
    raw = Path(sys.argv[1]).read_bytes().decode()
    data = json.loads(raw, parse_constant=reject_constant)
except (OSError, ValueError, RecursionError):
    sys.exit(1)
sys.exit(0 if isinstance(data, dict) else 1)
' "$INSTALLER_REPORT" >/dev/null 2>&1
}

# `|| rc=$?` keeps `set -e` from exiting before the installer's exit code is captured. The braces make the
# shell read the whole tail before running anything, so under `curl | sh` a child that reads stdin cannot
# swallow the final `exit` and turn a failure into exit 0.
{
    ensure_tmp_dir
    INSTALLER_REPORT="$TMP_DIR/install-report"
    rc=0
    uv_python=">=3.12"
    if ! command -v uv >/dev/null 2>&1; then
        if PY_BIN=$(find_python); then
            uv_python=""
        else
            install_uv
            uv_python="3.12"
        fi
    fi
    valid_report=0
    if [ -n "$uv_python" ]; then
        run_installer uv run --python "$uv_python" --no-project "$SRC_DIR/install.py" "$@" || rc=$?
        validate_report uv run --python "$uv_python" --no-project --offline python && valid_report=1
    else
        run_installer "$PY_BIN" "$SRC_DIR/install.py" "$@" || rc=$?
        validate_report "$PY_BIN" && valid_report=1
    fi
    # Terminal output must stay one object even if the caller now interrupts the wrapper.
    trap '' INT TERM HUP
    if [ "$valid_report" -eq 1 ]; then
        cat -- "$INSTALLER_REPORT"
    else
        printf '{"error":"bootstrap_failed","detail":"Installer exited with code %s without a valid JSON report."}\n' "$rc"
        [ "$rc" -ne 0 ] || rc=1
    fi
    exit "$rc"
}
