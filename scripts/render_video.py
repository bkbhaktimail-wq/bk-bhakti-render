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



# --- Animated video, website outro, and thumbnail support ---
import base64
import io
import ipaddress
import random
import re
import socket
import urllib.parse
import urllib.request

VIDEO_EXTENSIONS = {".mp4", ".mov", ".webm", ".m4v", ".mkv", ".avi"}
NORMALIZE = (
    "scale=out_range=tv:out_color_matrix=bt709,format=yuv420p,"
    "setparams=range=limited:color_primaries=bt709:color_trc=bt709:colorspace=bt709,"
    "setsar=1,settb=AVTB"
)
COLOR_ARGS = [
    "-pix_fmt", "yuv420p", "-color_range", "tv",
    "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
]

TAMIL_FONT_CANDIDATES += [
    Path.home() / ".fonts" / "NotoSansTamil-Bold.ttf",
    Path("/usr/share/fonts/truetype/sand-box/google/Hind Madurai/HindMadurai-Bold.ttf"),
]


def clean_caption(text: str) -> str:
    text = str(text or "")
    text = re.sub(r"\s*[·•‧∙⋅・●▪◆]\s*", ", ", text)
    text = re.sub(r"[\u200b\ufeff\ufffd\u25a1\u25af]", "", text)
    text = text.replace("–", "-").replace("—", "-")
    depth = 0
    chars = []
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth == 0:
                continue
            depth -= 1
        chars.append(ch)
    text = "".join(chars) + ")" * depth
    text = re.sub(r"\(\s*\)", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"(?:,\s*){2,}", ", ", text)
    return text.strip(" ,\t")


def validate_remote_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise RenderError("Remote media must use a public HTTPS URL.")
    try:
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise RenderError(f"Could not resolve media host: {parsed.hostname}") from exc
    for address in addresses:
        ip = ipaddress.ip_address(address[4][0])
        if not ip.is_global:
            raise RenderError("Remote media host is not public.")


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_remote_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# scene-media-fallback-v1: throttled, cached, retrying downloads.
import hashlib
import threading
import time

_DOWNLOAD_LOCK = threading.Lock()
_DOWNLOAD_CACHE: dict[str, Path] = {}
_LAST_DOWNLOAD = [0.0]
_RATE_LIMITED_UNTIL = [0.0]
DOWNLOAD_GAP_SECONDS = 1.5


def _cache_path(url: str, suffix: str) -> Path:
    root = Path(tempfile.gettempdir()) / "bk-bhakti-media-cache"
    root.mkdir(parents=True, exist_ok=True)
    return root / (hashlib.sha1(url.encode("utf-8")).hexdigest() + suffix)


def download_media(url: str, dest: Path) -> Path:
    validate_remote_url(url)
    suffix = dest.suffix or ".bin"
    cached = _DOWNLOAD_CACHE.get(url)
    disk = _cache_path(url, suffix)
    if cached and cached.is_file() and cached.stat().st_size > 0:
        shutil.copyfile(cached, dest)
        return dest
    if disk.is_file() and disk.stat().st_size > 0:
        _DOWNLOAD_CACHE[url] = disk
        shutil.copyfile(disk, dest)
        return dest
    with _DOWNLOAD_LOCK:
        if disk.is_file() and disk.stat().st_size > 0:
            shutil.copyfile(disk, dest)
            return dest
        last_error: Exception | None = None
        for attempt in range(4):
            wait = _LAST_DOWNLOAD[0] + DOWNLOAD_GAP_SECONDS - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            if time.monotonic() < _RATE_LIMITED_UNTIL[0]:
                time.sleep(min(20.0, _RATE_LIMITED_UNTIL[0] - time.monotonic()))
            _LAST_DOWNLOAD[0] = time.monotonic()
            opener = urllib.request.build_opener(SafeRedirect())
            request = urllib.request.Request(url, headers={"User-Agent": "BK-Bhakti-Renderer/2.0"})
            limit = 150 * 1024 * 1024
            total = 0
            tmp = disk.with_suffix(disk.suffix + ".part")
            try:
                with opener.open(request, timeout=45) as response, tmp.open("wb") as handle:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > limit:
                            raise RenderError("Remote media exceeds 150 MB.")
                        handle.write(chunk)
                if total == 0:
                    raise RenderError("Remote media is empty.")
                tmp.replace(disk)
                _DOWNLOAD_CACHE[url] = disk
                shutil.copyfile(disk, dest)
                return dest
            except Exception as exc:
                last_error = exc
                tmp.unlink(missing_ok=True)
                code = getattr(exc, "code", None)
                if code in (429, 503):
                    _RATE_LIMITED_UNTIL[0] = time.monotonic() + 8.0 * (attempt + 1)
                    print(f"Stock media HTTP {code}; backing off before retry {attempt + 1}/4", file=sys.stderr, flush=True)
                    continue
                if code is not None and 400 <= int(code) < 500:
                    break
                time.sleep(2.0 * (attempt + 1))
        dest.unlink(missing_ok=True)
        raise RenderError(f"Remote media failed: {last_error}")


POOL_RELEASE = "https://github.com/bkbhaktimail-wq/bk-bhakti-render/releases/download/hub-scene-pool/"
_POOL_FILES: list[Path] | None = None
_POOL_USED: set[str] = set()
_POOL_LOCK = threading.Lock()


def _load_pool() -> list[Path]:
    global _POOL_FILES
    if _POOL_FILES is not None:
        return _POOL_FILES
    files: list[Path] = []
    local = REPO_ROOT / "assets" / "pool"
    if local.is_dir():
        files.extend(sorted(p for p in local.iterdir() if p.suffix.lower() in {".mp4", ".jpg", ".jpeg", ".png"}))
    try:
        manifest = _cache_path(POOL_RELEASE + "manifest.json", ".json")
        download_media(POOL_RELEASE + "manifest.json", manifest)
        names = json.loads(manifest.read_text(encoding="utf-8"))
        for name in names if isinstance(names, list) else []:
            name = str(name)
            if "/" in name or ".." in name:
                continue
            target = _cache_path(POOL_RELEASE + name, Path(name).suffix.lower() or ".mp4")
            try:
                download_media(POOL_RELEASE + name, target)
                files.append(target)
            except Exception as exc:
                print(f"Pool clip {name} unavailable: {exc}", file=sys.stderr, flush=True)
    except Exception as exc:
        print(f"Scene pool manifest unavailable: {exc}", file=sys.stderr, flush=True)
    _POOL_FILES = files
    return files


def fallback_scene_media(index: int, tmp_dir: Path, width: int, height: int) -> tuple[Path, str]:
    with _POOL_LOCK:
        for clip in _load_pool():
            key = str(clip)
            if key in _POOL_USED:
                continue
            _POOL_USED.add(key)
            return clip, "cached pool clip"
    dest = tmp_dir / f"motion-fallback-{index:02d}.mp4"
    palettes = [("0x3b0a0a", "0xd4a017"), ("0x1b0f2e", "0xc9a227"), ("0x2a0f05", "0xe0b040"), ("0x101a2e", "0xd9a441"),
                ("0x2b0a1f", "0xf0c060"), ("0x1a1208", "0xc8902a"), ("0x240606", "0xb8860b"), ("0x0d1b1e", "0xd6a84f")]
    c0, c1 = palettes[index % len(palettes)]
    speed = 0.04 + 0.01 * (index % 5)
    logo = REPO_ROOT / "assets" / "logo-512.jpg"
    seconds = 12
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
           f"gradients=s={width}x{height}:c0={c0}:c1={c1}:speed={speed:.2f}:duration={seconds}:r={FPS}"]
    if logo.is_file():
        size = int(min(width, height) * (0.34 + 0.03 * (index % 4)))
        drift = 20 + 6 * (index % 6)
        cmd += ["-loop", "1", "-i", str(logo), "-filter_complex",
                f"[1:v]scale={size}:{size},format=rgba,colorchannelmixer=aa=0.82[lg];"
                f"[0:v][lg]overlay=x=(W-w)/2+{drift}*sin(t/2+{index}):y=(H-h)/2+{drift}*cos(t/3+{index}),"
                f"vignette=PI/5,format=yuv420p[v]",
                "-map", "[v]"]
    else:
        cmd += ["-vf", "vignette=PI/5,format=yuv420p"]
    cmd += ["-t", str(seconds), "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", str(dest)]
    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                        f"color=c={c0}:s={width}x{height}:r={FPS}:d={seconds}", "-vf", "format=yuv420p",
                        "-an", "-c:v", "libx264", "-preset", "ultrafast", str(dest)], check=True)
    return dest, "generated motion background"


