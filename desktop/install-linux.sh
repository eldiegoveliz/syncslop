#!/bin/sh
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
command -v python3 >/dev/null || { printf '%s\n' 'Install Python first: sudo pacman -S python openssl chromium'; exit 1; }
exec python3 -B "$root/app/peer_desktop.py" install --source "$root/app" "$@"
