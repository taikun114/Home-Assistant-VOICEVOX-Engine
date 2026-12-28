#!/bin/bash
set -eu
mkdir -p /run/supervisor
sed -i '/^image:/d' /tmp/voicevox_engine_addon/config.yaml
WORKSPACE_DIRECTORY=/tmp/voicevox_engine_addon bash devcontainer_bootstrap

# 開発イメージと新しいSupervisorの間で実行用ディレクトリを共有する。
if grep -q ':/run/os:' /usr/bin/supervisor_run; then
    exec supervisor_run
fi
sed '/-v \/mnt\/supervisor:\/data/i\        -v /run/supervisor:/run/os:rw \\' /usr/bin/supervisor_run > /tmp/start
grep -q ':/run/os:' /tmp/start
exec bash /tmp/start