def resolve_media(raw: str, job_dir: Path, tmp_dir: Path, label: str) -> Path:
    if raw.startswith(("https://", "http://")):
        suffix = Path(urllib.parse.urlparse(raw).path).suffix.lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,5}", suffix):
            suffix = ".bin"
        return download_media(raw, tmp_dir / f"download-{label}{suffix}")
    return resolve_path(raw, job_dir)


def is_video_file(path: Path) -> bool:
    if path.suffix.lower() in VIDEO_EXTENSIONS:
        return True
    try:
        with path.open("rb") as handle:
            head = handle.read(16)
        return head[4:8] == b"ftyp" or head[:4] == b"\x1aE\xdf\xa3"
    except OSError:
        return False


def encode_args(crf: int = 18) -> list[str]:
    return ["-c:v", "libx264", "-preset", "ultrafast", "-crf", str(crf), *COLOR_ARGS, "-an"]


def make_light_overlay(width: int, height: int, tmp_dir: Path) -> tuple[Path, Path]:
    """Create seamless, transparent golden sparkle and warm light-leak layers."""
    sparkle_path = tmp_dir / "golden-sparkles.png"
    leak_path = tmp_dir / "warm-light.png"
    sw, sh = width // 2, height // 2
    rng = random.Random(108)
    layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    glow = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    g = ImageDraw.Draw(glow)
    for _ in range(65):
        x = rng.uniform(0, sw)
        y = rng.uniform(0, sh)
        radius = rng.choice([0.8, 1.0, 1.3, 1.7, 2.2, 3.0])
        alpha = rng.randint(100, 220)
        for oy in (-sh, 0, sh):
            yy = y + oy
            if -15 <= yy <= sh + 15:
                gr = radius * 3.5
                g.ellipse((x-gr, yy-gr, x+gr, yy+gr), fill=(255, 184, 55, int(alpha * 0.55)))
                d.ellipse((x-radius, yy-radius, x+radius, yy+radius), fill=(255, 226, 145, alpha))
                if radius >= 2.2:
                    arm = radius * 2.8
                    d.line((x-arm, yy, x+arm, yy), fill=(255, 230, 160, int(alpha*.7)), width=1)
                    d.line((x, yy-arm, x, yy+arm), fill=(255, 230, 160, int(alpha*.7)), width=1)
    glow = glow.filter(ImageFilter.GaussianBlur(3))
    layer = Image.alpha_composite(glow, layer).resize((width, height), Image.Resampling.LANCZOS)
    tiled = Image.new("RGBA", (width, height * 2))
    tiled.paste(layer, (0, 0))
    tiled.paste(layer, (0, height))
    tiled.save(sparkle_path)

    lw, lh = 160, 160
    leak = Image.new("RGBA", (lw, lh), (255, 170, 60, 0))
    pixels = leak.load()
    for y in range(lh):
        for x in range(lw):
            a = math.exp(-(((x / lw - .15) / .48) ** 2 + ((y / lh - .2) / .55) ** 2))
            b = math.exp(-(((x / lw - .95) / .35) ** 2 + ((y / lh - .8) / .4) ** 2))
            pixels[x, y] = (255, 177, 65, int(48 * a + 30 * b))
    leak.resize((width, height), Image.Resampling.BICUBIC).save(leak_path)
    return sparkle_path, leak_path


def centered_text(draw, text, y, font, width, fill, stroke=0, center_x=None):
    cx = width / 2 if center_x is None else center_x
    box = draw.textbbox((0, 0), text, font=font, stroke_width=stroke)
    x = cx - (box[2] - box[0]) / 2 - box[0]
    draw.text((x, y - box[1]), text, font=font, fill=fill,
              stroke_width=stroke, stroke_fill=(35, 12, 5, 255) if stroke else None)


def fit_font(text: str, candidates: list[Path], size: int, max_width: int):
    while size > 18:
        font = load_font(candidates, size)
        if font.getlength(text) <= max_width:
            return font
        size -= 2
    return load_font(candidates, size)


def render_website_outro(width: int, height: int, duration: float, dest: Path, tmp_dir: Path,
                         screenshot: Path | None = None) -> None:
    screenshot = screenshot or (REPO_ROOT / "assets" / "bkbhakti-mobile-home.png")
    if not screenshot.is_file():
        raise RenderError(f"Website outro screenshot not found: {screenshot}")
    portrait = height > width
    frames = max(1, round(duration * FPS))

    # Warm devotional background.
    small = Image.new("RGB", (120, 120))
    pix = small.load()
    for y in range(120):
        for x in range(120):
            glow = math.exp(-(((x-60)/65)**2 + ((y-62)/65)**2))
            pix[x, y] = (int(43 + 100*glow), int(12 + 43*glow), int(12 + 12*glow))
    background = small.resize((width, height), Image.Resampling.BICUBIC).convert("RGBA")

    if portrait:
        screen_w = 650
        screen_h = 1320
        phone_x = (width - screen_w) // 2
        phone_y = 365
        text_center = width / 2
        text_width = width - 100
        title_y, tag_y = 105, 245
    else:
        screen_h = 960
        screen_w = 466
        phone_x = int(width * .64)
        phone_y = (height - screen_h) // 2
        text_center = width * .32
        text_width = int(width * .53)
        title_y, tag_y = 390, 535

    draw = ImageDraw.Draw(background)
    title_font = fit_font("bkbhakti.com", LATIN_FONT_CANDIDATES, 112 if portrait else 116, text_width)
    tag_font = fit_font("All Devotional Products in One Place", LATIN_FONT_CANDIDATES, 43 if portrait else 43, text_width)
    centered_text(draw, "bkbhakti.com", title_y, title_font, width, (255, 220, 125, 255), 2, text_center)
    centered_text(draw, "All Devotional Products in One Place", tag_y, tag_font, width, (255, 248, 230, 255), 0, text_center)

    if not portrait:
        d = ImageDraw.Draw(background)
        line_y = 625
        d.rounded_rectangle((text_center-150, line_y, text_center+150, line_y+4), radius=2, fill=(232, 184, 92, 220))

    bezel = 16
    margin = 65
    pw, ph = screen_w + 2*bezel, screen_h + 2*bezel
    phone = Image.new("RGBA", (pw + 2*margin, ph + 2*margin), (0, 0, 0, 0))
    glow = Image.new("RGBA", phone.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.rounded_rectangle((margin-8, margin-8, margin+pw+8, margin+ph+8), radius=65, fill=(255, 190, 65, 175))
    phone = Image.alpha_composite(phone, glow.filter(ImageFilter.GaussianBlur(25)))
    pd = ImageDraw.Draw(phone)
    pd.rounded_rectangle((margin, margin, margin+pw, margin+ph), radius=57,
                         fill=(20, 18, 17, 255), outline=(255, 220, 145, 255), width=4)
    pd.rounded_rectangle((margin+6, margin+6, margin+pw-6, margin+ph-6), radius=51,
                         outline=(100, 83, 59, 255), width=2)

    with Image.open(screenshot) as source:
        page = source.convert("RGB")
    scaled_h = max(screen_h, round(page.height * screen_w / page.width))
    page = page.resize((screen_w, scaled_h), Image.Resampling.LANCZOS)
    mask = Image.new("L", (screen_w, screen_h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, screen_w-1, screen_h-1), radius=42, fill=255)

    # Show a readable portion of the homepage rather than racing through the entire page.
    max_scroll = min(page.height - screen_h, int(screen_h * 2.25))
    rng = random.Random(21)
    particles = [(rng.random()*width, rng.random()*height, rng.uniform(1.5, 4), rng.uniform(25, 85), rng.random()*6.28)
                 for _ in range(42)]

    cmd = [
        "ffmpeg", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}",
        "-r", str(FPS), "-i", "pipe:0", "-vf", NORMALIZE,
        "-frames:v", str(frames), *encode_args(), str(dest)
    ]
    with tempfile.TemporaryFile() as errors:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors)
        try:
            assert proc.stdin is not None
            for n in range(frames):
                t = n / FPS
                p = n / max(1, frames - 1)
                # Hold at the beginning and end, with smooth scrolling between.
                q = min(1.0, max(0.0, (p - .10) / .78))
                eased = q*q*(3-2*q)
                top = int(round(max_scroll * eased))
                screen = page.crop((0, top, screen_w, top + screen_h))
                current_phone = phone.copy()
                current_phone.paste(screen, (margin+bezel, margin+bezel), mask)

                frame = background.copy()
                fd = ImageDraw.Draw(frame)
                for x, y, radius, speed, phase in particles:
                    yy = (y - speed*t) % height
                    xx = x + math.sin(t*1.4 + phase)*9
                    alpha = int(100 + 100*(.5+.5*math.sin(t*3+phase)))
                    fd.ellipse((xx-radius, yy-radius, xx+radius, yy+radius), fill=(255, 218, 130, alpha))

                entrance = min(1.0, t / .65)
                entrance = 1 - (1-entrance)**3
                offset = int(round((1-entrance) * 110))
                frame.alpha_composite(current_phone, (phone_x-bezel-margin, phone_y-bezel-margin+offset))
                proc.stdin.write(frame.convert("RGB").tobytes())
            proc.stdin.close()
            code = proc.wait()
        except Exception:
            proc.kill()
            proc.wait()
            raise
        if code != 0:
            errors.seek(0)
            raise RenderError("Website outro encoding failed:\n" + errors.read().decode("utf-8", "replace"))


