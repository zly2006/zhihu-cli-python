#!/bin/sh
set -eu

if ! command -v uv >/dev/null 2>&1; then
  printf '%s\n' '{"ok":false,"error":{"code":"INSTALL_PREREQUISITE_MISSING","message":"uv is required"}}'
  exit 8
fi

BIN_DIR=$(uv tool dir --bin)
BINARY=${ZHIHU_PYTHON_CLI_BIN:-"$BIN_DIR/zhihu-cli-python"}
if [ ! -x "$BINARY" ]; then
  if [ "${1:-}" = "status" ]; then
    printf '%s\n' '{"ok":true,"installed":false,"auth":{"configured":false},"next_action":"request_install_consent"}'
    exit 0
  fi
  printf '%s\n' '{"ok":false,"error":{"code":"CLI_NOT_INSTALLED","message":"Run scripts/setup.sh after installation is approved"}}'
  exit 8
fi

if [ -z "${ZHIHU_CLI_ENV_FILE:-}" ]; then
  ZHIHU_CLI_ENV_FILE="$HOME/.config/zhihu-python-cli/.env"
  export ZHIHU_CLI_ENV_FILE
fi
exec "$BINARY" "$@"
