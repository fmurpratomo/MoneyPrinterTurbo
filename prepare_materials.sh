#!/usr/bin/env bash
# Transcode iPhone / HEVC / Dolby-Vision clips into clean H.264 MP4 that MoviePy can read.
# Usage:
#   ./prepare_materials.sh "/path/to/source/folder"   -> writes cleaned .mp4 into <folder>/prepared/
#   ./prepare_materials.sh --inplace ./storage/local_videos  -> overwrites unreadable videos in place
set -euo pipefail

INPLACE=0
if [ "${1:-}" = "--inplace" ]; then INPLACE=1; shift; fi
SRC_DIR="${1:?Usage: prepare_materials.sh [--inplace] <folder>}"

transcode() { # $1=input  $2=output
  ffmpeg -nostdin -y -loglevel error -i "$1" -map 0:v:0 -map 0:a:0? \
    -vf "scale='min(1920,iw)':'min(1920,ih)':force_original_aspect_ratio=decrease:flags=lanczos,format=yuv420p" \
    -c:v h264_videotoolbox -b:v 8M -c:a aac -b:a 128k -movflags +faststart "$2"
}

if [ "$INPLACE" -eq 1 ]; then
  find "$SRC_DIR" -maxdepth 1 -type f \( -iname '*.mov' -o -iname '*.mp4' -o -iname '*.mkv' -o -iname '*.avi' \) | while read -r f; do
    if ffprobe -v error -select_streams v:0 -show_entries stream=codec_name -of csv=p=0 "$f" 2>/dev/null | grep -qiE 'hevc|h265'; then
      echo "Cleaning (in place): $f"
      tmp="${f%.*}.__clean.mp4"
      transcode "$f" "$tmp" && mv -f "$tmp" "$f"
    else
      echo "OK (skipping):       $f"
    fi
  done
else
  OUT_DIR="$SRC_DIR/prepared"; mkdir -p "$OUT_DIR"
  find "$SRC_DIR" -maxdepth 1 -type f \( -iname '*.mov' -o -iname '*.mp4' -o -iname '*.mkv' -o -iname '*.avi' \) | while read -r f; do
    base="$(basename "${f%.*}")"
    out="$OUT_DIR/${base}.mp4"
    echo "Preparing: $f -> $out"
    transcode "$f" "$out"
  done
  echo "Done. Upload the files from: $OUT_DIR"
fi
