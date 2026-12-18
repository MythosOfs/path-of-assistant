#!/usr/bin/env bash
# Fetch or update the Path of Building 2 (PoE2) sources that the Linux PoB engine needs.
# Idempotent: clones shallowly the first time, fast-forwards afterwards.
# Target: ${POB2_PATH:-$HOME/.local/share/path-of-assistant/pob2}
set -euo pipefail

REPO_URL="https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2"
TARGET="${POB2_PATH:-$HOME/.local/share/path-of-assistant/pob2}"

command -v git >/dev/null || { echo "git is required" >&2; exit 1; }

if [ -d "$TARGET/.git" ]; then
    echo "Updating $TARGET"
    git -C "$TARGET" fetch --depth 1 origin
    git -C "$TARGET" reset --hard FETCH_HEAD
elif [ -e "$TARGET" ] && [ -n "$(ls -A "$TARGET" 2>/dev/null)" ]; then
    echo "$TARGET exists and is not a PoB2 git checkout; refusing to touch it" >&2
    exit 1
else
    echo "Cloning $REPO_URL into $TARGET"
    mkdir -p "$(dirname "$TARGET")"
    git clone --depth 1 "$REPO_URL" "$TARGET"
fi

[ -f "$TARGET/src/Launch.lua" ] || { echo "src/Launch.lua missing after fetch" >&2; exit 1; }
echo "PoB2 ready: $TARGET ($(git -C "$TARGET" rev-parse --short HEAD))"
