#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT_PATH="${1:-$SCRIPT_DIR/initrd-chroma.img}"
CC="${CROSS_COMPILE:-aarch64-linux-gnu-}gcc"
STRIP="${CROSS_COMPILE:-aarch64-linux-gnu-}strip"

if ! command -v "$CC" >/dev/null 2>&1; then
  echo "ERROR: $CC not found (install gcc-aarch64-linux-gnu)" >&2
  exit 1
fi

OUT_PATH="$(realpath -m "$OUT_PATH")"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

mkdir -p "$WORK/root"/{dev,proc,sys,mnt/host,newroot}
options=()
if [[ $# -gt 1 ]]; then
  # The caller must opt into running a trusted device staging script.
  bash "$2" "$WORK/root"
  [[ -x "$WORK/root/device-init" ]] || { echo "Missing device-init" >&2; exit 1; }
  options+=(-DCHROMA_DEVICE_INIT)
fi
"$CC" "${options[@]}" -static -Os -Wall -Wextra -Werror "$SCRIPT_DIR/init.c" -o "$WORK/root/init"
if command -v "$STRIP" >/dev/null 2>&1; then
  "$STRIP" "$WORK/root/init"
fi
chmod 0755 "$WORK/root/init"

mkdir -p "$(dirname "$OUT_PATH")"
(
  cd "$WORK/root"
  find . -print0 | LC_ALL=C sort -z | cpio --null -ov --format=newc --owner=0:0 2>/dev/null | gzip -9 > "$OUT_PATH"
)
ls -lh "$OUT_PATH"
