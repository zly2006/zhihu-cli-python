#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
SKILL_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
WHEEL="$SKILL_DIR/assets/zhihu_cli_python-0.2.1-py3-none-any.whl"

if ! command -v uv >/dev/null 2>&1; then
  printf '%s\n' '{"ok":false,"error":{"code":"INSTALL_PREREQUISITE_MISSING","message":"uv is required"}}'
  exit 8
fi
if [ ! -f "$WHEEL" ]; then
  printf '%s\n' '{"ok":false,"error":{"code":"INVALID_PACKAGE","message":"bundled wheel is missing"}}'
  exit 8
fi

uv tool install --force "$WHEEL" >&2
BIN_DIR=$(uv tool dir --bin)
BINARY="$BIN_DIR/zhihu-cli-python"
if [ ! -x "$BINARY" ]; then
  printf '%s\n' '{"ok":false,"error":{"code":"INSTALL_FAILED","message":"zhihu-cli-python executable was not created"}}'
  exit 8
fi
VERSION=$($BINARY version | sed -n 's/.*"version":"\([^"]*\)".*/\1/p')
printf '{"ok":true,"installed":true,"version":"%s","binary_path":"%s"}\n' "$VERSION" "$BINARY"
