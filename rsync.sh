#!/usr/bin/env bash
# Mirror the ZIM library to the kiwix device and install its RAG index archives.
#
# ZIMs are mirrored by rsync. RAG index directories are copied one by one into
# the name ktemata-ai derives from the *device's* ZIM path, because the local
# directories carry a hash of the source path and rsync cannot rename.
set -euo pipefail

SRC=${1:-/Volumes/Data/ZIM}
DEST=${2:-ktemata@ktemata-wifi:/srv/kiwix/zim/}

RHOST=${DEST%%:*}
RPATH=${DEST#*:}
ZIM_DIR=${RPATH%/}

hash8() {
  if command -v md5sum >/dev/null 2>&1; then
    printf '%s' "$1" | md5sum | cut -c1-8
  else
    printf '%s' "$1" | md5 -q | cut -c1-8
  fi
}

# ZIMs only. Everything else, including *_rag_index directories, is excluded and
# therefore protected from --delete; the indexes are installed below.
rsync -ahzP --stats --delete \
  --include='*.zim' \
  --exclude='*' \
  "$SRC/" "$DEST"

# Each index travels to "<stem>_<md5 of the device ZIM path>_rag_index/".
for index in "$SRC"/*_rag_index; do
  [ -d "$index" ] || continue
  name=$(basename "$index")
  if [[ $name =~ ^(.+)_[0-9a-f]{8}_rag_index$ ]]; then
    stem=${BASH_REMATCH[1]}
  else
    printf 'skip: %s (unexpected name)\n' "$index" >&2
    continue
  fi
  [ -f "$SRC/$stem.zim" ] || continue
  target="${stem}_$(hash8 "$ZIM_DIR/$stem.zim")_rag_index"
  rsync -ahP --delete "$index/" "$RHOST:$ZIM_DIR/$target/"
done

# New files arrive as ktemata:ktemata (non-root rsync cannot map source group
# "staff"); normalise them to the kiwix group the service uses.
ssh "$RHOST" "chgrp -R kiwix '$ZIM_DIR'"
