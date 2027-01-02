#!/usr/bin/env python3
"""Replace only the opening cover of an already rendered Short.

Used to fix scheduled Shorts whose cover or opening frame repeats an earlier one,
without changing the narration, scenes, or (for product Shorts) the product.

Job fields:
  kind: "cover_replace"
  source_url: public URL of the existing render zip (or mp4)
  cover_slot, slot_date, cover_art, cover_v2, title, thumbnail_problem, cover_hook
  replace_mode: "hub_opening" (first ~0.37 s prepended cover),
                "product_cover" (logo-card opening scene, until ~3.4 s),
                "legacy_hook" (legacy designed opening card; handled by legacy fields)
"""
from __future__ import annotations

import base64
import json
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import render_video as rv  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent


def download(url: str, dest: Path) -> Path:
    req = urllib.request.Request(url, headers={"User-Agent": "bhakti-hub-renderer"})
    with urllib.request.urlopen(req, timeout=300) as response, dest.open("wb") as out:
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
    return dest


def source_video(url: str, work: Path) -> Path:
    if url.startswith("file://") or url.startswith("/"):
        import shutil
        local = Path(url[7:] if url.startswith("file://") else url)
        raw = work / ("source.zip" if local.suffix.lower() == ".zip" else "source.mp4")
        shutil.copyfile(local, raw)
    else:
        raw = download(url, work / ("source.zip" if url.lower().split("?")[0].endswith(".zip") else "source.mp4"))
    if zipfile.is_zipfile(raw):
        with zipfile.ZipFile(raw) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".mp4")]
            if not names:
                raise rv.RenderError("source zip has no mp4")
            name = max(names, key=lambda n: z.getinfo(n).file_size)
            z.extract(name, work / "src")
            return work / "src" / name
    return raw


def probe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,r_frame_rate:format=duration", "-of", "json", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    return json.loads(out)



def _bright_card(im) -> tuple[int, int, int, int]:
    """Bounding box of the large light product card, ignoring the small top badge."""
    w, h = im.size
    px = im.load()
    rows = []
    for y in range(int(h * 0.08), int(h * 0.75), 3):
        count = sum(1 for x in range(0, w, 3) if min(px[x, y]) > 190)
        rows.append((y, count))
    good = [y for y, c in rows if c > (w / 3) / 4]
    if not good:
        return (0, int(h * 0.1), w, int(h * 0.7))
    y0, y1 = min(good), max(good)
    cols = []
    for x in range(0, w, 3):
        count = sum(1 for y in range(y0, y1, 3) if min(px[x, y]) > 190)
        if count > ((y1 - y0) / 3) * 0.5:
            cols.append(x)
    x0, x1 = (min(cols), max(cols)) if cols else (0, w)
    pad = 6
    return (max(0, x0 + pad), max(0, y0 + pad), min(w, x1 - pad), min(h, y1 - pad))

