#!/usr/bin/env python3
"""Standalone Lal Kitab thumbnail; render_video.py also creates one automatically."""
from pathlib import Path
from render_video import REPO_ROOT, load_job, render_thumbnail

job = load_job(REPO_ROOT / "jobs" / "lal-kitab-hub-sample.json")
candidates = [
    REPO_ROOT / "samples" / "lal-kitab-hub" / "image-01.jpg",
    REPO_ROOT / "samples" / "lal-kitab-hub" / "image-01.png",
]
src = next(p for p in candidates if p.is_file())
out = REPO_ROOT / "output" / "lal-kitab-hub-sample-thumb.png"
fmt = str(job.get("format") or "short")
width, height = (1920, 1080) if fmt in {"long", "horizontal", "16:9", "1920x1080"} else (1080, 1920)
render_thumbnail(job, src, width, height, out)
print(out)
