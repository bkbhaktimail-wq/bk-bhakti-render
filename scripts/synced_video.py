"""Render narration-synchronized scenes using real video clips."""
from __future__ import annotations

import base64
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


def caption_chunks(text: str) -> list[str]:
    words = text.split()
    if not words:
        return []
    chunks: list[str] = []
    current: list[str] = []
    for word in words:
        candidate = " ".join(current + [word])
        if current and len(candidate) > 38:
            chunks.append(" ".join(current))
            current = [word]
        else:
            current.append(word)
        if word.endswith((".", "?", "!", ",")) and len(" ".join(current)) >= 22:
            chunks.append(" ".join(current))
            current = []
    if current:
        chunks.append(" ".join(current))
    if len(chunks) > 1 and len(chunks[-1]) < 12 and len(chunks[-2]) + len(chunks[-1]) < 65:
        last = chunks.pop()
        chunks[-1] += " " + last
    return chunks


def motion_score(path: Path, duration: float) -> float:
    """Mean absolute difference between sampled grayscale frames."""
    cmd = [
        "ffmpeg", "-v", "error", "-i", str(path), "-t", f"{duration:.3f}",
        "-vf", "fps=3,scale=96:96,format=gray", "-f", "rawvideo", "-"
    ]
    data = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout
    size = 96 * 96
    frames = [data[i:i + size] for i in range(0, len(data) - size + 1, size)]
    if len(frames) < 2:
        return 0.0
    diffs = [
        sum(abs(a - b) for a, b in zip(frames[i - 1], frames[i])) / size
        for i in range(1, len(frames))
    ]
    return round(sum(diffs) / len(diffs), 3)


