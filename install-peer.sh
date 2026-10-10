#!/bin/sh
# Run the extracted, reviewed release. This script never downloads remote code.
set -eu
install_prerequisites=false
for option in "$@"; do
    if [ "$option" = '--install-prerequisites' ]; then install_prerequisites=true; fi
done
if [ "$install_prerequisites" = true ]; then
    if [ -n "${PREFIX:-}" ] && [ "$PREFIX" = '/data/data/com.termux/files/usr' ]; then
        /data/data/com.termux/files/usr/bin/pkg install -y python openssl
    elif [ -r /etc/os-release ]; then
        . /etc/os-release
        case "$ID" in
            debian|ubuntu)
                if [ "$(id -u)" -eq 0 ]; then
                    /usr/bin/apt-get update
                    /usr/bin/apt-get install -y python3 openssl
                else
                    /usr/bin/sudo /usr/bin/apt-get update
                    /usr/bin/sudo /usr/bin/apt-get install -y python3 openssl
                fi
                ;;
            *) printf '%s\n' 'Automatic prerequisites support Debian, Ubuntu, and Termux.' >&2; exit 1 ;;
        esac
    else
        printf '%s\n' 'Install Python 3 and OpenSSL before running this release.' >&2; exit 1
    fi
fi
command -v python3 >/dev/null || { printf '%s\n' 'Python 3 is missing. Run with --install-prerequisites to install it.' >&2; exit 1; }
command -v openssl >/dev/null || { printf '%s\n' 'OpenSSL is missing. Run with --install-prerequisites to install it.' >&2; exit 1; }
script_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
# Remove only our fixed wrapper option without reinterpreting remaining args.
python3 - "$script_dir" "$@" <<'PY'
import os, sys
from pathlib import Path
source = Path(sys.argv[1])
arguments = [v for v in sys.argv[2:] if v != '--install-prerequisites']
# The release must have been reviewed or verified before this executable is run.
os.execv(sys.executable, [sys.executable, '-B', str(source / 'peer_installer.py'),
    *arguments, 'install', '--source', str(source), '--reviewed-source'])
PY
