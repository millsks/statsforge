#!/usr/bin/env bash
# Add a release's section to CHANGELOG.md, above the newest section already there. Older sections never change.
#
#   pixi run changelog v0.2.0
set -euo pipefail
tag="${1:?usage: changelog.sh vX.Y.Z}"
file="${2:-CHANGELOG.md}"
section="$(git cliff --unreleased --tag "$tag" | sed '/./,$!d')"
first=$(grep -n '^## ' "$file" | head -1 | cut -d: -f1)
{
  head -n "$((first - 1))" "$file"
  printf '%s\n\n' "$section"
  tail -n "+$first" "$file"
} > "$file.new"
mv "$file.new" "$file"
