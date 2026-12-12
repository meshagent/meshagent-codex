#!/usr/bin/env bash
set -euo pipefail

inputs="$(cd "$(dirname "$0")" && pwd)"
destination="$1"
work="$(mktemp -d "${TMPDIR:-/tmp}/meshagent-codex-cell.XXXXXXXX")"
trap 'rm -rf -- "$work"' EXIT

cp "$inputs/package.json" "$inputs/package-lock.json" "$inputs/componentize.mjs" "$inputs/cell.js" "$work/"
mkdir "$work/wit"
cp "$inputs/world.wit" "$work/wit/"
wit_release="wasip2-1.0.1+wasi-0.2.4"
wit_sha256="0562428422c63773dad2c345a1882263bbf4d65cf3f42e90921f787ef5ad58e7"
wit_archive="$work/$wit_release.crate"
for cached in "${CARGO_HOME:-$HOME/.cargo}"/registry/cache/*/"$wit_release.crate"; do
  if [[ -f "$cached" ]]; then
    cp "$cached" "$wit_archive"
    break
  fi
done
if [[ ! -f "$wit_archive" ]]; then
  curl -fsSL "https://static.crates.io/crates/wasip2/$wit_release.crate" -o "$wit_archive"
fi
printf '%s  %s\n' "$wit_sha256" "$wit_archive" | shasum -a 256 -c -
tar -xf "$wit_archive" -C "$work/wit" --strip-components=2 "$wit_release/wit/deps"

(
  cd "$work"
  npm ci --ignore-scripts --no-audit --no-fund
  node componentize.mjs
)
install -m 0755 "$work/codex-code-mode-cell.wasm" "$destination"
