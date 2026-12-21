#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

SRC_DIR="$REPO_DIR/src"

DEPS_DIR="$REPO_DIR/.deps"
OBJS_DIR="$DEPS_DIR/objs"

YOSYS_SRC_DIR="$SRC_DIR/yosys_objs"
YOSYS_DST_DIR="$OBJS_DIR/yosys"


find_yosys_config() {
  # same lookup order as sxpat/utils/tools.py: .deps/bin first, then the PATH
  if [ -x "$DEPS_DIR/bin/yosys-config" ]; then
    printf '%s\n' "$DEPS_DIR/bin/yosys-config"
  elif command -v yosys-config >/dev/null 2>&1; then
    command -v yosys-config
  else
    printf "error: yosys-config not found: the yosys plugins are compiled with it, and it comes with the yosys development files (Linux: 'sudo apt install yosys-dev', macOS: it ships with 'brew install yosys')\n" >&2
    exit 1
  fi
}

compile_yosys_objects() {
  local yosys_config
  yosys_config="$(find_yosys_config)"
  mkdir -p "$YOSYS_DST_DIR"
  cd "$YOSYS_DST_DIR"
  for file in "$YOSYS_SRC_DIR"/*; do
    [ -f "$file" ] || continue
    filename="$(basename "${file%.*}")"
    "$yosys_config" --build "$filename.so" "$file"
  done
  cd -
}

compile_yosys_objects