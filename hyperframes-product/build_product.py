#!/usr/bin/env python3
"""Build a 5:00 PM BK Bhakti Devotional Product Short from product.json using HyperFrames.

Usage:
  python3 build_product.py product.json output.mp4

Outputs:
  - <output.mp4>        (1080x1920, 30fps, H.264 yuv420p, AAC 48kHz stereo, 25-38s)
  - <stem>-thumb.jpg    (1080x1920 JPEG cover frame at 0.15s, <2 MB, for YouTube upload)
  - <stem>.meta.json    (ffprobe metadata, timeline, product info)
"""
import html
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TEMPLATE = ROOT / "template"
WORK = ROOT / "work"


def run(cmd, **kw):
    subprocess.check_call(cmd, **kw)


def probe_duration(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        text=True,
    ).strip()
    return float(out)


def silence_bounds(path):
    p = subprocess.run(
        ["ffmpeg", "-i", str(path), "-af", "silencedetect=noise=-35dB:d=0.12", "-f", "null", "-"],
        capture_output=True,
        text=True,
    )
    starts, ends = [], []
    for line in p.stderr.splitlines():
        if "silence_start:" in line:
            starts.append(float(line.split("silence_start:")[1].split()[0]))
        if "silence_end:" in line:
            ends.append(float(line.split("silence_end:")[1].split("|")[0].strip()))
    dur = probe_duration(path)
    lead = 0.0
    if starts and starts[0] <= 0.02 and ends:
        lead = max(0.0, ends[0] - 0.04)
    tail = dur
    if starts and starts[-1] > dur - 0.45:
        tail = min(dur, starts[-1] + 0.06)
    if tail <= lead + 0.2:
        lead, tail = 0.0, dur
    return lead, tail


def strip_prices(text):
    t = re.sub(r"(?:₹|Rs\.?|INR)\s*\d[\d,]*(?:\.\d+)?", "", str(text or ""), flags=re.I)
    return " ".join(t.split())


def speak_text(text):
    t = strip_prices(text).replace("\n", " ")
    # Never speak hashtags in narration
    t = re.sub(r"#\S+", "", t)
    for a, b in (
        ("BK Bhakti", "பி கே பக்தி"),
        ("B.K. Bhakti", "பி கே பக்தி"),
        ("பி.கே. பக்தி", "பி கே பக்தி"),
        ("பி.கே.", "பி கே"),
        ("bkbhakti.com", "பி கே பக்தி டாட் காம்"),
    ):
        t = t.replace(a, b)
    t = t.replace("!", " ").replace("！", " ")
    return " ".join(t.split())


def safe_html(text, allow_br=True):
    if text is None:
        return ""
    raw = strip_prices(str(text))
    if allow_br:
        parts = raw.split("<br/>")
        return "<br/>".join(html.escape(p, quote=True) for p in parts)
    return html.escape(raw, quote=True)


def resolve_image(src, dest, crop_top_px=0, crop_watermark=False):
    src = str(src)
    tmp = None
    if src.startswith("http://") or src.startswith("https://"):
        tmp = dest.with_suffix(".download")
        req = urllib.request.Request(src, headers={"User-Agent": "BK-Bhakti-HyperFrames/1.0"})
        with urllib.request.urlopen(req, timeout=30) as resp, open(tmp, "wb") as out:
            shutil.copyfileobj(resp, out)
        src_path = tmp
    else:
        p = Path(src)
        if not p.is_absolute():
            p = (ROOT / p).resolve()
        if not p.exists():
            raise SystemExit(f"product image not found: {src}")
        src_path = p

    vf = []
    if crop_top_px and int(crop_top_px) > 0:
        px = int(crop_top_px)
        vf.append(f"crop=iw:ih-{px}:0:{px}")
    elif crop_watermark:
        vf.append("crop=iw:trunc(ih*0.92):0:trunc(ih*0.08)")

    cmd = ["ffmpeg", "-y", "-i", str(src_path)]
    if vf:
        cmd += ["-vf", ",".join(vf)]
    cmd += ["-frames:v", "1", "-q:v", "2", str(dest)]
    run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if tmp is not None:
        try:
            tmp.unlink()
        except OSError:
            pass