def tamil_only(text: str) -> str:
    text = re.sub(r"(?i)(?:https?://)?(?:www\.)?bkbhakti\.com\S*", " ", str(text or ""))
    text = re.sub(r"https?://\S+", " ", text)
    # Keep digits (e.g. "காலை 5 மணி"); dropping them broke the 9 Jan 5 AM cover.
    text = "".join(ch if ("\u0b80" <= ch <= "\u0bff" or ch.isdigit() or ch in " ?!") else " " for ch in text)
    return re.sub(r"\s+", " ", text).strip()


def add_short_thumbnail_logo(image: Image.Image) -> Image.Image:
    """Overlay the official circular BK Bhakti badge in the top-right corner."""
    logo_path = Path(__file__).resolve().parents[1] / "assets" / "logo-512.jpg"
    if not logo_path.is_file():
        raise RenderError("Official BK Bhakti logo is missing: assets/logo-512.jpg")
    width, height = image.size
    diameter = max(48, round(width * 0.164))
    margin_x = round(width * 0.052)
    margin_y = round(height * 0.031)
    scale = 3
    size = diameter * scale
    badge = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bd = ImageDraw.Draw(badge)
    ring = max(2, round(diameter * 0.028)) * scale
    bd.ellipse((0, 0, size - 1, size - 1), fill=(232, 184, 72, 255))
    bd.ellipse((ring, ring, size - 1 - ring, size - 1 - ring), fill=(255, 255, 255, 255))
    with Image.open(logo_path) as source:
        logo = source.convert("RGB")
    # Trim the white margin so the temple and brand name remain legible.
    from PIL import ImageChops
    diff = ImageChops.difference(logo, Image.new("RGB", logo.size, (255, 255, 255))).convert("L")
    bbox = diff.point(lambda v: 255 if v > 35 else 0).getbbox()
    if bbox:
        logo = logo.crop(bbox)
    limit = round(size * 0.70)
    ratio = min(limit / logo.width, limit / logo.height)
    logo = logo.resize((max(1, round(logo.width * ratio)), max(1, round(logo.height * ratio))), Image.Resampling.LANCZOS)
    badge.paste(logo, ((size - logo.width) // 2, (size - logo.height) // 2))
    badge = badge.resize((diameter, diameter), Image.Resampling.LANCZOS)
    result = image.convert("RGBA")
    result.alpha_composite(badge, (width - diameter - margin_x, margin_y))
    return result


AM_COVER_SLOTS = {"rasi_2am", "special_5am", "lal_kitab_8am"}
PM_COVER_SLOTS = {"ritual_2pm", "product_5pm"}


def cover_slot_of(job: dict[str, Any]) -> str:
    explicit = str(job.get("cover_slot") or "")
    if explicit:
        return explicit
    series = str(job.get("series") or "").lower()
    if series.startswith("2am") or "rasi" in series:
        return "rasi_2am"
    if series.startswith("5am") or "special" in series:
        return "special_5am"
    if series.startswith("8am") or "lal" in series:
        return "lal_kitab_8am"
    if series.startswith("2pm") or "ritual" in series:
        return "ritual_2pm"
    if series.startswith("5pm") or "product" in series:
        return "product_5pm"
    return ""


def render_thumbnail(job: dict[str, Any], source: Path, width: int, height: int, dest: Path) -> dict[str, Any]:
    slot = cover_slot_of(job)
    # cover-v2 layout: 2 PM and 5 PM Shorts only. 2/5/8 AM keep their old layout and text style
    # (BK, 1 Jan 2027: "No, only fix the repeats and keep the old design").
    if height > width and slot in PM_COVER_SLOTS and _job_flag(job.get("cover_v2"), False) and job.get("cover_art"):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from cover_design import render_cover_v2, resolve_art, write_cover_qc
        art, _name = resolve_art(job, dest.parent, None)
        if art is None:
            raise RenderError("cover-v2 art missing: " + str(job.get("cover_art")))
        meta = render_cover_v2(job, art, dest)
        write_cover_qc(dest, meta)
        return {"file": dest.name, "text": [meta["hook"]], "width": width, "height": height, "cover": meta}
    am_art = None
    if height > width and slot in AM_COVER_SLOTS and job.get("cover_art"):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from cover_design import resolve_art
        am_art, _name = resolve_art(job, dest.parent, None)
        if am_art is None:
            raise RenderError("AM cover art missing: " + str(job.get("cover_art")))
        source = am_art
    if is_video_file(source):
        with tempfile.TemporaryDirectory(prefix="bk-thumb-") as tmp:
            frame = Path(tmp) / "frame.png"
            run(["ffmpeg", "-y", "-i", str(source), "-frames:v", "1", str(frame)])
            with Image.open(frame) as im:
                image = cover_resize(im, width, height)
    else:
        with Image.open(source) as im:
            image = cover_resize(im, width, height)

    series = str(job.get("series") or "").lower()
    title = str(job.get("title") or "")
    is_lal_kitab = "lal-kitab" in series or "lal_kitab" in series or "லால் கிதாப்" in title
    explicit = job.get("thumbnail_problem")
    candidates = [explicit, title]
    scenes = job.get("scenes") or job.get("plates") or []
    if scenes and isinstance(scenes[0], dict):
        candidates.append(scenes[0].get("overlay_text", ""))

    problem = ""
    for candidate in candidates:
        if not candidate:
            continue
        value = str(candidate)
        value = re.split(r"[·|—–]|\s+-\s+", value)[0]
        value = value.replace("லால் கிதாப் பரிகாரங்கள்", "")
        problem = tamil_only(value)
        if problem:
            break
    if not problem:
        problem = "மன அமைதி பெற" if is_lal_kitab else "இனிய தினசரி வழிபாடு"

    portrait = height > width
    shade = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    start = int(height * (.43 if portrait else .20))
    for y in range(start, height):
        alpha = int(205 * min(1.0, (y-start) / max(1, height*.25)))
        sd.line((0, y, width, y), fill=(24, 8, 2, alpha))
    image = Image.alpha_composite(image.convert("RGBA"), shade)
    draw = ImageDraw.Draw(image)

    def fitted_lines(text, initial, max_lines):
        size = initial
        while True:
            font = load_font(TAMIL_FONT_CANDIDATES, size)
            lines = wrap_text(draw, text, font, int(width*.86))
            if (len(lines) <= max_lines and all(draw.textlength(line, font=font) <= width*.86 for line in lines)) or size <= 30:
                return font, lines, size
            size -= 4

    big, lines, size = fitted_lines(problem, 112 if portrait else 104, 3)
    subtitle = "லால் கிதாப் பரிகாரங்கள்" if is_lal_kitab else "பி கே பக்தி"
    small, sublines, subsize = fitted_lines(subtitle, 78 if portrait else 76, 1)
    line_h = int(size*1.45)
    sub_h = int(subsize*1.45)
    total = len(lines)*line_h + 55 + len(sublines)*sub_h
    y = int(height*(.72 if portrait else .62) - total/2)
    for line in lines:
        centered_text(draw, line, y, big, width, (255, 216, 85, 255), 5)
        y += line_h
    y += 12
    draw.rounded_rectangle((width*.35, y, width*.65, y+5), radius=2, fill=(255, 211, 112, 230))
    y += 43
    for line in sublines:
        centered_text(draw, line, y, small, width, (255, 250, 235, 255), 4)
        y += sub_h

    if portrait:
        image = add_short_thumbnail_logo(image)

    dest.parent.mkdir(parents=True, exist_ok=True)
    rgb = image.convert("RGB")
    rgb.save(dest, "PNG", optimize=True)
    result = {"file": dest.name, "text": [problem, subtitle], "width": width, "height": height}
    if portrait:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from cover_design import dhash, phash, write_cover_qc
        meta = {
            "cover_version": "am-legacy" if slot in AM_COVER_SLOTS else "legacy",
            "slot": slot,
            "hook": problem,
            "art": am_art.name if am_art is not None else Path(str(source)).name,
            "badge": True,
            "width": width,
            "height": height,
            "dhash": dhash(rgb),
            "phash": phash(rgb),
        }
        write_cover_qc(dest, meta)
        result["cover"] = meta
    return result

# --- End animated support ---


def render_text_overlay(
    text: str,
    width: int,
    height: int,
    dest: Path,
    *,
    position: str = "center",
) -> None:
    text = clean_caption(text)
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    tamil = contains_tamil(text)
    font_size = 64 if height > width else 52
    font = load_font(TAMIL_FONT_CANDIDATES if tamil else LATIN_FONT_CANDIDATES, font_size)
    max_width = int(width * 0.86)
    lines = wrap_text(draw, text.strip(), font, max_width)
    while font_size > 28 and any(draw.textlength(line, font=font) > max_width for line in lines):
        font_size -= 2
        font = load_font(TAMIL_FONT_CANDIDATES if tamil else LATIN_FONT_CANDIDATES, font_size)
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
    elif position == "lower":
        y = int(height * (0.75 if height > width else 0.88)) - block_height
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
        if tamil and re.search(r"[A-Za-z0-9&·—–•₹/+|%]", line):
            latin = load_font(LATIN_FONT_CANDIDATES, font_size)
            segments = mixed_segments(line, font, latin)
            total_width = sum(draw.textlength(part, font=f) for part, f in segments)
            x = (width-total_width)/2
            baseline = cursor_y + font.getmetrics()[0]
            for part, f in segments:
                draw.text((x, baseline), part, font=f, fill=(255,248,235,255),
                          stroke_width=3, stroke_fill=(20,12,8,230), anchor="ls")
                x += draw.textlength(part, font=f)
        else:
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



def mixed_segments(text: str, tamil_font, latin_font):
    if not contains_tamil(text):
        return [(text, latin_font)]
    parts = re.findall(r"[A-Za-z0-9&·—–•₹/+|%]+(?:[./:@_%+?=&-][A-Za-z0-9&·—–•₹/+|%]*)*|[^A-Za-z0-9&·—–•₹/+|%]+", text)
    return [(part, latin_font if re.match(r"[A-Za-z0-9&·—–•₹/+|%]", part) else tamil_font) for part in parts]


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
        mode = "zoom-in"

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
    light_overlay: tuple[Path, Path] | None = None,
) -> None:
    if not image_path.is_file():
        raise RenderError(f"Scene media not found: {image_path}")

    frames = max(1, int(round(duration * FPS)))
    if is_video_file(image_path):
        inputs = ["-stream_loop", "-1", "-i", str(image_path)]
        base = (
            f"setpts=PTS-STARTPTS,fps={FPS},"
            f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={width}:{height},setsar=1,format=rgb24"
        )
    else:
        # Decode through Pillow so JPEG full-range metadata cannot leak into the video.
        normalized = dest.with_suffix(".source.png")
        with Image.open(image_path) as im:
            from PIL import ImageOps
            cover_resize(ImageOps.exif_transpose(im), width, height).save(normalized, "PNG")
        inputs = ["-i", str(normalized)]
        base = ken_burns_filter(width, height, duration, motion) + ",format=rgb24"

    filter_parts = [f"[0:v]{base},setpts=PTS-STARTPTS[base]"]
    current = "base"
    next_index = 1

    if light_overlay is not None:
        sparkles, leak = light_overlay
        inputs += ["-loop", "1", "-framerate", str(FPS), "-i", str(leak)]
        filter_parts.append(f"[{next_index}:v]format=rgba,fade=t=in:st=0:d=0.5:alpha=1[leak]")
        filter_parts.append(f"[{current}][leak]overlay=0:0:shortest=1:format=rgb[lit]")
        current = "lit"
        next_index += 1

        inputs += ["-loop", "1", "-framerate", str(FPS), "-i", str(sparkles)]
        speed = max(20, int(height * .045))
        filter_parts.append(
            f"[{next_index}:v]format=rgba,crop={width}:{height}:x=0:y='mod(t*{speed},{height})'[sparks]"
        )
        filter_parts.append(f"[{current}][sparks]overlay=0:0:shortest=1:format=rgb[sparkled]")
        current = "sparkled"
        next_index += 1

    if overlay_png is not None:
        inputs += ["-loop", "1", "-framerate", str(FPS), "-i", str(overlay_png)]
        fade_out = max(0.0, duration - .25)
        filter_parts.append(
            f"[{next_index}:v]format=rgba,fade=t=in:st=0:d=0.22:alpha=1,"
            f"fade=t=out:st={fade_out:.3f}:d=0.25:alpha=1[txt]"
        )
        filter_parts.append(
            f"[{current}][txt]overlay=x=0:y='if(lt(t,0.3),18*(1-t/0.3),0)':shortest=1:format=rgb[withtxt]"
        )
        current = "withtxt"
        next_index += 1

    if badge_png is not None:
        inputs += ["-loop", "1", "-framerate", str(FPS), "-i", str(badge_png)]
        filter_parts.append(f"[{next_index}:v]format=rgba[badge]")
        filter_parts.append(f"[{current}][badge]overlay=0:0:shortest=1:format=rgb[withbadge]")
        current = "withbadge"

    filter_parts.append(f"[{current}]{NORMALIZE},fps={FPS}[vout]")
    cmd = [
        "ffmpeg", "-y", *inputs,
        "-filter_complex", ";".join(filter_parts),
        "-map", "[vout]", "-frames:v", str(frames),
        *encode_args(), str(dest),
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
    filters = [
        f"[{i}:v]setpts=PTS-STARTPTS,fps={FPS},settb=1/{FPS}[n{i}]"
        for i in range(len(clips))
    ]
    current = "[n0]"
    timeline = durations[0]
    if crossfade <= 0:
        filters.append("".join(f"[n{i}]" for i in range(len(clips))) + f"concat=n={len(clips)}:v=1:a=0[joined]")
        current = "[joined]"
    else:
        glows = []
        for index in range(1, len(clips)):
            offset = max(0.0, timeline-crossfade)
            out = f"[xf{index}]"
            chosen = "dissolve" if transition == "fade" and index % 3 == 0 else transition
            filters.append(
                f"{current}[n{index}]xfade=transition={chosen}:duration={crossfade:.6f}:offset={offset:.6f}{out}"
            )
            current = out
            mid = offset + crossfade/2
            half = crossfade/2
            glows.append(f"if(between(t,{offset:.6f},{offset+crossfade:.6f}),0.045*(1-abs(t-{mid:.6f})/{half:.6f}),0)")
            timeline += durations[index]-crossfade
        filters.append(f"{current}eq=brightness='{'+'.join(glows)}':eval=frame[glowing]")
        current = "[glowing]"
    filters.append(f"{current}{NORMALIZE},fps={FPS}[vout]")
    run([
        "ffmpeg","-y",*inputs,"-filter_complex",";".join(filters),
        "-map","[vout]",*encode_args(),str(dest)
    ])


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
        "-vf",
        NORMALIZE,
        "-color_range",
        "tv",
        "-colorspace",
        "bt709",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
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
        "limited_color_range": bool(video and video.get("color_range") == "tv"),
        "square_pixels": bool(video and video.get("sample_aspect_ratio") in {"1:1", None}),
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
        "color_range": None if video is None else video.get("color_range"),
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



# --- Shorts opening cover frame (Tamil + BK Bhakti logo thumbnail) ---
# YouTube Shorts on mobile ignore API-uploaded custom thumbnails and show a frame
# from the video, so every 9:16 Short starts with its own thumbnail held on screen.
# Long 16:9 videos keep a separate uploaded custom thumbnail and are never changed.
OPENING_COVER_REQUESTED_SECONDS = 0.35
# 0.35s is 10.5 frames at 30 fps. Use 11 frames (0.3667s) so the cover is still on
# screen at 0.35s and the cut lands exactly on a frame boundary.
OPENING_COVER_FRAMES = math.ceil(OPENING_COVER_REQUESTED_SECONDS * FPS - 1e-9)
OPENING_COVER_SECONDS = OPENING_COVER_FRAMES / FPS
SHORTS_MAX_SECONDS = 60.0


def _job_flag(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in {"0", "false", "no", "off", ""}
    return bool(value)


def wants_opening_cover(job: dict[str, Any], fmt_name: str, width: int, height: int) -> bool:
    is_short = fmt_name == "short" or width < height
    if fmt_name == "long" or width >= height or not is_short:
        return False
    flag = job.get("include_opening_thumbnail", job.get("includeOpeningThumbnail"))
    return _job_flag(flag, True)


def prepend_opening_cover(
    video_path: Path,
    thumbnail_path: Path,
    *,
    width: int,
    height: int,
    audio_bitrate: str,
    dest: Path,
) -> None:
    """Put OPENING_COVER_FRAMES of the thumbnail in front of the finished video.

    The picture (including burned-in captions) and the voiceover are both delayed by
    exactly the same cover length, so narration starts only after the cover and every
    caption stays locked to the words it belongs to. Nothing from the voiceover is cut.
    """
    if not thumbnail_path.is_file():
        raise RenderError(f"Short thumbnail missing for opening cover: {thumbnail_path}")
    delay_samples = round(OPENING_COVER_SECONDS * AUDIO_RATE)
    filters = [
        f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={width}:{height},setsar=1,fps={FPS},trim=end_frame={OPENING_COVER_FRAMES},"
        f"setpts=PTS-STARTPTS,{NORMALIZE}[cover]",
        f"[1:v]fps={FPS},setpts=PTS-STARTPTS,{NORMALIZE}[main]",
        "[cover][main]concat=n=2:v=1:a=0[v]",
        f"[1:a]aformat=sample_fmts=fltp:sample_rates={AUDIO_RATE}:channel_layouts=stereo,"
        f"adelay=delays={delay_samples}S:all=1,asetpts=PTS-STARTPTS[a]",
    ]
    run([
        "ffmpeg", "-y",
        "-loop", "1", "-framerate", str(FPS), "-i", str(thumbnail_path),
        "-i", str(video_path),
        "-filter_complex", ";".join(filters),
        "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18",
        *COLOR_ARGS,
        "-r", str(FPS),
        "-c:a", "aac", "-b:a", audio_bitrate,
        "-ar", str(AUDIO_RATE), "-ac", str(AUDIO_CHANNELS),
        "-movflags", "+faststart",
        str(dest),
    ])


def apply_short_opening_cover(job_path: Path, report: dict[str, Any]) -> dict[str, Any]:
    job = load_job(job_path.resolve())
    fmt_name = str(report.get("format") or normalize_format(str(job.get("format") or "short")))
    width = int(report.get("width") or FORMATS[fmt_name]["width"])
    height = int(report.get("height") or FORMATS[fmt_name]["height"])
    output_path = Path(str(report["file"]))
    if not wants_opening_cover(job, fmt_name, width, height):
        report["opening_thumbnail"] = {
            "enabled": False,
            "reason": "long 16:9 videos use a separate uploaded thumbnail"
            if (fmt_name == "long" or width >= height)
            else "include_opening_thumbnail is false",
        }
        write_json(output_path.with_suffix(".qc.json"), report)
        return report

    thumbnail_path = output_path.with_name(output_path.stem + "-thumb.png")
    content_duration = media_duration(output_path)
    if content_duration + OPENING_COVER_SECONDS > SHORTS_MAX_SECONDS + 0.05:
        report["opening_thumbnail"] = {
            "enabled": False,
            "reason": "opening cover would exceed the 60 second Shorts limit",
            "content_duration": round(content_duration, 3),
        }
        write_json(output_path.with_suffix(".qc.json"), report)
        print("Skipping Shorts opening cover because it would exceed 60 seconds.", flush=True)
        return report
    trimmed_tail = 0.0
    if content_duration + OPENING_COVER_SECONDS > SHORTS_MAX_SECONDS + 0.05:
        # Never ship a Short without its opening cover (12 Jan 8 AM had none).
        # Shorten the tail by exactly the overflow, keeping audio and video aligned.
        overflow = content_duration + OPENING_COVER_SECONDS - SHORTS_MAX_SECONDS + 0.05
        keep = content_duration - overflow
        trimmed = output_path.with_name(output_path.stem + ".tail-trim.mp4")
        run([
            "ffmpeg", "-y", "-i", str(output_path), "-t", f"{keep:.3f}",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", *COLOR_ARGS,
            "-c:a", "aac", "-b:a", str(FORMATS[fmt_name]["audio_bitrate"]),
            "-movflags", "+faststart", str(trimmed),
        ])
        trimmed.replace(output_path)
        trimmed_tail = round(overflow, 3)
        content_duration = media_duration(output_path)
        print(f"Trimmed {trimmed_tail:.3f}s from the Short tail so the opening cover fits within 60 seconds.", flush=True)
    tmp_dest = output_path.with_name(output_path.stem + ".opening-cover.mp4")
    try:
        prepend_opening_cover(
            output_path,
            thumbnail_path,
            width=width,
            height=height,
            audio_bitrate=str(FORMATS[fmt_name]["audio_bitrate"]),
            dest=tmp_dest,
        )
        tmp_dest.replace(output_path)
    finally:
        if tmp_dest.exists():
            tmp_dest.unlink()

    expected = report.get("expected_duration")
    expected_total = (float(expected) if expected is not None else content_duration) + OPENING_COVER_SECONDS
    refreshed = qc_report(
        output_path,
        expected_width=width,
        expected_height=height,
        expected_duration=expected_total,
        expected_audio_bitrate=str(FORMATS[fmt_name]["audio_bitrate"]),
    )
    refreshed["checks"]["shorts_within_60s"] = float(refreshed["duration"]) <= SHORTS_MAX_SECONDS + 0.05
    refreshed["ok"] = all(refreshed["checks"].values())
    for key, value in report.items():
        if key not in refreshed:
            refreshed[key] = value
    refreshed["opening_thumbnail"] = {
        "enabled": True,
        "thumbnail": thumbnail_path.name,
        "frames": OPENING_COVER_FRAMES,
        "seconds": round(OPENING_COVER_SECONDS, 6),
        "requested_seconds": OPENING_COVER_REQUESTED_SECONDS,
        "audio_shift_seconds": round(OPENING_COVER_SECONDS, 6),
        "caption_shift_seconds": round(OPENING_COVER_SECONDS, 6),
        "content_duration": round(content_duration, 3),
        "tail_trimmed_seconds": trimmed_tail,
    }
    cover_meta_path = thumbnail_path.with_name(thumbnail_path.stem + ".cover.json")
    if cover_meta_path.is_file():
        try:
            refreshed["cover"] = json.loads(cover_meta_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    write_json(output_path.with_suffix(".qc.json"), refreshed)
    print(
        f"Shorts opening cover: {OPENING_COVER_FRAMES} frames "
        f"({OPENING_COVER_SECONDS:.4f}s) of {thumbnail_path.name} prepended; "
        f"voiceover and captions shifted by the same amount."
    )
    print_qc(refreshed)
    if not refreshed["ok"]:
        raise RenderError(f"QC failed after adding the Shorts opening cover: {output_path}")
    return refreshed


def render_job(job_path: Path, output_dir: Path | None = None) -> dict[str, Any]:
    report = _render_job_content(job_path, output_dir)
    return apply_short_opening_cover(job_path, report)


def _render_job_content(job_path: Path, output_dir: Path | None = None) -> dict[str, Any]:
    require_tools()
    job_path = job_path.resolve()
    job = load_job(job_path)
    if job.get("synced"):
        from synced_video import render_synced_job
        return render_synced_job(sys.modules[__name__], job_path, job, output_dir)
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

    scenes = [dict(scene) if isinstance(scene, dict) else scene for scene in scenes]
    show_outro = bool(job.get("showWebsiteOutro", job.get("show_website_outro", True)))
    outro_duration = 0.0
    if show_outro:
        requested = float(job.get("website_outro_seconds", 6.0))
        outro_duration = min(6.0, max(5.0, requested))
        # Preserve the length of very short smoke-test and sample jobs.
        if total_duration < 12:
            outro_duration = max(1.0 / FPS, total_duration * .5)
        outro_duration = round(outro_duration * FPS) / FPS
        # Replace the old final website-only caption with the actual website showcase.
        if len(scenes) > 1 and isinstance(scenes[-1], dict):
            last_text = scene_overlay_text(scenes[-1], job).strip().lower()
            if last_text in {"bkbhakti.com", "www.bkbhakti.com", "https://bkbhakti.com"}:
                scenes.pop()

    default_crossfade = 0.6 if fmt_name == "long" else 0.4
    crossfade = float(job.get("crossfade_seconds", default_crossfade))
    crossfade = max(0.0, min(crossfade, 1.5))
    main_duration = total_duration - outro_duration if show_outro else total_duration
    shortest = min(main_duration / max(1, len(scenes)), outro_duration if show_outro else total_duration)
    crossfade = min(crossfade, max(0.0, shortest / 3))
    crossfade = round(crossfade * FPS) / FPS
    if len(scenes) == 1 and not show_outro:
        crossfade = 0.0
    transition = str(job.get("transition") or "fade")
    if not re.fullmatch(r"[a-z]+", transition):
        raise RenderError(f"Unsupported transition: {transition}")

    website_badge = bool(job.get("website_badge", True))
    ken_burns_default = job.get("ken_burns", True)
    durations = plan_scene_durations(scenes, main_duration, crossfade)
    durations = [max(1, round(d * FPS)) / FPS for d in durations]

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

        light_overlay = make_light_overlay(width, height, tmp_dir)
        clips: list[Path] = []
        scene_report: list[dict[str, Any]] = []
        thumbnail_source: Path | None = None
        cycle = ["zoom-in", "pan-right", "zoom-out", "pan-left"]

        # parallel-scenes-v1
        def render_one(index, scene):
            thumbnail_source = None
            scene_report = []
            if not isinstance(scene, dict):
                raise RenderError(f"Scene {index} must be an object.")
            video_ref = scene.get("video") or scene.get("videoUrl") or scene.get("video_url") or scene.get("clip")
            image_ref = scene.get("image") or scene.get("imageUrl") or scene.get("image_url")
            if not video_ref and not image_ref:
                generic = scene.get("src") or scene.get("asset")
                if generic:
                    image_ref = generic
            if not video_ref and not image_ref:
                raise RenderError(f"Scene {index} must include an image or video.")

            motion: dict[str, Any]
            supplied_motion = scene.get("ken_burns", ken_burns_default)
            if isinstance(supplied_motion, dict) and str(supplied_motion.get("mode") or supplied_motion.get("zoom") or "") not in {"off","none","static"}:
                motion = dict(supplied_motion)
                motion["zoom_end"] = max(1.10, float(motion.get("zoom_end", 1.12)))
                # Legacy hub jobs only alternated zooms; vary those with lateral pans.
                if job.get("series") == "8am-lal-kitab" or "mode" not in motion:
                    motion["mode"] = cycle[index % len(cycle)]
            else:
                motion = {"mode": cycle[index % len(cycle)], "zoom_end": 1.12}

            overlay_text = clean_caption(scene_overlay_text(scene, job))
            overlay_png = None
            if overlay_text:
                overlay_png = tmp_dir / f"overlay-{index}.png"
                position = str(scene.get("overlay_position") or job.get("overlay_position") or "center")
                render_text_overlay(overlay_text, width, height, overlay_png, position=position)

            clip_path = tmp_dir / f"scene-{index:02d}.mp4"
            refs = []
            if video_ref:
                refs.append(("video", str(video_ref)))
            if image_ref:
                refs.append(("image", str(image_ref)))
            errors = []
            rendered = False
            for attempt, (kind, ref) in enumerate(refs):
                try:
                    media = resolve_media(ref, job_dir, tmp_dir, f"{index}-{attempt}")
                    if kind == "video" and not is_video_file(media):
                        raise RenderError(f"Scene {index} video is not a supported video file: {media.name}")
                    print(f"Rendering scene {index + 1}/{len(scenes)} ({durations[index]:.2f}s) from {media.name}")
                    render_scene_clip(
                        image_path=media, duration=durations[index], width=width, height=height,
                        motion=motion, overlay_png=overlay_png, badge_png=badge_png,
                        dest=clip_path, light_overlay=light_overlay,
                    )
                    if thumbnail_source is None:
                        thumbnail_source = media
                    scene_report.append({
                        "scene": index, "type": "video" if is_video_file(media) else "image",
                        "provider": scene.get("video_provider") if kind == "video" else "FFmpeg",
                        "fallback_errors": errors,
                    })
                    rendered = True
                    break
                except (RenderError, OSError, ValueError) as exc:
                    errors.append(str(exc)[:500])
                    print(f"Scene {index + 1} media failed: {str(exc)[:500]}", file=sys.stderr)
            if not rendered:
                try:
                    media, how = fallback_scene_media(index, tmp_dir, width, height)
                    print(f"Scene {index + 1} using {how} after media failure", file=sys.stderr, flush=True)
                    render_scene_clip(
                        image_path=media, duration=durations[index], width=width, height=height,
                        motion=motion, overlay_png=overlay_png, badge_png=badge_png,
                        dest=clip_path, light_overlay=light_overlay,
                    )
                    scene_report.append({"scene": index, "type": "fallback", "provider": how, "fallback_errors": errors})
                    rendered = True
                except Exception as exc:
                    errors.append("fallback: " + str(exc)[:300])
            if not rendered:
                raise RenderError(f"Scene {index} could not be rendered: " + " | ".join(errors))
            return clip_path, thumbnail_source, scene_report


        for _i, _scene in enumerate(scenes):
            if not isinstance(_scene, dict):
                continue
            for _key in ("video", "videoUrl", "video_url", "clip", "image", "imageUrl", "image_url", "src", "asset"):
                _ref = _scene.get(_key)
                if isinstance(_ref, str) and _ref.startswith("https://"):
                    try:
                        resolve_media(_ref, job_dir, tmp_dir, f"prefetch-{_i}-{_key}")
                    except Exception as _exc:
                        print(f"Prefetch scene {_i + 1} {_key} failed: {str(_exc)[:200]}", file=sys.stderr, flush=True)
        from concurrent.futures import ThreadPoolExecutor
        workers = 2 if fmt_name == "long" else 2
        with ThreadPoolExecutor(max_workers=workers) as pool:
            rendered_scenes = list(pool.map(lambda pair: render_one(pair[0], pair[1]), list(enumerate(scenes))))
        for clip_path, thumb, report in rendered_scenes:
            clips.append(clip_path)
            scene_report.extend(report)
            if thumbnail_source is None and thumb is not None:
                thumbnail_source = thumb

        if show_outro:
            outro = tmp_dir / "website-outro.mp4"
            screenshot = None
            if job.get("website_screenshot"):
                screenshot = resolve_media(str(job["website_screenshot"]), job_dir, tmp_dir, "website")
            print(f"Rendering bkbhakti.com website outro ({outro_duration:.2f}s)")
            render_website_outro(width, height, outro_duration + crossfade, outro, tmp_dir, screenshot)
            clips.append(outro)
            durations.append(outro_duration + crossfade)

        assembled = tmp_dir / "assembled.mp4"
        assemble_video(clips, durations, crossfade, transition, assembled)
        mux_audio(assembled, audio_path, total_duration, str(fmt["audio_bitrate"]), output_path)

        assert thumbnail_source is not None
        thumbnail_path = output_path.with_name(output_path.stem + "-thumb.png")
        thumb_source = thumbnail_source
        if job.get("thumbnail_image"):
            thumb_source = resolve_media(str(job["thumbnail_image"]), job_dir, tmp_dir, "thumbnail")
        elif isinstance(scenes[0], dict) and scenes[0].get("image"):
            try:
                thumb_source = resolve_media(str(scenes[0]["image"]), job_dir, tmp_dir, "thumbnail")
            except (RenderError, OSError, ValueError):
                thumb_source = thumbnail_source
        thumbnail = render_thumbnail(job, thumb_source, width, height, thumbnail_path)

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
    report["website_outro"] = {
        "enabled": show_outro,
        "duration": outro_duration,
        "source": "assets/bkbhakti-mobile-home.png" if not job.get("website_screenshot") else str(job["website_screenshot"]),
    }
    report["scenes"] = scene_report
    report["thumbnail"] = thumbnail
    write_json(qc_path, report)
    # The existing workflow uploads *.qc.json. Carry the PNG in a separate report
    # so the hub can retrieve it without changing workflow permissions.
    thumbnail_transport = output_path.with_name(output_path.stem + ".thumbnail.qc.json")
    write_json(thumbnail_transport, {
        "file": thumbnail_path.name,
        "mime": "image/png",
        "text": thumbnail["text"],
        "cover": thumbnail.get("cover"),
        "base64": base64.b64encode(thumbnail_path.read_bytes()).decode("ascii"),
    })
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


def _unrelated_to_current_push(job: str) -> bool:
    import os
    import json

    if os.environ.get("GITHUB_EVENT_NAME") != "push":
        return False
    try:
        with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
            event = json.load(f)
        before = str(event.get("before") or "")
        after = str(event.get("after") or "")
        if not before or set(before) == {"0"} or not after:
            return False
        result = subprocess.run(
            ["git", "diff", "--name-only", before, after, "--", "jobs"],
            check=True, capture_output=True, text=True,
        )
        changed = {line.strip() for line in result.stdout.splitlines() if line.strip().endswith(".json")}
        return bool(changed) and Path(job).as_posix() not in changed
    except Exception:
        return False


def _unrelated_to_current_push(job: str) -> bool:
    import os
    import json

    if os.environ.get("GITHUB_EVENT_NAME") != "push":
        return False
    try:
        with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
            event = json.load(f)
        before = str(event.get("before") or "")
        after = str(event.get("after") or "")
        if not before or set(before) == {"0"} or not after:
            return False
        result = subprocess.run(
            ["git", "diff", "--name-only", before, after, "--", "jobs"],
            check=True, capture_output=True, text=True,
        )
        changed = {line.strip() for line in result.stdout.splitlines() if line.strip().endswith(".json")}
        return bool(changed) and Path(job).as_posix() not in changed
    except Exception:
        return False


def synthesize_long_voice(job_path: Path) -> None:
    """Free edge-tts voiceover for long videos. Writes WAV bytes as output/<stem>.mp4 so the existing artifact upload keeps it."""
    import json
    import subprocess
    import sys
    job = json.loads(job_path.read_text(encoding="utf-8"))
    script = str(job.get("script") or "").strip()
    if not script:
        raise RenderError("long_voice job has no script")
    voice = str(job.get("voice") or "ta-IN-ValluvarNeural")
    out_dir = Path("output")
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = job_path.stem
    mp3 = out_dir / (stem + ".mp3")
    wav = out_dir / (stem + ".wav")
    carrier = out_dir / (stem + ".mp4")
    try:
        import edge_tts  # noqa: F401
    except Exception:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "edge-tts"], check=False)
    # Split long narration so one request stays within the service limit.
    parts = []
    buf = ""
    for sentence in script.replace(chr(10), " ").split("."):
        sentence = sentence.strip()
        if not sentence:
            continue
        piece = sentence + "."
        if buf and len(buf) + len(piece) > 1800:
            parts.append(buf)
            buf = piece
        else:
            buf = (buf + " " + piece).strip()
    if buf:
        parts.append(buf)
    wavs = []
    for i, part in enumerate(parts):
        part_mp3 = out_dir / f"{stem}-{i}.mp3"
        part_wav = out_dir / f"{stem}-{i}.wav"
        subprocess.run(["edge-tts", "--voice", voice, "--rate=+30%", "--text", part, "--write-media", str(part_mp3)], check=True)
        subprocess.run(["ffmpeg", "-y", "-i", str(part_mp3), "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(part_wav)], check=True)
        wavs.append(part_wav)
    if len(wavs) == 1:
        wavs[0].replace(wav)
    else:
        listing = out_dir / (stem + "-concat.txt")
        listing.write_text(chr(10).join("file " + chr(39) + w.name + chr(39) for w in wavs) + chr(10), encoding="utf-8")
        subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(wav)], check=True, cwd=out_dir)
    carrier.write_bytes(wav.read_bytes())
    print(f"long_voice wrote {carrier} bytes={carrier.stat().st_size}", flush=True)


def _unrelated_to_current_push(job: str) -> bool:
    import os
    import json

    if os.environ.get("GITHUB_EVENT_NAME") != "push":
        return False
    try:
        with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
            event = json.load(f)
        before = str(event.get("before") or "")
        after = str(event.get("after") or "")
        if not before or set(before) == {"0"} or not after:
            return False
        result = subprocess.run(
            ["git", "diff", "--name-only", before, after, "--", "jobs"],
            check=True, capture_output=True, text=True,
        )
        changed = {line.strip() for line in result.stdout.splitlines() if line.strip().endswith(".json")}
        return bool(changed) and Path(job).as_posix() not in changed
    except Exception:
        return False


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
        if _unrelated_to_current_push(job):
            print(f"Skipping unchanged manifest: {job}", flush=True)
            return 0
        job_path = Path(job)
        try:
            import json as _json
            payload = _json.loads(job_path.read_text(encoding="utf-8"))
        except Exception:
            payload = {}
        if isinstance(payload, dict) and payload.get("kind") == "long_voice":
            synthesize_long_voice(job_path)
            return 0
        render_job(job_path)
        return 0
    except RenderError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1



# long-voice-v3: uses the installed edge-tts CLI, as the working legacy voice job did.
# long-voice-v2: preserve full-quality audio while returning a small timing WAV to the hub.
def synthesize_long_voice(job_path: Path) -> None:
    import asyncio
    import json
    import subprocess
    import sys
    import wave

    job = json.loads(job_path.read_text(encoding="utf-8"))
    script = str(job.get("script") or "").strip()
    if not script:
        raise RenderError("long_voice job has no script")
    voice = str(job.get("voice") or "ta-IN-ValluvarNeural")
    import shutil
    import tempfile

    edge_cli = shutil.which("edge-tts")
    edge_command = [edge_cli] if edge_cli else None
    if not edge_command:
        target_dir = Path(tempfile.mkdtemp(prefix="edge-tts-"))
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--target", str(target_dir), "edge-tts"], check=True)
        edge_command = [sys.executable, "-c", "import sys, runpy; sys.path.insert(0, sys.argv.pop(1)); sys.argv[0] = 'edge-tts'; runpy.run_module('edge_tts', run_name='__main__')", str(target_dir)]

    out_dir = Path("output")
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = job_path.stem
    work = out_dir / (stem + "-work")
    work.mkdir(parents=True, exist_ok=True)

    words = script.split()
    parts = []
    current = ""
    for word in words:
        if current and len(current) + len(word) + 1 > 1400:
            parts.append(current)
            current = word
        else:
            current = (current + " " + word).strip()
        if len(current) > 900 and word.endswith((".", "!", "?", "।")):
            parts.append(current)
            current = ""
    if current:
        parts.append(current)

    async def build():
        sem = asyncio.Semaphore(3)
        async def one(i, part):
            async with sem:
                dest = work / ("%03d.mp3" % i)
                last = None
                for attempt in range(3):
                    try:
                        selected = voice if attempt < 2 else "ta-IN-PallaviNeural"
                        text_path = work / ("%03d.txt" % i)
                        text_path.write_text(part, encoding="utf-8")
                        await asyncio.to_thread(subprocess.run, edge_command + [
                            "--voice", selected, "--rate=+30%", "--file", str(text_path), "--write-media", str(dest)
                        ], check=True, timeout=180)
                        if dest.stat().st_size < 100:
                            raise RuntimeError("empty edge-tts audio")
                        wavpart = work / ("%03d.wav" % i)
                        await asyncio.to_thread(subprocess.run, [
                            "ffmpeg", "-v", "error", "-y", "-i", str(dest),
                            "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(wavpart)
                        ], check=True)
                        return wavpart
                    except Exception as exc:
                        last = exc
                        await asyncio.sleep(2 * (attempt + 1))
                raise RenderError("edge-tts failed for part %d: %s" % (i, last))
        return await asyncio.gather(*(one(i, p) for i, p in enumerate(parts)))

    wavs = asyncio.run(build())
    joined = work / "joined.wav"
    with wave.open(str(joined), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(24000)
        for p in wavs:
            with wave.open(str(p), "rb") as source:
                while True:
                    data = source.readframes(65536)
                    if not data:
                        break
                    target.writeframes(data)

    with wave.open(str(joined), "rb") as source:
        duration = source.getnframes() / float(source.getframerate())

    full = out_dir / (stem + "-full.mp4")
    subprocess.run([
        "ffmpeg", "-v", "error", "-y", "-i", str(joined),
        "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", str(full)
    ], check=True)

    # 500 Hz timing proxy: retain speech/silence information without sending 50 MB through the Worker.
    import array
    proxy = out_dir / (stem + ".mp4")
    with wave.open(str(joined), "rb") as source, wave.open(str(proxy), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(500)
        while True:
            data = source.readframes(48000)
            if not data:
                break
            samples = array.array("h")
            samples.frombytes(data)
            reduced = array.array("h")
            for i in range(0, len(samples), 48):
                block = samples[i:i+48]
                rms = int((sum(x * x for x in block) / len(block)) ** 0.5)
                reduced.append(min(32767, rms) if (i // 48) % 2 == 0 else -min(32767, rms))
            target.writeframes(reduced.tobytes())

    print("long_voice v2 wrote %s duration=%.3f full_bytes=%d" % (stem, duration, full.stat().st_size), flush=True)


_long_voice_v2_original_render = _render_job_content

def _render_job_content(job_path: Path, output_dir: Path | None = None) -> dict[str, Any]:
    import json
    import subprocess
    import urllib.request

    original_path = Path(job_path)
    job = json.loads(original_path.read_text(encoding="utf-8"))
    url = str(job.get("audio") or "")
    if url.startswith("https://github.com/bkbhaktimail-wq/bk-bhakti-render/releases/download/hub-assets-audio/"):
        dest = REPO_ROOT / "samples" / (original_path.stem + "-external-voice.wav")
        dest.parent.mkdir(parents=True, exist_ok=True)
        compressed = dest.with_suffix(".mp3")
        req = urllib.request.Request(url, headers={"User-Agent": "bhakti-hub-renderer"})
        with urllib.request.urlopen(req, timeout=120) as response, compressed.open("wb") as target:
            while True:
                data = response.read(1024 * 1024)
                if not data:
                    break
                target.write(data)
        subprocess.run([
            "ffmpeg", "-v", "error", "-y", "-i", str(compressed),
            "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(dest)
        ], check=True)
        job["audio"] = str(dest)
        # Keep the modified manifest beside the original so relative media paths still resolve.
        temp_job = original_path.with_name("." + original_path.stem + "-resolved.json")
        temp_job.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        try:
            return _long_voice_v2_original_render(temp_job, output_dir)
        finally:
            temp_job.unlink(missing_ok=True)
    return _long_voice_v2_original_render(job_path, output_dir)


# long-compression-v1: keep 16:9 long videos small enough for the hub to upload.
def compress_long_file(source: Path, dest: Path) -> None:
    source = Path(source)
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = dest.with_name(dest.stem + "-compressed.tmp.mp4")
    try:
        for bitrate in (1500, 1000):
            subprocess.run([
                "ffmpeg", "-y", "-v", "error", "-i", str(source),
                "-map", "0:v:0", "-map", "0:a:0",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-maxrate", str(bitrate) + "k", "-bufsize", str(bitrate * 2) + "k",
                *COLOR_ARGS, "-r", str(FPS),
                "-c:a", "copy", "-movflags", "+faststart", str(temp)
            ], check=True)
            if temp.is_file() and 0 < temp.stat().st_size <= 300 * 1024 * 1024:
                temp.replace(dest)
                return
        raise RenderError("Compressed long video is still too large for upload.")
    finally:
        if temp.exists():
            temp.unlink()

_compression_original_mux_audio = mux_audio

def mux_audio(video_path, audio_path, duration, audio_bitrate, dest):
    if duration >= 600:
        original_run = globals()["run"]
        def limited_run(cmd, *args, **kwargs):
            if isinstance(cmd, list) and "libx264" in cmd and "-maxrate" not in cmd:
                cmd = list(cmd)
                cmd[-1:-1] = ["-maxrate", "1500k", "-bufsize", "3000k"]
            return original_run(cmd, *args, **kwargs)
        globals()["run"] = limited_run
        try:
            return _compression_original_mux_audio(video_path, audio_path, duration, audio_bitrate, dest)
        finally:
            globals()["run"] = original_run
    return _compression_original_mux_audio(video_path, audio_path, duration, audio_bitrate, dest)

_compression_original_render_job = render_job

def render_job(job_path: Path, output_dir: Path | None = None) -> dict[str, Any]:
    report = _compression_original_render_job(job_path, output_dir)
    job = load_job(Path(job_path))
    output = Path(str(report.get("file") or ""))
    if job.get("format") == "long" and output.is_file() and output.stat().st_size > 300 * 1024 * 1024:
        compress_long_file(output, output)
        refreshed = qc_report(output, expected_width=int(report["width"]), expected_height=int(report["height"]),
                              expected_duration=report.get("expected_duration"),
                              expected_audio_bitrate=report.get("expected_audio_bitrate"))
        report.update(refreshed)
        write_json(output.with_suffix(".qc.json"), report)
        if not report["ok"]:
            raise RenderError("QC failed after compressing long video.")
    return report

def compress_existing_artifact(job_path: Path) -> None:
    import urllib.request
    import zipfile
    job = json.loads(Path(job_path).read_text(encoding="utf-8"))
    video_id = str(job["id"])
    if not re.fullmatch(r"video-[a-zA-Z0-9]+", video_id):
        raise RenderError("Invalid compression job id.")
    url = str(job["source_url"])
    if not url.startswith("https://hub.bkbhakti.com/api/render-artifact/"):
        raise RenderError("Invalid compression source.")
    output_dir = Path("output")
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="compress-existing-") as td:
        temp = Path(td)
        archive = temp / "artifact.zip"
        req = urllib.request.Request(url, headers={"User-Agent": "bhakti-hub-renderer"})
        with urllib.request.urlopen(req, timeout=120) as response, archive.open("wb") as out:
            shutil.copyfileobj(response, out, 1024 * 1024)
        names = [video_id + ".mp4", video_id + ".qc.json", video_id + ".thumbnail.qc.json"]
        with zipfile.ZipFile(archive) as z:
            for name in names:
                matches = [n for n in z.namelist() if Path(n).name == name]
                if not matches:
                    raise RenderError("Original artifact is missing " + name)
                with z.open(matches[0]) as src, (temp / name).open("wb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
        archive.unlink()
        output = output_dir / names[0]
        compress_long_file(temp / names[0], output)
        report = json.loads((temp / names[1]).read_text(encoding="utf-8"))
        refreshed = qc_report(output, expected_width=int(report["width"]), expected_height=int(report["height"]),
                              expected_duration=report.get("expected_duration"),
                              expected_audio_bitrate=report.get("expected_audio_bitrate"))
        if not report.get("ok"):
            refreshed["ok"] = False
        report.update(refreshed)
        write_json(output_dir / names[1], report)
        shutil.copyfile(temp / names[2], output_dir / names[2])
        print_qc(report)
        if not report["ok"]:
            raise RenderError("QC failed after compressing existing long video.")

_compression_original_main = main

def main(argv: list[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    parsed = build_parser().parse_args(args_list)
    candidate = getattr(parsed, "job_flag", None) or getattr(parsed, "job", None)
    if candidate and Path(candidate).is_file():
        try:
            payload = json.loads(Path(candidate).read_text(encoding="utf-8"))
        except Exception:
            payload = {}
        if isinstance(payload, dict) and payload.get("kind") == "cover_replace":
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from cover_replace import run_replace
            run_replace(Path(candidate))
            return 0
        if isinstance(payload, dict) and payload.get("kind") == "compress_artifact":
            if _unrelated_to_current_push(candidate):
                print("Skipping unchanged manifest: " + candidate, flush=True)
                return 0
            compress_existing_artifact(Path(candidate))
            return 0
    return _compression_original_main(argv)

if __name__ == "__main__":
    sys.exit(main())
