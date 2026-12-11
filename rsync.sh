#!/usr/bin/env bash
# Mirror the ZIM library and its RAG index archives to the kiwix device.
# Source defaults to the data volume: *.zim files plus the matching
# "<book>_<hash>_rag_index/" archive directories; everything else is skipped.
set -euo pipefail

SRC=${1:-/Volumes/Data/ZIM}
DEST=${2:-ktemata@ktemata-wifi:/srv/kiwix/zim/}

rsync -ahzP --stats --delete \
  --include='*.zim' \
  --include='*_rag_index/' \
  --include='*_rag_index/***' \
  --exclude='*' \
  "$SRC/" "$DEST"
