#!/usr/bin/env python3
"""BK Bhakti FFmpeg renderer for Mayura · Videos.

Reads a job.json manifest and writes a Short (1080x1920) or long (1920x1080)
MP4 with optional Ken Burns motion, Tamil overlays, and a bkbhakti.com badge.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
except ImportError as exc:  # pragma: no cover - environment guard
    raise SystemExit(
        "Pillow is required. Install with: sudo apt-get install -y python3-pil"
    ) from exc


REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_DIR = REPO_ROOT / "output"
WEBSITE_TEXT = "bkbhakti.com"
FPS = 30
AUDIO_RATE = 48000
AUDIO_CHANNELS = 2

FORMATS = {
    "short": {
        "width": 1080,
        "height": 1920,
        "audio_bitrate": "128k",
        "label": "Short 9:16",
    },
    "long": {
        "width": 1920,
        "height": 1080,
        "audio_bitrate": "192k",
        "label": "Long 16:9",
    },
}

TAMIL_FONT_CANDIDATES = [
    Path("/usr/share/fonts/truetype/noto/NotoSansTamil-Bold.ttf"),
    Path("/usr/share/fonts/truetype/noto/NotoSansTamil-Regular.ttf"),
    Path("/usr/share/fonts/truetype/lohit-tamil/Lohit-Tamil.ttf"),
    Path("/usr/share/fonts/truetype/noto/NotoSerifTamil-Bold.ttf"),
    Path("/usr/share/fonts/truetype/noto/NotoSerifTamil-Regular.ttf"),
]
LATIN_FONT_CANDIDATES = [
    Path("/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
]


class RenderError(RuntimeError):
    """Raised when a job cannot be rendered or QC fails."""


def run(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(cmd, check=False, capture_output=True, text=True)
    if check and result.returncode != 0:
        stderr = (result.stderr or result.stdout or "").strip()
        raise RenderError(f"Command failed ({result.returncode}): {' '.join(cmd)}\n{stderr}")
    return result


def require_tools() -> None:
    missing = [name for name in ("ffmpeg", "ffprobe") if shutil.which(name) is None]
    if missing:
        raise RenderError("Missing required tools: " + ", ".join(missing))


def first_existing(paths: list[Path]) -> Path | None:
    for path in paths:
        if path.is_file():
            return path
    return None


def load_font(candidates: list[Path], size: int) -> ImageFont.FreeTypeFont:
    path = first_existing(candidates)
    if path is None:
        raise RenderError(
            "No usable font found. Install fonts-noto-core and fonts-lohit-taml."
        )
    return ImageFont.truetype(str(path), size=size)


def contains_tamil(text: str) -> bool:
    return any("\u0b80" <= ch <= "\u0bff" for ch in text)


def resolve_path(raw: str, job_dir: Path) -> Path:
    path = Path(raw)
    if path.is_absolute():
        return path
    candidates = [
        (REPO_ROOT / path).resolve(),
        (job_dir / path).resolve(),
        Path.cwd() / path,
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate.resolve()
    return (REPO_ROOT / path).resolve()


def ffprobe_json(path: Path) -> dict[str, Any]:
    result = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(path),
        ]
    )
    return json.loads(result.stdout)


def media_duration(path: Path) -> float:
    probe = ffprobe_json(path)
    duration = probe.get("format", {}).get("duration")
    if duration is None:
        for stream in probe.get("streams", []):
            if stream.get("duration"):
                duration = stream["duration"]
                break
    if duration is None:
        raise RenderError(f"Could not read duration from {path}")
    return float(duration)


def parse_fps(rate: str | None) -> float | None:
    if not rate or rate in {"0/0", "N/A"}:
        return None
    if "/" in rate:
        num, den = rate.split("/", 1)
        if float(den) == 0:
            return None
        return float(num) / float(den)
    return float(rate)


def mp4_has_faststart(path: Path) -> bool:
    """Return True when the moov atom appears before mdat."""
    with path.open("rb") as handle:
        offset = 0
        saw_moov = False
        saw_mdat = False
        file_size = path.stat().st_size
        while offset + 8 <= file_size:
            handle.seek(offset)
            header = handle.read(8)
            if len(header) < 8:
                break
            size, atom = struct.unpack(">I4s", header)
            atom_name = atom.decode("latin-1")
            if size == 1:
                large = handle.read(8)
                if len(large) < 8:
                    break
                size = struct.unpack(">Q", large)[0]
            elif size == 0:
                size = file_size - offset
            if size < 8:
                break
            if atom_name == "moov":
                saw_moov = True
                if not saw_mdat:
                    return True
            elif atom_name == "mdat":
                saw_mdat = True
                if not saw_moov:
                    return False
            offset += size
    return saw_moov and not saw_mdat


def cover_resize(image: Image.Image, width: int, height: int) -> Image.Image:
    image = image.convert("RGB")
    scale = max(width / image.width, height / image.height)
    new_size = (max(1, int(round(image.width * scale))), max(1, int(round(image.height * scale))))
    resized = image.resize(new_size, Image.Resampling.LANCZOS)
    left = max(0, (resized.width - width) // 2)
    top = max(0, (resized.height - height) // 2)
    return resized.crop((left, top, left + width, top + height))


def wrap_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    lines: list[str] = []
    for paragraph in text.splitlines() or [""]:
        words = paragraph.split()
        if not words:
            lines.append("")
            continue
        current = words[0]
        for word in words[1:]:
            trial = f"{current} {word}"
            if draw.textlength(trial, font=font) <= max_width:
                current = trial
            else:
                lines.append(current)
                current = word
        lines.append(current)
    return lines


def render_text_overlay(
    text: str,
    width: int,
    height: int,
    dest: Path,
    *,
    position: str = "center",
) -> None:
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    tamil = contains_tamil(text)
    font_size = 64 if height > width else 52
    font = load_font(TAMIL_FONT_CANDIDATES if tamil else LATIN_FONT_CANDIDATES, font_size)
    max_width = int(width * 0.86)
    lines = wrap_text(draw, text.strip(), font, max_width)
    line_gap = int(font_size * 0.28)
    heights = []
    widths = []
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font, stroke_width=3)
        widths.append(bbox[2] - bbox[0])
        heights.append(bbox[3] - bbox[1])
    block_height = sum(heights) + line_gap * max(0, len(lines) - 1)
    if position == "top":
        y = int(height * 0.12)
    elif position == "bottom":
        y = int(height * 0.68) - block_height
    else:
        y = (height - block_height) // 2

    pad_x = 36
    pad_y = 24
    box_width = min(width - 48, max(widths, default=0) + pad_x * 2)
    box_left = (width - box_width) // 2
    box_top = max(24, y - pad_y)
    box_bottom = min(height - 24, y + block_height + pad_y)
    draw.rounded_rectangle(
        (box_left, box_top, box_left + box_width, box_bottom),
        radius=28,
        fill=(12, 10, 8, 150),
    )

    cursor_y = y
    for line, line_height, line_width in zip(lines, heights, widths):
        x = (width - line_width) // 2
        draw.text(
            (x, cursor_y),
            line,
            font=font,
            fill=(255, 248, 235, 255),
            stroke_width=3,
            stroke_fill=(20, 12, 8, 230),
        )
        cursor_y += line_height + line_gap

    overlay.save(dest, "PNG")


def render_website_badge(width: int, height: int, dest: Path, *, short: bool) -> None:
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font_size = 36 if short else 32
    font = load_font(LATIN_FONT_CANDIDATES, font_size)
    text = WEBSITE_TEXT
    bbox = draw.textbbox((0, 0), text, font=font)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]
    pad_x = 28
    pad_y = 14
    pill_w = text_w + pad_x * 2
    pill_h = text_h + pad_y * 2
    # Keep the badge above Shorts UI chrome and inside long-video title-safe area.
    bottom_margin = int(height * (0.16 if short else 0.07))
    left = (width - pill_w) // 2
    top = height - bottom_margin - pill_h
    draw.rounded_rectangle(
        (left, top, left + pill_w, top + pill_h),
        radius=pill_h // 2,
        fill=(18, 12, 8, 188),
        outline=(232, 184, 92, 230),
        width=2,
    )
    text_x = left + pad_x - bbox[0]
    text_y = top + pad_y - bbox[1]
    draw.text((text_x, text_y), text, font=font, fill=(255, 244, 220, 255))
    overlay.save(dest, "PNG")


def ken_burns_filter(width: int, height: int, duration: float, motion: dict[str, Any] | None) -> str:
    frames = max(1, int(round(duration * FPS)))
    last = max(1, frames - 1)
    mode = "zoom-in"
    zoom_end = 1.08
    if motion:
        mode = str(motion.get("mode") or motion.get("zoom") or "zoom-in")
        if motion.get("zoom_end") is not None:
            zoom_end = float(motion["zoom_end"])
        elif motion.get("zoom") in {"in", "zoom-in"}:
            mode = "zoom-in"
        elif motion.get("zoom") in {"out", "zoom-out"}:
            mode = "zoom-out"
    zoom_end = min(max(zoom_end, 1.02), 1.18)
    pan = ""
    if motion:
        pan = str(motion.get("pan") or "")

    if mode in {"off", "none", "static"}:
        return (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},fps={FPS},setsar=1"
        )

    src_w = width * 2
    src_h = height * 2
    if mode in {"zoom-out", "out"}:
        z_expr = f"{zoom_end}-{(zoom_end - 1.0):.6f}*on/{last}"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"
    elif mode in {"pan-left", "left"} or pan == "left":
        z_expr = f"{zoom_end:.6f}"
        x_expr = f"(iw-iw/zoom)*(1-on/{last})"
        y_expr = "ih/2-(ih/zoom/2)"
    elif mode in {"pan-right", "right"} or pan == "right":
        z_expr = f"{zoom_end:.6f}"
        x_expr = f"(iw-iw/zoom)*on/{last}"
        y_expr = "ih/2-(ih/zoom/2)"
    elif mode in {"pan-up", "up"} or pan == "up":
        z_expr = f"{zoom_end:.6f}"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = f"(ih-ih/zoom)*(1-on/{last})"
    elif mode in {"pan-down", "down"} or pan == "down":
        z_expr = f"{zoom_end:.6f}"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = f"(ih-ih/zoom)*on/{last}"
    else:
        z_expr = f"1+{(zoom_end - 1.0):.6f}*on/{last}"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"

    return (
        f"scale={src_w}:{src_h}:force_original_aspect_ratio=increase,"
        f"crop={src_w}:{src_h},"
        f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d={frames}:s={width}x{height}:fps={FPS},"
        f"setsar=1"
    )


def normalize_format(value: str) -> str:
    key = value.strip().lower()
    aliases = {
        "short": "short",
        "shorts": "short",
        "vertical": "short",
        "9:16": "short",
        "1080x1920": "short",
        "long": "long",
        "horizontal": "long",
        "16:9": "long",
        "1920x1080": "long",
    }
    if key not in aliases:
        raise RenderError(f"Unsupported format '{value}'. Use 'short' or 'long'.")
    return aliases[key]


def scene_overlay_text(scene: dict[str, Any], job: dict[str, Any]) -> str:
    if "overlay_text" in scene:
        raw = scene.get("overlay_text")
    elif "text" in scene:
        raw = scene.get("text")
    else:
        raw = job.get("overlay_text", job.get("text", ""))
    if raw is None:
        return ""
    return str(raw).strip()


def plan_scene_durations(
    scenes: list[dict[str, Any]],
    total_duration: float,
    crossfade: float,
) -> list[float]:
    count = len(scenes)
    if count == 0:
        raise RenderError("Job must include at least one scene.")
    overlap = crossfade * max(0, count - 1)
    target_sum = total_duration + overlap
    explicit = [scene.get("duration") for scene in scenes]
    if all(item is not None for item in explicit):
        raw = [max(0.4, float(item)) for item in explicit]
        raw_sum = sum(raw)
        scale = target_sum / raw_sum if raw_sum else 1.0
        durations = [max(crossfade + 0.2, value * scale) for value in raw]
    else:
        each = target_sum / count
        durations = [max(crossfade + 0.2, each) for _ in scenes]
    # Correct rounding so the assembled timeline matches audio.
    assembled = sum(durations) - overlap
    drift = total_duration - assembled
    durations[-1] = max(crossfade + 0.2, durations[-1] + drift)
    return durations


def render_scene_clip(
    *,
    image_path: Path,
    duration: float,
    width: int,
    height: int,
    motion: dict[str, Any] | None,
    overlay_png: Path | None,
    badge_png: Path | None,
    dest: Path,
) -> None:
    if not image_path.is_file():
        raise RenderError(f"Scene image not found: {image_path}")

    motion_mode = "zoom-in"
    if motion:
        motion_mode = str(motion.get("mode") or motion.get("zoom") or "zoom-in")
    use_zoompan = motion_mode not in {"off", "none", "static"}

    # zoompan expands one still into `d` frames; looping the plate would multiply duration.
    if use_zoompan:
        inputs = ["-i", str(image_path)]
    else:
        inputs = ["-loop", "1", "-i", str(image_path)]
    filter_parts = [f"[0:v]{ken_burns_filter(width, height, duration, motion)}[base]"]
    current = "base"
    next_index = 1
    if overlay_png is not None:
        inputs += ["-loop", "1", "-i", str(overlay_png)]
        filter_parts.append(f"[{next_index}:v]format=rgba[txt]")
        filter_parts.append(f"[{current}][txt]overlay=0:0:format=auto[withtxt]")
        current = "withtxt"
        next_index += 1
    if badge_png is not None:
        inputs += ["-loop", "1", "-i", str(badge_png)]
        filter_parts.append(f"[{next_index}:v]format=rgba[badge]")
        filter_parts.append(f"[{current}][badge]overlay=0:0:format=auto[withbadge]")
        current = "withbadge"
    filter_parts.append(f"[{current}]format=yuv420p,fps={FPS}[vout]")
    frames = max(1, int(round(duration * FPS)))
    cmd = [
        "ffmpeg",
        "-y",
        *inputs,
        "-filter_complex",
        ";".join(filter_parts),
        "-map",
        "[vout]",
        "-frames:v",
        str(frames),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-an",
        str(dest),
    ]
    run(cmd)


def assemble_video(
    clips: list[Path],
    durations: list[float],
    crossfade: float,
    transition: str,
    dest: Path,
) -> None:
    if len(clips) == 1:
        shutil.copyfile(clips[0], dest)
        return

    inputs: list[str] = []
    for clip in clips:
        inputs += ["-i", str(clip)]

    filter_parts: list[str] = []
    current = "[0:v]"
    timeline = durations[0]
    for index in range(1, len(clips)):
        offset = max(0.0, timeline - crossfade)
        out = f"[xf{index}]"
        filter_parts.append(
            f"{current}[{index}:v]xfade=transition={transition}:duration={crossfade:.3f}:offset={offset:.3f}{out}"
        )
        current = out
        timeline = timeline + durations[index] - crossfade
    filter_parts.append(f"{current}format=yuv420p,fps={FPS}[vout]")
    cmd = [
        "ffmpeg",
        "-y",
        *inputs,
        "-filter_complex",
        ";".join(filter_parts),
        "-map",
        "[vout]",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-an",
        str(dest),
    ]
    run(cmd)


def mux_audio(
    video_path: Path,
    audio_path: Path | None,
    duration: float,
    audio_bitrate: str,
    dest: Path,
) -> None:
    cmd = ["ffmpeg", "-y", "-i", str(video_path)]
    if audio_path is None:
        cmd += [
            "-f",
            "lavfi",
            "-i",
            f"anullsrc=channel_layout=stereo:sample_rate={AUDIO_RATE}",
        ]
    else:
        cmd += ["-i", str(audio_path)]
    cmd += [
        "-filter_complex",
        f"[1:a]aformat=sample_fmts=fltp:sample_rates={AUDIO_RATE}:channel_layouts=stereo,"
        f"apad=whole_dur={duration:.3f},atrim=0:{duration:.3f},asetpts=PTS-STARTPTS[a]",
        "-map",
        "0:v:0",
        "-map",
        "[a]",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(FPS),
        "-c:a",
        "aac",
        "-b:a",
        audio_bitrate,
        "-ar",
        str(AUDIO_RATE),
        "-ac",
        str(AUDIO_CHANNELS),
        "-t",
        f"{duration:.3f}",
        "-movflags",
        "+faststart",
        str(dest),
    ]
    run(cmd)


def qc_report(
    path: Path,
    *,
    expected_width: int,
    expected_height: int,
    expected_duration: float | None,
    expected_audio_bitrate: str | None = None,
) -> dict[str, Any]:
    if not path.is_file():
        raise RenderError(f"Rendered file missing: {path}")
    size = path.stat().st_size
    probe = ffprobe_json(path)
    video = next((s for s in probe.get("streams", []) if s.get("codec_type") == "video"), None)
    audio = next((s for s in probe.get("streams", []) if s.get("codec_type") == "audio"), None)
    duration = float(probe.get("format", {}).get("duration") or 0.0)
    fps = parse_fps((video or {}).get("avg_frame_rate") or (video or {}).get("r_frame_rate"))
    checks = {
        "nonzero_size": size > 0,
        "has_video": video is not None,
        "has_audio": audio is not None,
        "video_codec_h264": bool(video and video.get("codec_name") == "h264"),
        "audio_codec_aac": bool(audio and audio.get("codec_name") == "aac"),
        "width": bool(video and int(video.get("width") or 0) == expected_width),
        "height": bool(video and int(video.get("height") or 0) == expected_height),
        "pix_fmt_yuv420p": bool(video and video.get("pix_fmt") == "yuv420p"),
        "fps_30": bool(fps is not None and abs(fps - FPS) < 0.05),
        "faststart": mp4_has_faststart(path),
    }
    if expected_duration is not None:
        checks["duration"] = abs(duration - expected_duration) <= 0.25
    ok = all(checks.values())
    report = {
        "ok": ok,
        "file": str(path),
        "size_bytes": size,
        "duration": round(duration, 3),
        "expected_duration": expected_duration,
        "width": None if video is None else int(video.get("width") or 0),
        "height": None if video is None else int(video.get("height") or 0),
        "video_codec": None if video is None else video.get("codec_name"),
        "audio_codec": None if audio is None else audio.get("codec_name"),
        "pix_fmt": None if video is None else video.get("pix_fmt"),
        "fps": None if fps is None else round(fps, 3),
        "audio_bitrate": None if audio is None else audio.get("bit_rate"),
        "expected_audio_bitrate": expected_audio_bitrate,
        "checks": checks,
    }
    return report


def print_qc(report: dict[str, Any]) -> None:
    status = "PASS" if report["ok"] else "FAIL"
    print(f"QC {status}: {report['file']}")
    print(
        "  {width}x{height}  {video_codec}+{audio_codec}  {pix_fmt}  "
        "{fps}fps  {duration}s  {size_bytes} bytes".format(**report)
    )
    failed = [name for name, passed in report["checks"].items() if not passed]
    if failed:
        print("  failed checks: " + ", ".join(failed))


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_job(job_path: Path) -> dict[str, Any]:
    if not job_path.is_file():
        raise RenderError(f"Job manifest not found: {job_path}")
    try:
        data = json.loads(job_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RenderError(f"Invalid JSON in {job_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise RenderError("Job manifest must be a JSON object.")
    return data


def render_job(job_path: Path, output_dir: Path | None = None) -> dict[str, Any]:
    require_tools()
    job_path = job_path.resolve()
    job = load_job(job_path)
    job_dir = job_path.parent
    fmt_name = normalize_format(str(job.get("format") or "short"))
    fmt = FORMATS[fmt_name]
    width = int(fmt["width"])
    height = int(fmt["height"])
    scenes = job.get("scenes") or job.get("plates")
    if not scenes:
        raise RenderError("Job must include a non-empty 'scenes' array.")
    if not isinstance(scenes, list):
        raise RenderError("'scenes' must be an array.")

    audio_path = None
    if job.get("audio"):
        audio_path = resolve_path(str(job["audio"]), job_dir)
        if not audio_path.is_file():
            raise RenderError(f"Audio file not found: {audio_path}")

    if audio_path is not None:
        total_duration = media_duration(audio_path)
    elif job.get("duration"):
        total_duration = float(job["duration"])
    else:
        scene_durs = [float(scene["duration"]) for scene in scenes if scene.get("duration") is not None]
        if len(scene_durs) != len(scenes):
            raise RenderError("Provide job audio, job duration, or a duration on every scene.")
        total_duration = sum(scene_durs)

    if total_duration <= 0.4:
        raise RenderError("Output duration must be greater than 0.4 seconds.")

    default_crossfade = 0.6 if fmt_name == "long" and len(scenes) > 1 else (0.4 if len(scenes) > 1 else 0.0)
    crossfade = float(job.get("crossfade_seconds", default_crossfade))
    if len(scenes) == 1:
        crossfade = 0.0
    crossfade = max(0.0, min(crossfade, 1.5))
    transition = str(job.get("transition") or ("fade" if fmt_name == "short" else "fade"))
    if fmt_name == "long" and not job.get("transition") and len(scenes) > 1:
        transition = "fade"

    website_badge = bool(job.get("website_badge", True))
    ken_burns_default = job.get("ken_burns", True)
    durations = plan_scene_durations(scenes, total_duration, crossfade)

    job_id = str(job.get("id") or job_path.stem)
    out_dir = Path(output_dir) if output_dir else DEFAULT_OUTPUT_DIR
    if job.get("output") and output_dir is None:
        output_path = resolve_path(str(job["output"]), job_dir)
    else:
        output_path = out_dir / f"{job_id}.mp4"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    qc_path = output_path.with_suffix(".qc.json")

    with tempfile.TemporaryDirectory(prefix="bk-bhakti-render-") as tmp:
        tmp_dir = Path(tmp)
        badge_png = None
        if website_badge:
            badge_png = tmp_dir / "badge.png"
            render_website_badge(width, height, badge_png, short=(fmt_name == "short"))

        clips: list[Path] = []
        for index, scene in enumerate(scenes):
            if not isinstance(scene, dict) or not scene.get("image"):
                raise RenderError(f"Scene {index} must be an object with an 'image' path.")
            image_path = resolve_path(str(scene["image"]), job_dir)
            motion: dict[str, Any] | None
            if scene.get("ken_burns") is False or ken_burns_default is False:
                motion = {"mode": "off"}
            elif isinstance(scene.get("ken_burns"), dict):
                motion = scene["ken_burns"]
            elif isinstance(ken_burns_default, dict):
                motion = ken_burns_default
            else:
                cycle = ["zoom-in", "pan-right", "zoom-out", "pan-left"]
                motion = {"mode": cycle[index % len(cycle)]}

            overlay_text = scene_overlay_text(scene, job)
            overlay_png = None
            if overlay_text:
                overlay_png = tmp_dir / f"overlay-{index}.png"
                position = str(scene.get("overlay_position") or job.get("overlay_position") or "center")
                render_text_overlay(overlay_text, width, height, overlay_png, position=position)

            clip_path = tmp_dir / f"scene-{index:02d}.mp4"
            print(f"Rendering scene {index + 1}/{len(scenes)} ({durations[index]:.2f}s) from {image_path.name}")
            render_scene_clip(
                image_path=image_path,
                duration=durations[index],
                width=width,
                height=height,
                motion=motion,
                overlay_png=overlay_png,
                badge_png=badge_png,
                dest=clip_path,
            )
            clips.append(clip_path)

        assembled = tmp_dir / "assembled.mp4"
        assemble_video(clips, durations, crossfade, transition, assembled)
        mux_audio(assembled, audio_path, total_duration, str(fmt["audio_bitrate"]), output_path)

    report = qc_report(
        output_path,
        expected_width=width,
        expected_height=height,
        expected_duration=total_duration,
        expected_audio_bitrate=str(fmt["audio_bitrate"]),
    )
    report["job"] = str(job_path)
    report["format"] = fmt_name
    report["website_badge"] = website_badge
    write_json(qc_path, report)
    print_qc(report)
    print(f"QC report: {qc_path}")
    if not report["ok"]:
        raise RenderError(f"QC failed for {output_path}")
    return report


def make_test_plate(path: Path, width: int, height: int, title: str, subtitle: str) -> None:
    image = Image.new("RGB", (width, height), (42, 18, 12))
    draw = ImageDraw.Draw(image)
    for y in range(height):
        mix = y / max(1, height - 1)
        color = (
            int(92 + (28 - 92) * mix),
            int(28 + (12 - 28) * mix),
            int(18 + (36 - 18) * mix),
        )
        draw.line((0, y, width, y), fill=color)
    cx, cy = width // 2, int(height * 0.42)
    radius = int(min(width, height) * 0.22)
    draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline=(232, 184, 92), width=8)
    inner = int(radius * 0.62)
    draw.ellipse((cx - inner, cy - inner, cx + inner, cy + inner), outline=(255, 232, 186), width=4)
    title_font = load_font(LATIN_FONT_CANDIDATES, 64 if height > width else 56)
    sub_font = load_font(TAMIL_FONT_CANDIDATES, 48 if height > width else 40)
    title_bbox = draw.textbbox((0, 0), title, font=title_font)
    sub_bbox = draw.textbbox((0, 0), subtitle, font=sub_font)
    draw.text(
        ((width - (title_bbox[2] - title_bbox[0])) // 2, int(height * 0.68)),
        title,
        font=title_font,
        fill=(255, 244, 220),
    )
    draw.text(
        ((width - (sub_bbox[2] - sub_bbox[0])) // 2, int(height * 0.76)),
        subtitle,
        font=sub_font,
        fill=(255, 220, 160),
    )
    image = image.filter(ImageFilter.SMOOTH)
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, "PNG")


def write_tone_wav(path: Path, duration: float = 3.0, frequency: float = 432.0) -> None:
    frames = int(AUDIO_RATE * duration)
    amplitude = 8000
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "w") as handle:
        handle.setnchannels(AUDIO_CHANNELS)
        handle.setsampwidth(2)
        handle.setframerate(AUDIO_RATE)
        payload = bytearray()
        for index in range(frames):
            fade = min(1.0, index / (AUDIO_RATE * 0.05), (frames - index) / (AUDIO_RATE * 0.05))
            sample = int(amplitude * fade * math.sin(2.0 * math.pi * frequency * (index / AUDIO_RATE)))
            payload += struct.pack("<hh", sample, sample)
        handle.writeframes(payload)


def smoke_test(output_dir: Path) -> dict[str, Any]:
    require_tools()
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bk-bhakti-smoke-") as tmp:
        tmp_dir = Path(tmp)
        short_plate = tmp_dir / "plate-short.png"
        long_plate_a = tmp_dir / "plate-long-a.png"
        long_plate_b = tmp_dir / "plate-long-b.png"
        audio = tmp_dir / "tone-3s.wav"
        make_test_plate(short_plate, 1080, 1920, "BK Bhakti", "மயூரா · வீடியோ")
        make_test_plate(long_plate_a, 1920, 1080, "BK Bhakti", "காலை வழிபாடு")
        make_test_plate(long_plate_b, 1920, 1080, "Mayura Videos", "இரவு நெடுவரிசை")
        write_tone_wav(audio, duration=3.0)

        short_job = {
            "id": "smoke-short",
            "format": "short",
            "audio": str(audio),
            "website_badge": True,
            "ken_burns": True,
            "scenes": [
                {
                    "image": str(short_plate),
                    "overlay_text": "இன்றைய ராசி பலன்",
                    "ken_burns": {"mode": "zoom-in"},
                }
            ],
            "output": str(output_dir / "smoke-short.mp4"),
        }
        long_job = {
            "id": "smoke-long",
            "format": "long",
            "audio": str(audio),
            "website_badge": True,
            "ken_burns": True,
            "crossfade_seconds": 0.5,
            "transition": "fade",
            "scenes": [
                {
                    "image": str(long_plate_a),
                    "overlay_text": "BK Bhakti · 8 PM",
                    "ken_burns": {"mode": "zoom-in"},
                },
                {
                    "image": str(long_plate_b),
                    "overlay_text": "",
                    "ken_burns": {"mode": "pan-right"},
                },
            ],
            "output": str(output_dir / "smoke-long.mp4"),
        }
        short_manifest = tmp_dir / "smoke-short.json"
        long_manifest = tmp_dir / "smoke-long.json"
        write_json(short_manifest, short_job)
        write_json(long_manifest, long_job)

        print("=== Smoke test: Short 1080x1920 ===")
        short_report = render_job(short_manifest, output_dir=output_dir)
        print("=== Smoke test: Long 1920x1080 ===")
        long_report = render_job(long_manifest, output_dir=output_dir)

    summary = {
        "ok": bool(short_report["ok"] and long_report["ok"]),
        "short": short_report,
        "long": long_report,
    }
    summary_path = output_dir / "smoke-test.qc.json"
    write_json(summary_path, summary)
    print(f"Smoke-test QC report: {summary_path}")
    if not summary["ok"]:
        raise RenderError("Smoke test QC failed.")
    print("Smoke test passed for both Short and Long outputs.")
    return summary


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Render BK Bhakti Short or long videos from a job.json manifest."
    )
    parser.add_argument("job", nargs="?", help="Path to a job.json manifest")
    parser.add_argument("--job", dest="job_flag", help="Path to a job.json manifest")
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Synthesize plates and a 3s tone, then render and QC both formats",
    )
    parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT_DIR),
        help="Directory for smoke-test outputs (default: output/)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.smoke_test:
            smoke_test(Path(args.output_dir))
            return 0
        job = args.job_flag or args.job
        if not job:
            parser.error("Provide a job manifest path or pass --smoke-test.")
        render_job(Path(job))
        return 0
    except RenderError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
