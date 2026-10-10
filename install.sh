#!/bin/sh
# Run from an extracted, reviewed Syncslop source bundle. No curl-to-shell.
set -eu
base=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if test -n "${TERMUX_VERSION:-}" && command -v pkg >/dev/null 2>&1; then
    if ! command -v python >/dev/null 2>&1 || ! command -v sftp >/dev/null 2>&1; then
        printf '%s\n' 'Installing the Termux Python and OpenSSH prerequisites.'
        pkg install -y python openssh
    fi
fi
if command -v python3 >/dev/null 2>&1; then
    exec python3 "$base/installer.py" "$@"
elif command -v python >/dev/null 2>&1; then
    exec python "$base/installer.py" "$@"
fi
printf '%s\n' 'Syncslop needs Python 3.11 or later. Install Python, then reopen this setup.' >&2
exit 1
