#!/bin/sh
# macOS Finder 双击启动入口（.command 会由 Terminal.app 打开）
# 也支持在终端直接执行：./bin/autocoder.command
set -eu

resolve_path() {
    _p=$1
    while [ -L "$_p" ]; do
        _d=$(CDPATH= cd -- "$(dirname -- "$_p")" && pwd)
        _l=$(readlink "$_p") || break
        case "$_l" in
            /*) _p=$_l ;;
            *)  _p="$_d/$_l" ;;
        esac
    done
    printf '%s\n' "$_p"
}

SCRIPT_PATH=$(resolve_path "$0")
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$SCRIPT_PATH")" && pwd)
exec "$SCRIPT_DIR/autocoder" "$@"
