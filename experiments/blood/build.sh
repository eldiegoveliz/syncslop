#!/bin/sh
# Builds build/compare and build/scan for any x86-64 CPU. BLOOD is the compiler command (see README.md).
set -eu
cd "$(dirname "$0")"
mkdir -p build
for name in compare scan; do
    case $name in compare) entry=compare.main ;; scan) entry=compare.scan.main ;; esac
    BLOOD_CPU=generic "${BLOOD:-blood}" build "$entry" -o "build/$name"
done
