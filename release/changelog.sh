#!/usr/bin/env bash
# Add a release's section to CHANGELOG.md, above the newest section already there. Older sections never change.
#
#   pixi run changelog v0.2.0
set -euo pipefail
tag="${1:?usage: changelog.sh vX.Y.Z}"
file="${2:-CHANGELOG.md}"
section="$(git cliff --unreleased --tag "$tag" | sed '/./,$!d')"
grep -q '^## ' <<< "$section" || { echo "No commit since the last release belongs in the changelog." >&2; exit 1; }
first=$({ grep -n '^## ' "$file" || true; } | head -1 | cut -d: -f1)
first="${first:-$(($(wc -l < "$file") + 1))}"
{
  head -n "$((first - 1))" "$file"
  printf '%s\n' "$section"
  if tail -n "+$first" "$file" | grep -q .; then echo; tail -n "+$first" "$file"; fi
} > "$file.new"
mv "$file.new" "$file"
