#!/bin/sh
# Builds build/compare for any x86-64 CPU. BLOOD is the compiler command (see README.md).
set -eu
cd "$(dirname "$0")"
mkdir -p build
BLOOD_CPU=generic "${BLOOD:-blood}" build compare.main -o build/compare
