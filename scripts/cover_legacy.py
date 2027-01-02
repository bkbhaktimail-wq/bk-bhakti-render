#!/usr/bin/env python3
"""Render legacy 2/5/8 AM Shorts in their original layout with a new deity background."""
from __future__ import annotations

import array
import base64
import concurrent.futures
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import wave
from datetime import date
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps, ImageStat

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cover_design as cd
import cover_replace as cr

W, H = 1080, 1920
ROOT = Path(__file__).resolve().parent.parent
GOLD = (242, 190, 72)
PALETTES = [
    ((16, 20, 30), (70, 82, 104), (214, 226, 245)),
    ((52, 5, 5), (138, 24, 18), (255, 96, 72)),
    ((4, 32, 18), (22, 92, 54), (112, 224, 146)),
    ((40, 30, 2), (116, 86, 12), (255, 222, 70)),
    ((46, 8, 28), (122, 36, 78), (255, 150, 196)),
    ((8, 12, 38), (36, 48, 112), (140, 178, 255)),
    ((52, 20, 0), (150, 72, 8), (255, 160, 50)),
]


def ff(args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


_fonts = {}
def font(size, latin=False):
    key = (int(size), latin)
    if key not in _fonts:
        _fonts[key] = ImageFont.truetype(cd.latin_font_path() if latin else cd.font_path(), int(size))
    return _fonts[key]


def runs(text):
    out = []
    for ch in str(text):
        latin = ord(ch) < 0x0B80 or ord(ch) > 0x0BFF
        if out and out[-1][1] == latin:
            out[-1][0] += ch
        else:
            out.append([ch, latin])
    return out


def tw(text, size):
    return sum(font(size, latin).getlength(part) for part, latin in runs(text))


def draw_text(im, text, y, size=60, color=(255, 244, 220), x=W // 2, maxw=850, left=False):
    d = ImageDraw.Draw(im)
    while size > 24 and tw(text, size) > maxw:
        size -= 2
    xx = x if left else x - tw(text, size) / 2
    for part, latin in runs(text):
        f = font(size, latin)
        d.text((xx, y), part, font=f, fill=color, anchor="lm", stroke_width=2, stroke_fill=(25, 7, 3))
        xx += f.getlength(part)


def wrap(text, size, maxw=830):
    lines = []
    for para in str(text).replace("|", " ").split("\n"):
        cur = ""
        for word in para.split():
            cand = (cur + " " + word).strip()
            if cur and tw(cand, size) > maxw:
                lines.append(cur)
                cur = word
            else:
                cur = cand
        if cur:
            lines.append(cur)
    return lines


def load(url, work, name):
    if not url:
        return None
    if str(url).startswith("file://") or str(url).startswith("/"):
        return Path(str(url)[7:] if str(url).startswith("file://") else str(url))
    return cr.download(str(url), work / name)


def art_image(url, work, name="art"):
    p = load(url, work, name)
    if p is None:
        return None
    try:
        return Image.open(p).convert("RGB")
    except Exception:
        frame = work / (name + ".png")
        ff(["-ss", "0.5", "-i", str(p), "-frames:v", "1", str(frame)])
        return Image.open(frame).convert("RGB")


def portrait(im, art, box, accent=GOLD):
    x0, y0, x1, y1 = [int(v) for v in box]
    pic = ImageOps.fit(art, (x1 - x0, y1 - y0), Image.Resampling.LANCZOS, centering=(0.5, 0.15))
    mask = Image.new("L", pic.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, pic.width - 1, pic.height - 1), radius=22, fill=255)
    sh = Image.new("RGBA", im.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle((x0 - 10, y0 - 10, x1 + 10, y1 + 10), radius=28, fill=(0, 0, 0, 160))
    out = Image.alpha_composite(im.convert("RGBA"), sh.filter(ImageFilter.GaussianBlur(10)))
    out.paste(pic, (x0, y0), mask)
    ImageDraw.Draw(out).rounded_rectangle((x0 - 4, y0 - 4, x1 + 4, y1 + 4), radius=25, outline=accent, width=5)
    return out.convert("RGB")


def palette(job):
    return PALETTES[date.fromisoformat(job["slot_date"]).weekday()]


def base(job, art=None, brightness=0.55):
    slot = job["cover_slot"]
    dark, glow, accent = palette(job)
    if slot == "special_5am":
        dark, glow, accent = (38, 7, 5), (102, 25, 14), GOLD
    elif slot == "lal_kitab_8am":
        dark, glow, accent = (35, 12, 12), (100, 38, 30), GOLD
    if art is not None:
        im = ImageEnhance.Brightness(ImageOps.fit(art, (W, H), centering=(0.5, 0.25))).enhance(brightness)
    else:
        im = Image.new("RGB", (W, H), dark)
        v = Image.new("L", (W, H), 0)
        ImageDraw.Draw(v).ellipse((-150, 200, W + 150, H - 150), fill=170)
        im = Image.composite(Image.new("RGB", (W, H), glow), im, v.filter(ImageFilter.GaussianBlur(150)))
    d = ImageDraw.Draw(im)
    if slot != "lal_kitab_8am":
        d.rounded_rectangle((30, 30, W - 30, H - 30), radius=24, outline=accent, width=4)
        d.rounded_rectangle((43, 43, W - 43, H - 43), radius=18, outline=GOLD, width=2)
        d.rounded_rectangle((80, 210, 270, 262), radius=18, fill=(90, 20, 10), outline=GOLD, width=2)
        draw_text(im, "BK Bhakti", 236, 26, GOLD, x=175, maxw=175)
        series = "தினசரி ராசி பலன்" if slot == "rasi_2am" else "இன்றைய பக்தி சிறப்பு"
        draw_text(im, series, 292, 28, (255, 235, 200), x=80, left=True)
    else:
        ImageDraw.Draw(im).ellipse((40, 35, 158, 153), fill=(255, 249, 232), outline=GOLD, width=3)
        draw_text(im, "BK", 94, 38, (120, 40, 10), x=99, maxw=110)
        ImageDraw.Draw(im).rounded_rectangle((110, 140, 970, 326), radius=80, fill=(145, 25, 24), outline=GOLD, width=6)
        # Draw the circular badge again above the banner, as in the original card.
        ImageDraw.Draw(im).ellipse((40, 35, 158, 153), fill=(255, 249, 232), outline=GOLD, width=3)
        draw_text(im, "BK", 94, 38, (120, 40, 10), x=99, maxw=110)
        draw_text(im, "லால் கிதாப் பரிகாரங்கள்", 235, 78, GOLD, x=550, maxw=790)
    return im


def card(im, lines, top, bottom, accent=GOLD, start=64, maxw=850, grid=False):
    lines = [str(x) for x in lines if str(x).strip()]
    if not lines:
        return im
    size = start
    while True:
        wrapped = []
        for i, line in enumerate(lines):
            wrapped.extend((j, i) for j in wrap(line, size, maxw - 80))
        lh = int(size * 1.43)
        if len(wrapped) * lh <= bottom - top - 45 or size <= 25:
            break
        size -= 2
    ov = Image.new("RGBA", im.size, (0, 0, 0, 0))
    ImageDraw.Draw(ov).rounded_rectangle((70, top, W - 70, bottom), radius=30, fill=(35, 9, 5, 218), outline=accent, width=4)
    out = Image.alpha_composite(im.convert("RGBA"), ov).convert("RGB")
    y = (top + bottom) / 2 - lh * (len(wrapped) - 1) / 2
    for line, i in wrapped:
        col = GOLD if i == 0 else (255, 244, 220)
        draw_text(out, line, y, size, col, maxw=maxw - 80)
        y += lh
    return out


def opening(job, art):
    data = job["legacy"]
    slot = job["cover_slot"]
    _, _, accent = palette(job)
    if slot == "rasi_2am":
        im = portrait(base(job), art, (285, 345, 795, 1035), accent)
        im = card(im, data["text"], 1060, 1575, accent, start=65)
    elif slot == "lal_kitab_8am":
        im = portrait(base(job, art, 0.48), art, (170, 345, 910, 1125), GOLD)
        d = ImageDraw.Draw(im)
        d.rectangle((0, 1130, W, H), fill=(45, 22, 17))
        lines = wrap(" ".join(data["text"]), 82, 980)
        for i, line in enumerate(lines):
            draw_text(im, line, 1195 + i * 110, 82, GOLD, maxw=980)
        draw_text(im, "bkbhakti.com", 1660, 36, (255, 235, 200))
    else:
        im = base(job, art, 0.70)
        lines = data["text"]
        im = card(im, lines, 730, 740 + max(300, len(lines) * 125), GOLD, start=72, maxw=770)
    return im


def scene_plate(job, index, art, bg):
    data = job["legacy"]
    sc = data["scenes"][index]
    slot = job["cover_slot"]
    _, _, accent = palette(job)
    im = base(job, bg or art, 0.58)
    text = sc.get("caption") or sc.get("speech") or ""
    if slot != "rasi_2am" and slot != "special_5am":
        text = text.replace("|", "\n")
    if sc.get("grid") and data.get("rasi_grid"):
        grid = data["rasi_grid"]
        draw_text(im, "ராசி பலன்", 390, 76, GOLD)
        im = card(im, grid, 460, 1550, GOLD, start=39)
        draw_text(im, data.get("rasi_footer") or "பொதுவான வழிகாட்டல் மட்டுமே", 1595, 34, GOLD)
    else:
        im = card(im, [text], 620 if len(text) > 100 else 700, 1250 if len(text) > 100 else 1130,
                  accent if slot == "rasi_2am" else GOLD, start=62)
    draw_text(im, "bkbhakti.com", 1640, 38, (255, 225, 180))
    return im



def stamp_lal_kitab_label(im):
    """BK rule: the 8 AM Lal Kitab cover label is லால் கிதாப் பரிகாரங்கள்."""
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((110, 140, 970, 326), radius=80, fill=(145, 25, 24), outline=GOLD, width=6)
    draw_text(im, "லால் கிதாப் பரிகாரங்கள்", 235, 78, GOLD, x=550, maxw=790)
    return im


def preserve_original(job, original, art):
    """Keep original typography and branding pixels; replace only the repeated illustration."""
    im = original.convert("RGB").resize((W, H), Image.Resampling.LANCZOS)
    slot = job["cover_slot"]
    if slot == "rasi_2am":
        _, _, accent = palette(job)
        # The old medallion occupies the upper band; the text card begins at y=1064.
        left = im.crop((95, 330, 235, 1048)).resize((1, 718), Image.Resampling.BOX)
        right = im.crop((845, 330, 985, 1048)).resize((1, 718), Image.Resampling.BOX)
        fill = Image.blend(left, right, 0.5).resize((790, 718))
        mask = Image.new("L", fill.size, 0)
        ImageDraw.Draw(mask).rectangle((25, 15, 765, 703), fill=255)
        im.paste(fill, (145, 330), mask.filter(ImageFilter.GaussianBlur(12)))
        return portrait(im, art, (285, 345, 795, 1038), accent)
    if slot == "lal_kitab_8am":
        bg = ImageEnhance.Brightness(ImageOps.fit(art, (W, H), centering=(0.5, 0.25))).enhance(0.48)
        mask = Image.new("L", (W, H), 0)
        ImageDraw.Draw(mask).rectangle((0, 337, W, 1128), fill=255)
        im = Image.composite(bg, im, mask)
        im = portrait(im, art, (170, 345, 910, 1120), GOLD)
        return stamp_lal_kitab_label(im)

    # 5 AM: locate the original gold-outlined caption box and retain it exactly.
    px = im.load()
    def is_gold(c):
        r, g, b = c
        return r > 125 and 75 < g < 225 and b < 150 and r > g + 10 and g > b + 15
    rows = []
    for y in range(450, 1570):
        xs = [x for x in range(90, 990, 2) if is_gold(px[x, y])]
        if len(xs) >= 120 and xs[-1] - xs[0] >= 300:
            rows.append((y, xs[0], xs[-1]))
    if len(rows) < 2:
        raise RuntimeError("Could not locate the original 5 AM caption card")
    top, bottom = rows[0][0], rows[-1][0]
    if bottom - top < 150:
        raise RuntimeError("Original 5 AM caption card is incomplete")
    x0 = min(r[1] for r in rows if r[0] <= top + 5 or r[0] >= bottom - 5)
    x1 = max(r[2] for r in rows if r[0] <= top + 5 or r[0] >= bottom - 5)
    bg = ImageEnhance.Brightness(ImageOps.fit(art, (W, H), centering=(0.5, 0.3))).enhance(0.72)
    mask = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(mask)
    d.rectangle((58, 58, W - 59, H - 59), fill=255)
    d.rounded_rectangle((max(0, x0 - 5), top - 5, min(W, x1 + 6), bottom + 6), radius=28, fill=0)
    # Preserve the original badge and light header lettering without carrying over the old background.
    src_px = im.load()
    mp = mask.load()
    for y in range(200, 316):
        for x in range(70, 391):
            r, g, b = src_px[x, y]
            if (75 <= x <= 275 and 205 <= y <= 267) or (y >= 270 and min(r, g, b) > 135) or (y >= 270 and r > 190 and g > 165):
                mp[x, y] = 0
    return Image.composite(bg, im, mask)


def duration(path):
    return float(cr.probe(path)["format"]["duration"])


def ensure_edge_tts():
    """Install edge-tts at runtime when the workflow image does not include it."""
    try:
        import edge_tts  # noqa: F401
        return
    except ImportError:
        pass
    target = Path(tempfile.mkdtemp(prefix="edge-tts-"))
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--target", str(target), "edge-tts"], check=True)
    if str(target) not in sys.path:
        sys.path.insert(0, str(target))
    import importlib
    importlib.invalidate_caches()
    try:
        import edge_tts  # noqa: F401
    except ImportError as e:
        raise RuntimeError("PREFLIGHT: edge_tts is not installed and runtime install failed: " + str(e))


def tts_audio(job, work):
    # Cover replacements must never synthesize narration.
    if str(job.get("replace_mode") or "") == "legacy_am" or job.get("kind") == "cover_replace":
        raise RuntimeError("PREFLIGHT: legacy replacement refused to generate narration; original audio is required")
    ensure_edge_tts()
    edge = shutil.which("edge-tts")
    cmd = [edge] if edge else None
    if not cmd:
        target = Path(tempfile.mkdtemp(prefix="edge-tts-"))
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--target", str(target), "edge-tts"], check=True)
        cmd = [sys.executable, "-c", "import sys,runpy;sys.path.insert(0,sys.argv.pop(1));runpy.run_module('edge_tts',run_name='__main__')", str(target)]
    data = job["legacy"]
    scenes = data["scenes"]

    def one(i):
        sc = scenes[i]
        text = str(sc.get("speech") or "").strip()
        if not text:
            return i, None
        text = text.replace("bkbhakti.com", "பி கே பக்தி டாட் காம்").replace("BK Bhakti", "பி கே பக்தி")
        tp = work / f"speech-{i:02d}.txt"
        mp = work / f"speech-{i:02d}.mp3"
        wp = work / f"speech-{i:02d}.wav"
        tp.write_text(text, encoding="utf-8")
        last = None
        for _ in range(3):
            try:
                subprocess.run(cmd + ["--voice", data.get("voice") or "ta-IN-ValluvarNeural", "--rate=+15%",
                                      "--file", str(tp), "--write-media", str(mp)], check=True, timeout=120)
                ff(["-i", str(mp), "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(wp)])
                return i, wp
            except Exception as e:
                last = e
        raise RuntimeError(f"Narration failed for scene {i + 1}: {last}")

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        parts = dict(ex.map(one, range(len(scenes))))

    # Fit each original narration segment into its original timing without dropping words.
    rate = 24000
    tracks = []
    for i, sc in enumerate(scenes):
        p = parts.get(i)
        available = max(0.3, float(sc["end"]) - float(sc["start"]))
        if p is None:
            tracks.append(0.0)
            continue
        actual = duration(p)
        tracks.append(actual / available)
    # If any segment needs substantial speeding, rebuild timing for the whole Short while keeping it under 60 s.
    raw_lengths = [duration(parts[i]) if parts.get(i) else 0.0 for i in range(len(scenes))]
    if max(tracks or [0]) > 1.18:
        total_raw = sum(raw_lengths)
        if total_raw > 112:
            raise RuntimeError("Original script narration cannot fit into a Short")
        gaps = 0.12 * len(scenes)
        target = 59.0 - gaps
        speed = max(1.0, total_raw / target)
        cursor = 0.1
        for i, sc in enumerate(scenes):
            length = raw_lengths[i] / speed if raw_lengths[i] else max(0.5, float(sc["end"]) - float(sc["start"]))
            sc["start"] = round(cursor, 3)
            sc["end"] = round(cursor + length, 3)
            cursor += length + 0.12
        data["duration"] = min(59.5, max(cursor, float(data["duration"]) if cursor <= data["duration"] else cursor))
    pcm = bytearray(int(float(data["duration"]) * rate) * 2)
    for i, sc in enumerate(scenes):
        p = parts.get(i)
        if not p:
            continue
        available = max(0.2, float(sc["end"]) - float(sc["start"]))
        actual = duration(p)
        if actual > available + 0.02:
            speed = actual / max(0.15, available - 0.01)
            fitted = work / f"fit-{i:02d}.wav"
            filters = []
            while speed > 2.0:
                filters.append("atempo=2.0")
                speed /= 2.0
            filters.append(f"atempo={speed:.5f}")
            ff(["-i", str(p), "-af", ",".join(filters), "-ac", "1", "-ar", str(rate), "-c:a", "pcm_s16le", str(fitted)])
            p = fitted
        with wave.open(str(p), "rb") as w:
            b = w.readframes(w.getnframes())
        off = int(float(sc["start"]) * rate) * 2
        end = min(len(pcm), off + len(b))
        pcm[off:end] = b[:end - off]
    out = work / "narration.wav"
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out


def preflight_legacy(job, work):
    """Fail fast before rendering when a required module or original asset is missing."""
    missing = []
    for mod in ("PIL",):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            missing.append(tool)
    if missing:
        raise RuntimeError("PREFLIGHT: missing required module or tool: " + ", ".join(missing))
    if not job.get("legacy"):
        raise RuntimeError("PREFLIGHT: legacy script/text payload is missing")
    if not job.get("cover_art"):
        raise RuntimeError("PREFLIGHT: planned deity or topic background is missing")
    if not job.get("source_url") and not job.get("audio_url"):
        raise RuntimeError("PREFLIGHT: original video and original audio are both missing; narration will not be generated")
    if job.get("audio_url") and not job.get("source_url"):
        audio = load(job["audio_url"], work, "preflight-audio")
        if audio is None or not Path(audio).exists() or Path(audio).stat().st_size < 1000:
            raise RuntimeError("PREFLIGHT: original audio asset could not be downloaded")
        info = cr.probe(audio)
        if not any(s.get("codec_type") == "audio" for s in info.get("streams", [])):
            raise RuntimeError("PREFLIGHT: original audio asset has no audio stream")


def run_legacy(job_path: Path):
    job = json.loads(job_path.read_text(encoding="utf-8"))
    out_dir = ROOT / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = job_path.stem
    work = out_dir / (stem + "-work")
    work.mkdir(parents=True, exist_ok=True)
    preflight_legacy(job, work)
    data = job["legacy"]
    art = art_image(job.get("cover_art"), work)
    if art is None:
        raise RuntimeError("Legacy replacement requires the planned deity or topic background")
    dest = out_dir / (stem + ".mp4")
    thumb = out_dir / (stem + "-thumb.png")
    src = None
    if job.get("source_url"):
        try:
            src = cr.source_video(str(job["source_url"]), work)
        except Exception as e:
            print(f"Original video unavailable; using the slot's saved script: {e}", flush=True)

    if src:
        frame = work / "original-opening.png"
        ff(["-ss", "0.8", "-i", str(src), "-frames:v", "1", str(frame)])
        cover = preserve_original(job, Image.open(frame), art)
        cover.save(thumb)
        cut = float(data["opening_end"])
        # Preserve the original audio and every later scene.
        fade = 0.18
        filt = (
            f"[0:v]scale={W}:{H},setsar=1,fps=30[main];"
            f"[1:v]scale={W}:{H},setsar=1,fps=30,format=rgba,fade=t=out:st={max(0,cut-fade):.3f}:d={fade}:alpha=1[c];"
            f"[main][c]overlay=0:0:eof_action=pass:enable='lt(t,{cut:.3f})',format=yuv420p[v]"
        )
        # The first frame must show the cover even if the source starts black.
        ff(["-i", str(src), "-loop", "1", "-framerate", "30", "-i", str(thumb),
            "-filter_complex", filt, "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "20", "-c:a", "copy", "-movflags", "+faststart", "-t", f"{duration(src):.3f}", str(dest)])
        audio_source = "original_video"
    else:
        if job.get("audio_url"):
            audio = load(job["audio_url"], work, "original-audio")
            audio_source = "original_audio"
        else:
            raise RuntimeError("PREFLIGHT: original audio missing; legacy replacement will not generate narration")
        cover = opening(job, art)
        cover.save(thumb)
        scenes = data["scenes"]
        clips = job.get("scene_clips") or []
        backgrounds = []
        for i, u in enumerate(clips):
            try:
                backgrounds.append(art_image(u, work, f"scene-{i}"))
            except Exception as e:
                print(f"Scene background unavailable: {e}", flush=True)
        total = float(data["duration"])
        segments = []
        for i, sc in enumerate(scenes):
            start = 0.0 if i == 0 else float(sc["start"])
            end = float(scenes[i + 1]["start"]) if i + 1 < len(scenes) else total
            length = end - start
            if length <= 0:
                raise RuntimeError("Invalid scene timing")
            pp = work / f"plate-{i:02d}.jpg"
            bg = backgrounds[(i - 1) % len(backgrounds)] if i and backgrounds else None
            (cover if i == 0 else scene_plate(job, i, art, bg)).save(pp, quality=93)
            seg = work / f"seg-{i:02d}.mp4"
            frames = max(1, round(length * 30))
            # Continuous gentle camera movement; first frame remains the cover.
            if i == 0:
                vf = "scale=1080:1920,setsar=1,fps=30,format=yuv420p"
            else:
                vf = f"scale=1188:2112,zoompan=z='1+0.035*on/{frames}':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d={frames}:s=1080x1920:fps=30,setsar=1,format=yuv420p"
            if i == 0:
                ff(["-loop", "1", "-framerate", "30", "-i", str(pp), "-vf", vf, "-t", f"{length:.3f}",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-an", str(seg)])
            else:
                ff(["-i", str(pp), "-vf", vf, "-frames:v", str(frames),
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-an", str(seg)])
            segments.append(seg)
        listing = work / "segments.txt"
        listing.write_text("".join(f"file '{p.resolve()}'\n" for p in segments), encoding="utf-8")
        ff(["-f", "concat", "-safe", "0", "-i", str(listing), "-i", str(audio), "-map", "0:v", "-map", "1:a",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-af", "apad", "-t", f"{total:.3f}",
            "-movflags", "+faststart", str(dest)])

    actual = work / "actual-opening.png"
    ff(["-ss", "0.8", "-i", str(dest), "-frames:v", "1", str(actual)])
    actual_im = Image.open(actual).convert("RGB")
    actual_im.save(thumb, "PNG")
    meta = {"cover_version": "am-legacy", "slot": job["cover_slot"], "art": job["cover_art"],
            "deity": job.get("cover_deity"), "badge": True, "dhash": cd.dhash(actual_im), "phash": cd.phash(actual_im)}
    dur = duration(dest)
    info = cr.probe(dest)
    has_audio = any(s.get("codec_type") == "audio" for s in info["streams"])
    qc = {"ok": 0 < dur <= 60.05 and has_audio, "duration": dur, "width": W, "height": H, "format": "short",
          "cover_replace": {"mode": "legacy_am", "slot": job["cover_slot"], "date": job["slot_date"],
                            "variant": int(job.get("cover_variant") or 1), "source_url": job.get("source_url")},
          "opening_thumbnail": {"enabled": True}, "cover": meta, "audio_source": audio_source}
    (out_dir / (stem + ".qc.json")).write_text(json.dumps(qc, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / (stem + ".thumbnail.qc.json")).write_text(json.dumps({
        "file": thumb.name, "mime": "image/png", "text": data["text"],
        "base64": base64.b64encode(thumb.read_bytes()).decode("ascii"), "cover": meta
    }, ensure_ascii=False), encoding="utf-8")
    if not qc["ok"]:
        raise RuntimeError("Legacy replacement failed duration or audio check")
    print(json.dumps({"ok": True, "duration": dur, "audio_source": audio_source}), flush=True)
