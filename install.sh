#!/usr/bin/env bash
# winp installer. Safe to re-run.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN="${HOME}/.local/bin"

echo "==> checking this system"
"${HERE}/bin/winp" doctor || {
    echo "winp: this system is not supported; nothing was installed." >&2
    exit 1
}

echo "==> linking ${BIN}/winp"
mkdir -p "${BIN}"
ln -sfn "${HERE}/bin/winp" "${BIN}/winp"

case ":${PATH}:" in
    *":${BIN}:"*) ;;
    *) echo "note: ${BIN} is not on your PATH" ;;
esac

echo "==> installing the SUPER+P keybind"
"${HERE}/bin/winp" install-keybind "$@"

echo
echo "Done. Press SUPER+P to open the projection picker."
echo "To undo everything: winp unbind"