def find_hf():
    env_bin = os.environ.get("HYPERFRAMES_BIN")
    if env_bin and Path(env_bin).exists():
        return [env_bin]
    candidates = [
        ROOT / "node_modules" / ".bin" / "hyperframes",
        ROOT.parent / "node_modules" / ".bin" / "hyperframes",
        ROOT.parent.parent / "hyperframes-rasi-demo" / "tools" / "node_modules" / ".bin" / "hyperframes",
    ]
    for c in candidates:
        if c.exists():
            return [str(c)]
    which = shutil.which("hyperframes")
    if which:
        return [which]
    return ["npx", "--yes", "hyperframes@0.10.81"]


def main():
    if len(sys.argv) != 3:
        raise SystemExit("Usage: build_product.py product.json output.mp4")
    cfg_path = Path(sys.argv[1]).resolve()
    out_mp4 = Path(sys.argv[2]).resolve()
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))

    benefits = cfg.get("benefits") or []
    if not (3 <= len(benefits) <= 4):
        raise SystemExit("product.json needs 3 or 4 Tamil benefits")
    narration = cfg.get("narration") or {}
    spoken_benefits = narration.get("benefits") or benefits
    if len(spoken_benefits) != len(benefits):
        raise SystemExit("narration.benefits must match the number of on-screen benefits")
    for key in ("intro", "hero", "cta"):
        if not narration.get(key):
            raise SystemExit(f"narration.{key} is required")

    if WORK.exists():
        shutil.rmtree(WORK)
    shutil.copytree(TEMPLATE, WORK)
    (WORK / "assets" / "audio").mkdir(parents=True, exist_ok=True)
    (WORK / "index.template.html").unlink(missing_ok=True)

    resolve_image(
        cfg["productImage"],
        WORK / "assets" / "product.jpg",
        crop_top_px=cfg.get("crop_top_px", cfg.get("cropTopPx", 0)),
        crop_watermark=bool(cfg.get("crop_watermark", cfg.get("cropWatermark", False))),
    )

    voice = cfg.get("voice", "ta-IN-ValluvarNeural")
    rate = cfg.get("rate", "+16%")
    segments = [("intro", narration["intro"]), ("hero", narration["hero"])]
    for i, line in enumerate(spoken_benefits, 1):
        segments.append((f"b{i}", line))
    segments.append(("cta", narration["cta"]))

    audio_dir = WORK / "assets" / "audio"
    trimmed = []
    for sid, text in segments:
        mp3 = audio_dir / f"{sid}.mp3"
        run([
            "edge-tts",
            "--voice", voice,
            "--rate", rate,
            "--text", speak_text(text),
            "--write-media", str(mp3),
        ])
        lead, tail = silence_bounds(mp3)
        wav = audio_dir / f"{sid}.wav"
        run([
            "ffmpeg", "-y", "-i", str(mp3), "-ss", f"{lead:.3f}", "-to", f"{tail:.3f}",
            "-ar", "48000", "-ac", "1", str(wav),
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        trimmed.append((sid, wav, probe_duration(wav)))

    def silence(path, dur):
        run([
            "ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
            "-t", f"{dur:.3f}", str(path),
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def assemble(lead_in, gap, tail_hold):
        pieces = []
        timeline = []
        sil = audio_dir / "sil_lead.wav"
        silence(sil, lead_in)
        pieces.append(sil)
        t = lead_in
        for i, (sid, wav, speech) in enumerate(trimmed):
            timeline.append({"id": sid, "start": round(t, 3), "end": round(t + speech, 3), "speech": round(speech, 3)})
            pieces.append(wav)
            t += speech
            if i < len(trimmed) - 1:
                g = audio_dir / f"sil_gap_{i}.wav"
                silence(g, gap)
                pieces.append(g)
                t += gap
        tail = audio_dir / "sil_tail.wav"
        silence(tail, tail_hold)
        pieces.append(tail)
        t += tail_hold
        lst = audio_dir / "concat.txt"
        lst.write_text("".join(f"file '{p}'\n" for p in pieces), encoding="utf-8")
        voice_wav = audio_dir / "voice.wav"
        run([
            "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
            "-ar", "48000", "-ac", "2", str(voice_wav),
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return timeline, probe_duration(voice_wav)

    lead_in, gap, tail_hold = 0.40, 0.52, 1.80
    timeline, total = assemble(lead_in, gap, tail_hold)
    guard = 0
    while total < 25.2 and guard < 12:
        tail_hold += 0.4
        timeline, total = assemble(lead_in, gap, tail_hold)
        guard += 1
    while total > 37.6 and gap > 0.18 and guard < 24:
        gap = max(0.18, gap - 0.08)
        tail_hold = max(0.45, tail_hold - 0.2)
        timeline, total = assemble(lead_in, gap, tail_hold)
        guard += 1
    if total < 25 or total > 45:
        raise SystemExit(f"duration {total:.2f}s is outside safe range")

    by_id = {s["id"]: s for s in timeline}
    total_s = round(total, 3)
    cover_out = max(0.80, by_id["hero"]["start"] - 0.38)
    product_in = max(0.70, by_id["hero"]["start"] - 0.34)

    benefit_html = []
    pops = []
    for i, text in enumerate(benefits, 1):
        benefit_html.append(
            f'<div class="benefit" id="b{i}"><div class="num">{i}</div><div class="txt">{safe_html(text, False)}</div></div>'
        )
        pops.append(f'      popBenefit("#b{i}", T.b{i});')

    is_partner = cfg.get("is_partner", cfg.get("partnerProduct", cfg.get("disclosure", False)))
    show_disc = bool(cfg.get("disclosure", is_partner))
    disc = safe_html(cfg.get("disclosureText") or "குறிப்பு: இணைப்பு மூலம் வாங்கினால்<br/>BK Bhakti-க்கு சிறிய கமிஷன் கிடைக்கலாம்")
    disc_style = "" if show_disc else ' style="display:none"'

    tpl = (TEMPLATE / "index.template.html").read_text(encoding="utf-8")
    tpl = tpl.replace('data-duration="26.616"', f'data-duration="{total_s}"')
    tpl = tpl.replace("BK BHAKTI · 5 PM", safe_html(cfg.get("coverKicker") or "BK BHAKTI · 5 PM", False))
    tpl = tpl.replace("இன்றைய<br/>பக்திப் பொருள்", safe_html(cfg.get("tamilHook") or "இன்றைய<br/>பக்திப் பொருள்"))
    tpl = tpl.replace(
        '<div class="cover-sub">பித்தளை தீபலட்சுமி விளக்கு</div>',
        f'<div class="cover-sub">{safe_html(cfg.get("coverSubtitle") or cfg["productTitle"])}</div>',
    )
    tpl = tpl.replace('src="assets/deeplakshmi.jpg"', 'src="assets/product.jpg"')
    tpl = tpl.replace('alt="12 inch brass Deeplakshmi lamp"', f'alt="{safe_html(cfg.get("productImageAlt") or cfg["productTitle"], False)}"')
    tpl = tpl.replace("விளக்குகள் &amp; தீபங்கள்", safe_html(cfg["categoryPill"], False))
    tpl = tpl.replace(
        '<div class="pname" id="pname">பித்தளை தீபலட்சுமி விளக்கு</div>',
        f'<div class="pname" id="pname">{safe_html(cfg["productTitle"], False)}</div>',
    )
    old_benefits = """        <div class="benefits">
          <div class="benefit" id="b1"><div class="num">1</div><div class="txt">கையில் தீபம் ஏந்திய லட்சுமி</div></div>
          <div class="benefit" id="b2"><div class="num">2</div><div class="txt">தினசரி பூஜைத் தீபம் ஏற்ற உகந்தது</div></div>
          <div class="benefit" id="b3"><div class="num">3</div><div class="txt">பூஜை அறை அலங்காரம், பரிசுக்கு ஏற்றது</div></div>
          <div class="benefit" id="b4"><div class="num">4</div><div class="txt">வாசலில் வரவேற்கும் விளக்கு</div></div>
        </div>"""
    if old_benefits not in tpl:
        raise SystemExit("template benefit block not found")
    tpl = tpl.replace(old_benefits, '        <div class="benefits">\n          ' + "\n          ".join(benefit_html) + "\n        </div>")
    tpl = tpl.replace(
        '<div class="disclosure" id="disc">குறிப்பு: இணைப்பு மூலம் வாங்கினால் BK Bhakti-க்கு சிறிய கமிஷன் கிடைக்கலாம்</div>',
        f'<div class="disclosure" id="disc"{disc_style}>{disc}</div>',
    )
    tpl = tpl.replace(
        '<div class="end-disc">குறிப்பு: இணைப்பு மூலம் வாங்கினால் BK Bhakti-க்கு சிறிய கமிஷன் கிடைக்கலாம்</div>',
        f'<div class="end-disc"{disc_style}>{disc}</div>',
    )
    tpl = tpl.replace(
        "இந்தப் பொருளும் மேலும் பல<br/>பூஜைப் பொருட்களும் இங்கே",
        safe_html(cfg.get("endLine") or "இந்தப் பொருளும் மேலும் பல<br/>பூஜைப் பொருட்களும் இங்கே"),
    )

    t_lines = ["      const T = {", f"        intro: {by_id['intro']['start']:.3f},", f"        hero: {by_id['hero']['start']:.3f},"]
    for i in range(1, len(benefits) + 1):
        t_lines.append(f"        b{i}: {by_id[f'b{i}']['start']:.3f},")
    t_lines.append(f"        cta: {by_id['cta']['start']:.3f},")
    t_lines.append(f"        end: {total_s:.3f}")
    t_lines.append("      };")
    start = tpl.index("      const T = {")
    end = tpl.index("      };", start) + len("      };")
    tpl = tpl[:start] + "\n".join(t_lines) + tpl[end:]

    tpl = tpl.replace(
        'tl.to("#cover", { opacity: 0, duration: 0.32, ease: "power2.in" }, 3.42);',
        f'tl.to("#cover", {{ opacity: 0, duration: 0.32, ease: "power2.in" }}, {cover_out:.3f});',
    )
    tpl = tpl.replace('tl.set("#product", { opacity: 1 }, 3.46);', f'tl.set("#product", {{ opacity: 1 }}, {product_in:.3f});')
    tpl = tpl.replace("3.50);", f"{product_in + 0.04:.3f});")
    tpl = tpl.replace("3.78);", f"{by_id['hero']['start'] - 0.02:.3f});")
    tpl = tpl.replace("3.62);", f"{product_in + 0.16:.3f});")

    old_pops = """      popBenefit("#b1", T.b1);
      popBenefit("#b2", T.b2);
      popBenefit("#b3", T.b3);
      popBenefit("#b4", T.b4);"""
    if old_pops not in tpl:
        raise SystemExit("template popBenefit block not found")
    tpl = tpl.replace(old_pops, "\n".join(pops))

    halo_span = max(1.6, total_s - by_id["hero"]["start"])
    repeats = max(1, int(halo_span / 3.2) - 1)
    tpl = tpl.replace("repeat: 6", f"repeat: {repeats}")

    (WORK / "index.html").write_text(tpl, encoding="utf-8")

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    cmd = find_hf() + ["render", str(WORK), "--fps", "30", "--quality", "delivery", "--format", "mp4", "-o", str(out_mp4)]
    print("HF:", " ".join(cmd), flush=True)
    run(cmd)

    # cover-v2: the template logo card looks the same on every product Short.
    # Paint a unique product cover (product image + short Tamil hook + BK Bhakti badge)
    # over the whole opening cover scene, so the opening frame viewers see is unique.
    cover_meta = None
    if str(cfg.get("coverV2", cfg.get("cover_v2", "true"))).lower() not in ("false", "0", "no"):
        sys.path.insert(0, str(ROOT.parent / "scripts"))
        from cover_design import render_cover_v2, write_cover_qc, clean_hook
        cover_png = out_mp4.with_name(out_mp4.stem + "-cover.png")
        hook = clean_hook(cfg.get("coverHook") or "")
        if not (2 <= len(hook.split()) <= 5):
            # Never cut a hook down mechanically; the hub plans a complete 2-5 word Tamil hook.
            hook = "இன்றைய பக்திப் பொருள்"
        cover_job_extra = {"cover_hook_planned": bool(cfg.get("coverHook"))}
        cover_job = {
            "id": cfg.get("jobId") or out_mp4.stem,
            "cover_slot": "product_5pm",
            "slot_date": cfg.get("slotDate") or "",
            "cover_hook": hook,
            "cover_variant": int(cfg.get("coverVariant") or 0),
            "cover_date_label": cfg.get("coverDateLabel") or "",
        }
        cover_meta = render_cover_v2(cover_job, WORK / "assets" / "product.jpg", cover_png)
        hold_until = max(0.6, cover_out)
        painted = out_mp4.with_name(out_mp4.stem + ".cover-v2.mp4")
        run([
            "ffmpeg", "-y", "-i", str(out_mp4), "-loop", "1", "-framerate", "30", "-i", str(cover_png),
            "-filter_complex",
            f"[1:v]scale=1080:1920,format=yuva420p,fade=t=out:st={hold_until:.3f}:d=0.32:alpha=1[cv];"
            "[0:v][cv]overlay=0:0:shortest=1:eof_action=pass[v]",
            "-map", "[v]", "-map", "0:a?",
            "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-r", "30",
            "-c:a", "copy", "-movflags", "+faststart", str(painted),
        ])
        painted.replace(out_mp4)
        write_cover_qc(cover_png, cover_meta)

    # Thumbnail is the actual opening frame (0.05s), which is the cover viewers see.
    thumb_jpg = out_mp4.with_name(out_mp4.stem + "-thumb.jpg")
    run([
        "ffmpeg", "-y", "-ss", "0.05", "-i", str(out_mp4),
        "-frames:v", "1", "-q:v", "3", str(thumb_jpg),
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    meta = {
        "productId": cfg.get("productId", ""),
        "productTitle": cfg.get("productTitle", ""),
        "is_partner": bool(is_partner),
        "duration": probe_duration(out_mp4),
        "mp4_bytes": out_mp4.stat().st_size,
        "thumb_bytes": thumb_jpg.stat().st_size,
        "timeline": timeline,
    }
    meta_json = out_mp4.with_name(out_mp4.stem + ".meta.json")
    if cover_meta:
        meta["cover"] = cover_meta
        meta["opening_thumbnail"] = {"enabled": True, "thumbnail": thumb_jpg.name}
    meta_json.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if cover_meta:
        import base64
        out_mp4.with_name(out_mp4.stem + ".thumbnail.qc.json").write_text(json.dumps({
            "file": thumb_jpg.name, "mime": "image/jpeg", "text": [cover_meta["hook"]], "cover": cover_meta,
            "base64": base64.b64encode(thumb_jpg.read_bytes()).decode("ascii"),
        }, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {out_mp4} ({meta['mp4_bytes']} B), {thumb_jpg} ({meta['thumb_bytes']} B), duration={meta['duration']:.3f}s", flush=True)


if __name__ == "__main__":
    main()
