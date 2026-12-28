#!/bin/bash
set -euo pipefail

app="$(cd "$(dirname "$0")/../../../../voicevox_engine_addon" && pwd)"
version=$(awk -F '"' '/^version: "/ {print $2}' "$app/config.yaml")
image=$(awk '/^image: / {print $2}' "$app/config.yaml")
engine=$(awk -F= '/^ENV VERSION=/ {print $2}' "$app/Dockerfile")
if [[ ! $version =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[a-zA-Z0-9_.-]+)?$ ||
      $image != */*'-{arch}' || -z $engine ]]; then
    echo "バージョン、イメージ名、エンジン設定を確認してください。" >&2
    exit 1
fi

case "$#:$*" in
    0:) targets=(amd64 aarch64) ;;
    1:amd64|1:aarch64) targets=("$1") ;;
    *) echo "使い方: bash build.sh [amd64|aarch64]" >&2; exit 2 ;;
esac

case "$(docker info --format '{{.Architecture}}')" in
    arm64|aarch64) host=aarch64 ;;
    x86_64|amd64) host=amd64 ;;
    *) echo "Dockerのアーキテクチャを確認してください。" >&2; exit 1 ;;
esac

args=(--test -t /data -i "${image#*/}" -d "${image%%/*}" -v "$version")
for arch in "${targets[@]}"; do
    args+=("--$arch")
done
if [[ $version == *-* ]]; then
    args+=(--no-latest)
    echo "開発版 $version のバージョン付きタグだけを作成します。"
else
    echo "正式版 $version と latest を作成します。"
fi

docker run --rm --privileged -e BUILDKIT_PROGRESS=plain \
    -v "$app:/data:ro" -v /var/run/docker.sock:/var/run/docker.sock:ro \
    "ghcr.io/home-assistant/$host-builder" "${args[@]}"

for arch in "${targets[@]}"; do
    repo="${image/\{arch\}/$arch}"
    platform=$arch
    if [[ $arch == aarch64 ]]; then
        platform=arm64
    fi
    ref="$repo:$version"
    id=$(docker image inspect --format '{{.Id}}' "$ref")
    actual=$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$ref")
    if [[ $actual != "linux/$platform" ]] ||
       ! docker image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$ref" | grep -Fxq "VERSION=$engine"; then
        echo "$ref のプラットフォームまたはエンジンのバージョンが異なります。" >&2
        exit 1
    fi
    if [[ $version != *-* ]]; then
        if [[ $(docker image inspect --format '{{.Id}}' "$repo:latest") != "$id" ]]; then
            echo "$repo:latest と $ref のイメージが異なります。" >&2
            exit 1
        fi
        echo "検証済み: $repo:latest"
    fi
    echo "検証済み: $ref (${actual}、エンジン $engine)"
done
