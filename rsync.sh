#!/usr/bin/env bash
# Mirror the ZIM library to the kiwix device and install its RAG index archives.
#
# ZIMs are mirrored by rsync. RAG index directories are copied one by one into
# the name ktemata-ai derives from the *device's* ZIM path, because the local
# directories carry a hash of the source path and rsync cannot rename.
#
# Steps are selectable so a ZIM-only sync does not pay for the RAG copy or the
# recursive chgrp. With no step flag all three run, preserving the old behaviour.
set -euo pipefail

usage() {
  cat <<'EOF'
usage: rsync.sh [--zim] [--rag] [--perms] [--all] [SRC] [DEST]

Steps (none given = --all):
  --zim     sync *.zim files only
  --rag     sync *_rag_index directories only
  --perms   chgrp -R kiwix on the destination ZIM directory only
  --all     run all three steps

SRC defaults to /Volumes/Data/ZIM.
DEST defaults to ktemata@ktemata-wifi:/srv/kiwix/zim/.

Examples:
  rsync.sh --zim                 # only copy ZIMs
  rsync.sh --rag --perms         # copy indexes, then fix group ownership
  rsync.sh --all SRC DEST
EOF
}

do_zim=0
do_rag=0
do_perms=0
step_given=0
SRC=""
DEST=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    --zim) do_zim=1; step_given=1 ;;
    --rag) do_rag=1; step_given=1 ;;
    --perms|--chgrp) do_perms=1; step_given=1 ;;
    --all) do_zim=1; do_rag=1; do_perms=1; step_given=1 ;;
    -h|--help) usage; exit 0 ;;
    --*) printf 'unknown option: %s\n' "$1" >&2; usage >&2; exit 2 ;;
    *)
      if [ -z "$SRC" ]; then
        SRC=$1
      elif [ -z "$DEST" ]; then
        DEST=$1
      else
        printf 'unexpected argument: %s\n' "$1" >&2
        usage >&2
        exit 2
      fi
      ;;
  esac
  shift
done

if [ "$step_given" -eq 0 ]; then
  do_zim=1
  do_rag=1
  do_perms=1
fi

SRC=${SRC:-/Volumes/Data/ZIM}
DEST=${DEST:-ktemata@ktemata-wifi:/srv/kiwix/zim/}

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

if [ "$do_zim" -eq 1 ]; then
  echo "==> syncing ZIMs"
  # ZIMs only. Everything else, including *_rag_index directories, is excluded
  # and therefore protected from --delete; the indexes are installed below.
  rsync -ahzP --stats --delete \
    --include='*.zim' \
    --exclude='*' \
    "$SRC/" "$DEST"
fi

if [ "$do_rag" -eq 1 ]; then
  echo "==> syncing RAG indexes"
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
fi

if [ "$do_perms" -eq 1 ]; then
  echo "==> fixing group ownership"
  # New files arrive as ktemata:ktemata (non-root rsync cannot map source group
  # "staff"); normalise them to the kiwix group the service uses.
  ssh "$RHOST" "chgrp -R kiwix '$ZIM_DIR'"
fi
