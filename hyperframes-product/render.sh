#!/bin/bash
# JSON-driven HyperFrames 5:00 PM Devotional Product Short renderer.
# Usage: ./render.sh [product.json] [output.mp4]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
CFG="${1:-$ROOT/product.json}"
OUT="${2:-$ROOT/output/sample-5pm-product-hyperframes.mp4}"
if [ ! -f "$CFG" ]; then
  echo "Missing product config: $CFG" >&2
  exit 1
fi
START=$(date +%s)
python3 "$ROOT/build_product.py" "$CFG" "$OUT"
END=$(date +%s)
echo "pipeline_seconds=$((END-START))"
ffprobe -v error -show_entries stream=codec_name,codec_type,width,height,pix_fmt,r_frame_rate,sample_rate,channels -show_entries format=duration,size -of default=noprint_wrappers=1 "$OUT"