def run_replace(job_path: Path) -> None:
    job = json.loads(job_path.read_text(encoding="utf-8"))
    if job.get("replace_mode") == "legacy_am":
        from cover_legacy import run_legacy
        run_legacy(job_path)
        return
    out_dir = REPO_ROOT / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = job_path.stem
    work = out_dir / (stem + "-work")
    work.mkdir(parents=True, exist_ok=True)
    src = source_video(str(job["source_url"]), work)
    info = probe(src)
    vstream = next(s for s in info["streams"] if s.get("codec_type") == "video")
    width, height = int(vstream["width"]), int(vstream["height"])
    duration = float(info["format"]["duration"])

    thumb = out_dir / (stem + "-thumb.png")
    mode = str(job.get("replace_mode") or "hub_opening")
    if mode == "product_cover" and not job.get("cover_art"):
        # Keep the same product: take the product picture from the Short's own hero scene.
        from PIL import Image
        hero_t = float(job.get("product_frame_seconds") or 6.0)
        hero = work / "hero.png"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{hero_t:.2f}", "-i", str(src), "-frames:v", "1", str(hero)], check=True)
        im = Image.open(hero).convert("RGB")
        box = _bright_card(im)
        art = work / "product-art.jpg"
        im.crop(box).save(art, quality=92)
        job = {**job, "cover_art": str(art), "cover_v2": True}
    thumb_info = rv.render_thumbnail(job, src, width, height, thumb)
    dest = out_dir / (stem + ".mp4")

    if mode == "product_cover":
        # The product logo card is the opening scene (about 0 to 3.4 s, fading out by ~3.75 s).
        # Paint the new cover over it and fade it out at the same moment, keeping audio untouched.
        hold_until = float(job.get("cover_hold_until") or 3.40)
        fade = 0.34
        filt = (
            f"[1:v]scale={width}:{height},format=rgba,fade=t=out:st={hold_until:.3f}:d={fade:.3f}:alpha=1[cov];"
            f"[0:v][cov]overlay=0:0:eof_action=pass:enable='lt(t,{hold_until + fade:.3f})',format=yuv420p[v]"
        )
        subprocess.run([
            "ffmpeg", "-v", "error", "-y", "-i", str(src), "-loop", "1", "-framerate", "30", "-i", str(thumb),
            "-filter_complex", filt, "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
            "-c:a", "copy", "-movflags", "+faststart", "-t", f"{duration:.3f}", str(dest),
        ], check=True)
    else:
        # Hub Shorts open with the prepended cover (~0.37 s). Replace exactly those frames.
        cover_seconds = float(job.get("opening_cover_seconds") or rv.OPENING_COVER_SECONDS)
        filt = (
            f"[1:v]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1,fps=30,"
            f"trim=duration={cover_seconds:.4f},setpts=PTS-STARTPTS[cov];"
            f"[0:v]trim=start={cover_seconds:.4f},setpts=PTS-STARTPTS,fps=30[main];"
            f"[cov][main]concat=n=2:v=1:a=0,format=yuv420p[v]"
        )
        subprocess.run([
            "ffmpeg", "-v", "error", "-y", "-i", str(src), "-loop", "1", "-framerate", "30", "-i", str(thumb),
            "-filter_complex", filt, "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
            "-c:a", "copy", "-movflags", "+faststart", str(dest),
        ], check=True)

    new_info = probe(dest)
    new_duration = float(new_info["format"]["duration"])
    cover_meta = thumb_info.get("cover") or {}
    qc = {
        "ok": abs(new_duration - duration) < 0.15 and new_duration <= 60.05,
        "file": str(dest),
        "duration": new_duration,
        "source_duration": duration,
        "width": width,
        "height": height,
        "format": "short",
        "cover_replace": {"variant": int(job.get("cover_variant") or 1), "mode": mode, "source_url": job.get("source_url"), "slot": job.get("cover_slot"), "date": job.get("slot_date")},
        "opening_thumbnail": {"enabled": True},
        "cover": cover_meta,
    }
    (out_dir / (stem + ".qc.json")).write_text(json.dumps(qc, ensure_ascii=False, indent=2), encoding="utf-8")
    thumb_qc = {
        "file": thumb.name,
        "mime": "image/png",
        "text": thumb_info.get("text") or [],
        "base64": base64.b64encode(thumb.read_bytes()).decode("ascii"),
        "cover": cover_meta,
    }
    (out_dir / (stem + ".thumbnail.qc.json")).write_text(json.dumps(thumb_qc, ensure_ascii=False), encoding="utf-8")
    if mode == "product_cover":
        (out_dir / (stem + ".meta.json")).write_text(json.dumps({"cover": cover_meta, "opening_thumbnail": {"enabled": True}, "productId": job.get("product_id")}, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: qc[k] for k in ("ok", "duration", "source_duration", "cover_replace")}, ensure_ascii=False), flush=True)
    if not qc["ok"]:
        raise rv.RenderError("cover replacement changed duration or exceeded 60 s")