def render_synced_job(r: Any, job_path: Path, job: dict[str, Any], output_dir: Path | None = None) -> dict[str, Any]:
    job_dir = job_path.parent
    fmt_name = r.normalize_format(str(job.get("format") or "short"))
    fmt = r.FORMATS[fmt_name]
    width, height = int(fmt["width"]), int(fmt["height"])
    fps = r.FPS
    scenes = job.get("scenes") or []
    if not scenes:
        raise r.RenderError("Synchronized job has no scenes.")
    audio = r.resolve_path(str(job["audio"]), job_dir)
    if not audio.is_file():
        raise r.RenderError(f"Audio file not found: {audio}")
    total = r.media_duration(audio)
    require_video = bool(job.get("require_real_video", False))

    previous = 0.0
    for i, scene in enumerate(scenes):
        start, end = float(scene["start"]), float(scene["end"])
        if abs(start - previous) > 0.05 or end <= start:
            raise r.RenderError(f"Scene {i} has a discontinuous or invalid timeline.")
        previous = end
    if abs(previous - total) > 0.25:
        raise r.RenderError(f"Scene timeline ends at {previous:.3f}s but audio is {total:.3f}s.")

    if job.get("output") and output_dir is None:
        output = r.resolve_path(str(job["output"]), job_dir)
    else:
        output = (Path(output_dir) if output_dir else r.DEFAULT_OUTPUT_DIR) / f"{job.get('id', job_path.stem)}.mp4"
    output.parent.mkdir(parents=True, exist_ok=True)

    reports: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="bk-synced-") as tmp:
        td = Path(tmp)
        badge = None
        if job.get("website_badge", True):
            badge = td / "badge.png"
            r.render_website_badge(width, height, badge, short=fmt_name == "short")
        clips: list[Path] = []
        thumbnail_source = None

        for i, scene in enumerate(scenes):
            start_frame = round(float(scene["start"]) * fps)
            end_frame = round((total if i == len(scenes) - 1 else float(scene["end"])) * fps)
            frames = max(1, end_frame - start_frame)
            duration = frames / fps
            dest = td / f"scene-{i:02d}.mp4"
            print(f"Rendering synchronized scene {i + 1}/{len(scenes)}: {start_frame / fps:.2f}-{end_frame / fps:.2f}s", flush=True)

            if scene.get("type") == "website":
                screenshot = None
                if job.get("website_screenshot"):
                    screenshot = r.resolve_media(str(job["website_screenshot"]), job_dir, td, "website")
                r.render_website_outro(width, height, duration, dest, td, screenshot)
                clips.append(dest)
                reports.append({"scene": i, "type": "website", "provider": "bkbhakti.com",
                                "start": start_frame / fps, "end": end_frame / fps,
                                "narration": scene.get("narration", "")})
                continue

            media = None
            kind = ""
            errors: list[str] = []
            video_ref = scene.get("video") or scene.get("videoUrl") or scene.get("video_url")
            candidates = []
            if video_ref:
                candidates.append(("video", str(video_ref)))
            if scene.get("video_fallback"):
                candidates.append(("video", str(scene["video_fallback"])))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            for extra_fallback in job.get("stock_fallbacks") or []:
                if isinstance(extra_fallback, str) and ("video", extra_fallback) not in candidates:
                    candidates.append(("video", extra_fallback))
            if scene.get("image") and not require_video:
                candidates.append(("image", str(scene["image"])))

            score = None
            for attempt, (candidate_kind, ref) in enumerate(candidates):
                try:
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    if ref != video_ref and ref in (job.get("stock_fallbacks") or []) and ref in (job.get("_used_stock_fallbacks") or []):
                        continue
                    downloaded = r.resolve_media(ref, job_dir, td, f"{i}-{attempt}")
                    if candidate_kind == "video":
                        if not r.is_video_file(downloaded):
                            raise r.RenderError("Downloaded media is not a video.")
                        source_duration = r.media_duration(downloaded)
                        if source_duration <= 0:
                            raise r.RenderError("Video has no duration.")
                        score = motion_score(downloaded, min(source_duration, duration))
                        if score < 0.35:
                            raise r.RenderError(f"Video clip has insufficient motion ({score}).")
                    media, kind = downloaded, candidate_kind
                    if ref in (job.get("stock_fallbacks") or []):
                        job.setdefault("_used_stock_fallbacks", []).append(ref)
                        scene["video_provider"] = "Pixabay"
                    break
                except (r.RenderError, OSError, ValueError, subprocess.CalledProcessError) as exc:
                    errors.append(str(exc)[:300])
                    print(f"Scene {i + 1} media failed: {str(exc)[:300]}", file=sys.stderr, flush=True)
            if media is None:
                raise r.RenderError(f"Scene {i} could not be rendered: " + " | ".join(errors))

            inputs: list[str] = []
            filters: list[str] = []
            framing = "fallback image"
            source_size = None
            if kind == "video":
                probe = r.ffprobe_json(media)
                stream = next(s for s in probe["streams"] if s.get("codec_type") == "video")
                sw, sh = int(stream["width"]), int(stream["height"])
                source_size = [sw, sh]
                source_duration = r.media_duration(media)
                offset = max(0.0, float(scene.get("video_offset", 0)))
                available = max(0.1, source_duration - offset)
                factor = duration / available if available < duration else 1.0
                inputs += ["-i", str(media)]
                pre = f"[0:v]trim=start={offset:.3f},setpts=(PTS-STARTPTS)*{factor:.6f},fps={fps}"
                provider = str(scene.get("video_provider") or "")
                # NovAI returns landscape clips with a small label in the bottom-right corner.
                if provider == "NovAI" or scene.get("trim_bottom"):
                    pre += ",crop=iw:trunc(ih*0.92/2)*2:0:0"
                    sh = int(sh * 0.92) // 2 * 2
                focus = min(1.0, max(0.0, float(scene.get("crop_x", 0.5))))

                if height > width and sw / sh > 1.0:
                    # Preserve the action in landscape fallback clips instead of cutting away most of the frame.
                    filters.append(pre + ",split=2[fgsrc][bgsrc]")
                    filters.append(
                        f"[bgsrc]scale={width}:{height}:force_original_aspect_ratio=increase,"
                        f"crop={width}:{height},boxblur=24:2,eq=brightness=-0.12[bg]"
                    )
                    # Preserve the entire landscape action; the blurred background fills the vertical frame.
                    filters.append(
                        f"[fgsrc]scale={width}:-2:flags=lanczos,unsharp=5:5:0.5:5:5:0[fg]"
                    )
                    filters.append("[bg][fg]overlay=0:(H-h)/2,setsar=1,format=rgb24[base0]")
                    framing = "landscape clip, full frame over blurred moving background"
                else:
                    filters.append(
                        pre + f",scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
                        f"crop={width}:{height}:(iw-ow)*{focus:.4f}:(ih-oh)/2,"
                        "unsharp=5:5:0.45:5:5:0,setsar=1,format=rgb24[base0]"
                    )
                    framing = "full-frame cover"
            else:
                normalized = td / f"fallback-{i}.png"
                from PIL import Image, ImageOps
                with Image.open(media) as im:
                    r.cover_resize(ImageOps.exif_transpose(im), width, height).save(normalized)
                inputs += ["-i", str(normalized)]
                filters.append("[0:v]" + r.ken_burns_filter(width, height, duration, {"mode": "zoom-in", "zoom_end": 1.08}) + ",format=rgb24[base0]")

            filters.append(f"[base0]tpad=stop_mode=clone:stop_duration={duration:.3f},trim=duration={duration:.3f},setpts=PTS-STARTPTS[base]")
            current = "base"
            next_index = 1

            text = r.clean_caption(str(scene.get("overlay_text") or scene.get("narration") or ""))
            chunks = caption_chunks(text)
            weights = [max(1, len(c.replace(" ", ""))) for c in chunks]
            weight_total = sum(weights) or 1
            elapsed = 0.0
            for ci, chunk in enumerate(chunks):
                end = duration if ci == len(chunks) - 1 else elapsed + duration * weights[ci] / weight_total
                png = td / f"caption-{i}-{ci}.png"
                r.render_text_overlay(chunk, width, height, png, position="lower")
                inputs += ["-loop", "1", "-framerate", str(fps), "-i", str(png)]
                label = f"cap{ci}"
                filters.append(
                    f"[{current}][{next_index}:v]overlay=0:0:shortest=1:"
                    f"enable='gte(t,{elapsed:.4f})*lt(t,{end:.4f})'[{label}]"
                )
                current = label
                next_index += 1
                elapsed = end

            if badge is not None:
                inputs += ["-loop", "1", "-framerate", str(fps), "-i", str(badge)]
                filters.append(f"[{current}][{next_index}:v]overlay=0:0:shortest=1[badged]")
                current = "badged"
            filters.append(f"[{current}]{r.NORMALIZE},fps={fps}[vout]")
            r.run([
                "ffmpeg", "-y", *inputs, "-filter_complex", ";".join(filters),
                "-map", "[vout]", "-frames:v", str(frames), *r.encode_args(), str(dest)
            ])
            clips.append(dest)
            if thumbnail_source is None:
                thumbnail_source = media
            reports.append({
                "scene": i, "type": kind,
                "provider": scene.get("video_provider") if kind == "video" else "FFmpeg",
                "start": start_frame / fps, "end": end_frame / fps,
                "narration": scene.get("narration", ""),
                "source_size": source_size, "framing": framing,
                "motion_score": score, "fallback_errors": errors
            })

        listing = td / "concat.txt"
        listing.write_text("".join("file '" + p.as_posix() + "'" + chr(10) for p in clips), encoding="utf-8")
        assembled = td / "assembled.mp4"
        r.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(assembled)])
        r.mux_audio(assembled, audio, total, str(fmt["audio_bitrate"]), output)

        if thumbnail_source is None:
            thumbnail_source = clips[0]
        if job.get("thumbnail_image"):
            thumbnail_source = r.resolve_media(str(job["thumbnail_image"]), job_dir, td, "thumbnail")
        thumbnail_path = output.with_name(output.stem + "-thumb.png")
        thumbnail = r.render_thumbnail(job, thumbnail_source, width, height, thumbnail_path)

    report = r.qc_report(output, expected_width=width, expected_height=height,
                         expected_duration=total, expected_audio_bitrate=str(fmt["audio_bitrate"]))
    report.update({
        "job": str(job_path), "format": fmt_name, "synced": True,
        "website_badge": bool(job.get("website_badge", True)),
        "website_outro": {
            "enabled": any(s.get("type") == "website" for s in scenes),
            "duration": sum(float(s["end"]) - float(s["start"]) for s in scenes if s.get("type") == "website"),
            "source": str(job.get("website_screenshot") or "assets/bkbhakti-mobile-home.png")
        },
        "scenes": reports, "thumbnail": thumbnail
    })
    qc = output.with_suffix(".qc.json")
    r.write_json(qc, report)
    r.write_json(output.with_suffix(".thumbnail.qc.json"), {
        "file": thumbnail_path.name, "mime": "image/png", "text": thumbnail["text"],
        "base64": base64.b64encode(thumbnail_path.read_bytes()).decode("ascii")
    })
    r.print_qc(report)
    if not report["ok"]:
        raise r.RenderError(f"QC failed for {output}")
    return report
