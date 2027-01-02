"""BK Bhakti Short cover standard v2 (cover-v2).

Unique, deity-specific 1080x1920 opening covers for Shorts:
- art chosen per video (job "cover_art" / "thumbnail_image"), never the first stock scene
- slot-specific palette, accent and layout, plus a seeded variant (crop focus, mirror, layout)
- 2-5 word complete Tamil hook; Tamil and digits are kept (digits are never dropped)
- official circular BK Bhakti badge (temple + "BK BHAKTI")
- writes cover metadata (hook, slot, art, badge, dHash, pHash) for the hub gate

Only Pillow (free) is required. Tamil shaping needs Pillow built with raqm, which the
render workflow already verifies.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

W, H = 1080, 1920
REPO_ROOT = Path(__file__).resolve().parent.parent
LOGO = REPO_ROOT / "assets" / "logo-512.jpg"
ART_DIR = REPO_ROOT / "assets" / "covers"

# Embedded in the repo so Tamil shaping never depends on the runner image.
FONT_CANDIDATES = [
    REPO_ROOT / "assets" / "fonts" / "NotoSansTamil-Bold.ttf",
    REPO_ROOT / "hyperframes-product" / "template" / "assets" / "fonts" / "NotoSansTamil-Bold.ttf",
    Path("/usr/share/fonts/truetype/noto/NotoSansTamil-Bold.ttf"),
    Path("/home/box/.fonts/NotoSansTamil-Bold.ttf"),
    Path("/usr/share/fonts/truetype/noto/NotoSansTamil-Regular.ttf"),
    Path("/usr/share/fonts/truetype/lohit-tamil/Lohit-Tamil.ttf"),
]

# slot: (pill label, base maroon, accent gold, default layout)
SLOTS: dict[str, tuple[str, tuple[int, int, int], tuple[int, int, int], str]] = {
    "rasi_2am": ("இன்றைய ராசி பலன்", (58, 8, 14), (255, 205, 92), "bottom"),
    "special_5am": ("காலை பக்தி சிறப்பு", (92, 14, 18), (255, 214, 110), "top"),
    "lal_kitab_8am": ("லால் கிதாப் பரிகாரம்", (70, 6, 10), (255, 196, 64), "bottom"),
    "ritual_2pm": ("வழிபாட்டு முறை", (48, 10, 30), (246, 200, 120), "bottom"),
    "product_5pm": ("இன்றைய பக்திப் பொருள்", (62, 8, 12), (255, 205, 92), "bottom"),
}
SLOT_TIMES = {"02:00": "rasi_2am", "05:00": "special_5am", "08:00": "lal_kitab_8am", "14:00": "ritual_2pm", "17:00": "product_5pm"}

TAMIL_MONTHS = ["ஜனவரி", "பிப்ரவரி", "மார்ச்", "ஏப்ரல்", "மே", "ஜூன்", "ஜூலை", "ஆகஸ்ட்", "செப்டம்பர்", "அக்டோபர்", "நவம்பர்", "டிசம்பர்"]
TAMIL_DAYS = ["திங்கள்", "செவ்வாய்", "புதன்", "வியாழன்", "வெள்ளி", "சனி", "ஞாயிறு"]

FALLBACK_HOOKS = {
    "rasi_2am": "இன்றைய ராசி பலன்",
    "special_5am": "காலை முருகன் அருள்",
    "lal_kitab_8am": "லால் கிதாப் பரிகாரம்",
    "ritual_2pm": "இன்றைய வழிபாட்டு முறை",
    "product_5pm": "இன்றைய பக்திப் பொருள்",
}


LATIN_FONT_CANDIDATES = [
    REPO_ROOT / "assets" / "fonts" / "DejaVuSans-Bold.ttf",
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
]


def latin_font_path() -> str:
    for p in LATIN_FONT_CANDIDATES:
        if p.is_file():
            return str(p)
    raise RuntimeError("No Latin bold font found for the BK Bhakti badge")


def font_path() -> str:
    for p in FONT_CANDIDATES:
        if p.is_file():
            return str(p)
    raise RuntimeError("No Tamil font found for cover rendering")


def seed_of(text: str) -> int:
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16)


def slot_of(job: dict[str, Any]) -> str:
    explicit = str(job.get("cover_slot") or job.get("slot_key") or "")
    if explicit in SLOTS:
        return explicit
    series = str(job.get("series") or "").lower()
    title = str(job.get("title") or "")
    if "lal" in series or "லால் கிதாப்" in title:
        return "lal_kitab_8am"
    if "rasi" in series or "ராசி" in title:
        return "rasi_2am"
    if "product" in series or "பொருள்" in title:
        return "product_5pm"
    if "ritual" in series:
        return "ritual_2pm"
    if "special" in series:
        return "special_5am"
    publish = str(job.get("publish_at") or job.get("publishAt") or "")
    m = re.search(r"T(\d\d:\d\d)", publish)
    if m:
        import datetime as _dt
        try:
            t = _dt.datetime.fromisoformat(publish.replace("Z", "+00:00"))
            ist = (t + _dt.timedelta(hours=5, minutes=30)).strftime("%H:%M")
            if ist in SLOT_TIMES:
                return SLOT_TIMES[ist]
        except ValueError:
            pass
    return "ritual_2pm"


def clean_hook(text: str) -> str:
    """Keep Tamil letters, signs, Tamil and ASCII digits. Drop URLs and Latin words."""
    text = re.sub(r"(?i)(?:https?://)?(?:www\.)?bkbhakti\.com\S*", " ", str(text or ""))
    text = re.sub(r"https?://\S+", " ", text)
    text = text.replace("பி கே பக்தி", " ")
    out = []
    for ch in text:
        if "\u0b80" <= ch <= "\u0bff" or ch.isdigit() or ch in " ?!":
            out.append(ch)
        else:
            out.append(" ")
    return re.sub(r"\s+", " ", "".join(out)).strip(" ?!")


def choose_hook(job: dict[str, Any], slot: str) -> tuple[str, bool]:
    candidates = [job.get("cover_hook"), job.get("thumbnail_problem"), job.get("thumb_phrase")]
    for c in candidates:
        if not c:
            continue
        value = re.split(r"[·|—–]|\s+-\s+", str(c))[0].replace("லால் கிதாப் பரிகாரங்கள்", "")
        hook = clean_hook(value)
        words = hook.split()
        if 2 <= len(words) <= 5:
            return hook, False
    return FALLBACK_HOOKS.get(slot, "இனிய தினசரி வழிபாடு"), True


def date_label(job: dict[str, Any]) -> str:
    if job.get("cover_date_label"):
        return str(job["cover_date_label"])
    raw = str(job.get("slot_date") or job.get("publish_at") or job.get("publishAt") or "")
    m = re.search(r"(\d{4})-(\d\d)-(\d\d)", raw)
    if not m:
        return ""
    import datetime as _dt
    try:
        d = _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if "T" in raw:
            t = _dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
            d = (t + _dt.timedelta(hours=5, minutes=30)).date()
    except ValueError:
        return ""
    return f"{d.day} {TAMIL_MONTHS[d.month - 1]} | {TAMIL_DAYS[d.weekday()]}க்கிழமை"


def _download_art(url: str) -> Path | None:
    import urllib.request
    name = url.rstrip("/").split("/")[-1].split("?")[0] or "cover-art"
    dest_dir = REPO_ROOT / "assets" / "covers"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / name
    if dest.is_file() and dest.stat().st_size > 1000:
        return dest
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "bhakti-hub-renderer"})
        with urllib.request.urlopen(req, timeout=120) as response:
            data = response.read()
        if len(data) < 1000:
            return None
        dest.write_bytes(data)
        return dest
    except Exception as exc:  # noqa: BLE001
        print(f"cover art download failed: {url}: {exc}", flush=True)
        return None


def resolve_art(job: dict[str, Any], job_dir: Path, fallback: Path | None) -> tuple[Path | None, str]:
    for key in ("cover_art", "thumbnail_image"):
        raw = job.get(key)
        if not raw:
            continue
        if str(raw).startswith("https://"):
            got = _download_art(str(raw))
            if got is not None:
                return got, got.name
            continue
        p = Path(str(raw))
        for cand in (p, job_dir / p, REPO_ROOT / p, ART_DIR / p.name):
            if cand.is_file():
                return cand, cand.name
    # No planned art: never pick another deity's art at random. The hub holds such slots.
    return None, ""


def cover_crop(im: Image.Image, w: int, h: int, focus_y: float, mirror: bool) -> Image.Image:
    im = ImageOps.exif_transpose(im).convert("RGB")
    if mirror:
        im = ImageOps.mirror(im)
    s = max(w / im.width, h / im.height)
    im = im.resize((round(im.width * s), round(im.height * s)), Image.Resampling.LANCZOS)
    left = (im.width - w) // 2
    top = int((im.height - h) * focus_y)
    return im.crop((left, top, left + w, top + h))


def gradient(size, top_rgba, bottom_rgba):
    w, h = size
    g = Image.new("RGBA", (1, h))
    for y in range(h):
        t = y / max(1, h - 1)
        g.putpixel((0, y), tuple(int(a + (b - a) * t) for a, b in zip(top_rgba, bottom_rgba)))
    return g.resize((w, h))


def badge(img: Image.Image, diameter: int = 176, margin: int = 56) -> None:
    if not LOGO.is_file():
        raise RuntimeError("Official BK Bhakti logo is missing: assets/logo-512.jpg")
    logo = Image.open(LOGO).convert("RGB")
    diff = ImageChops.difference(logo, Image.new("RGB", logo.size, (255, 255, 255))).convert("L")
    bb = diff.point(lambda v: 255 if v > 35 else 0).getbbox()
    if bb:
        logo = logo.crop(bb)
    sc = 3
    size = diameter * sc
    b = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bd = ImageDraw.Draw(b)
    ring = int(diameter * 0.035) * sc
    bd.ellipse((0, 0, size - 1, size - 1), fill=(232, 184, 72, 255))
    bd.ellipse((ring, ring, size - 1 - ring, size - 1 - ring), fill=(255, 255, 255, 255))
    limit = round(size * 0.74)
    r = min(limit / logo.width, limit / logo.height)
    logo = logo.resize((round(logo.width * r), round(logo.height * r)), Image.Resampling.LANCZOS)
    b.paste(logo, ((size - logo.width) // 2, (size - logo.height) // 2))
    b = b.resize((diameter, diameter), Image.Resampling.LANCZOS)
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).ellipse((W - diameter - margin + 6, margin + 8, W - margin + 6, margin + diameter + 8), fill=(0, 0, 0, 150))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(10)))
    img.alpha_composite(b, (W - diameter - margin, margin))
    # Name plate under the emblem so "BK Bhakti" is readable at phone size.
    d = ImageDraw.Draw(img)
    lf = ImageFont.truetype(latin_font_path(), 46)
    text = "BK Bhakti"
    tw = d.textlength(text, font=lf)
    cx = W - margin - diameter / 2
    pw = max(tw + 44, diameter + 20)
    y0 = margin + diameter + 12
    d.rounded_rectangle((cx - pw / 2, y0, cx + pw / 2, y0 + 66), radius=33, fill=(255, 250, 238, 245), outline=(232, 184, 72, 255), width=4)
    d.text((cx, y0 + 33), text, font=lf, fill=(110, 12, 16, 255), anchor="mm")


ALT_LABELS = {
    "rasi_2am": ["இன்றைய பலன்", "ராசி பலன்"],
    "special_5am": ["காலை தரிசனம்", "பக்தி சிறப்பு"],
    "lal_kitab_8am": ["லால் கிதாப்", "பரிகார வழிகாட்டி"],
    "ritual_2pm": ["வழிபாட்டு முறை", "இன்றைய வழிபாடு", "பக்தி வழிகாட்டி"],
    "product_5pm": ["பக்திப் பொருள்", "இன்றைய தேர்வு"],
}


def _norm(t: str) -> str:
    return re.sub(r"\s+", "", str(t or ""))


def distinct_label(label: str, hook: str, slot: str) -> str:
    """The small label above the title must never repeat the title."""
    h = _norm(hook)
    def repeats(l: str) -> bool:
        n = _norm(l)
        return bool(n) and bool(h) and (n in h or h in n)
    if not repeats(label):
        return label
    for alt in ALT_LABELS.get(slot, []):
        if not repeats(alt):
            return alt
    return ""


def fit_font(draw, text, path, start, max_w):
    size = start
    while size > 40:
        f = ImageFont.truetype(path, size)
        if draw.textlength(text, font=f) <= max_w:
            return f
        size -= 4
    return ImageFont.truetype(path, size)


def split_lines(words: list[str]) -> list[str]:
    if len(words) == 3:
        return [words[0], " ".join(words[1:])]
    return [" ".join(words[i:i + 2]) for i in range(0, len(words), 2)]


def render_cover_v2(job: dict[str, Any], art_path: Path, dest: Path, *, product_panel: bool = False) -> dict[str, Any]:
    slot = slot_of(job)
    label, base, accent, layout = SLOTS[slot]
    variant = int(job.get("cover_variant") or 0)
    seed = seed_of(f"{job.get('id', '')}|{job.get('slot_date', '')}|{slot}|{variant}")
    if variant % 2 == 1:
        layout = "top" if layout == "bottom" else "bottom"
    mirror = (variant // 2) % 2 == 1
    focus_y = [0.18, 0.28, 0.36][(seed >> 5) % 3]
    hook, fallback = choose_hook(job, slot)
    words = hook.split()

    art = cover_crop(Image.open(art_path), W, H, focus_y, mirror).convert("RGBA")
    img = Image.alpha_composite(art, Image.new("RGBA", (W, H), base + (70,)))
    vig = Image.new("L", (W, H), 0)
    ImageDraw.Draw(vig).ellipse((-200, -100, W + 200, H + 100), fill=255)
    vig = vig.filter(ImageFilter.GaussianBlur(160))
    img = Image.composite(img, Image.alpha_composite(img, Image.new("RGBA", (W, H), (20, 2, 4, 170))), vig)

    panel_h = 760
    if layout == "bottom":
        img.alpha_composite(gradient((W, panel_h), base + (0,), base + (250,)), (0, H - panel_h))
    else:
        img.alpha_composite(gradient((W, panel_h), base + (245,), base + (0,)), (0, 0))
        img.alpha_composite(gradient((W, 360), base + (0,), base + (220,)), (0, H - 360))

    d = ImageDraw.Draw(img)
    d.rectangle((26, 26, W - 27, H - 27), outline=accent + (230,), width=6)
    d.rectangle((40, 40, W - 41, H - 41), outline=accent + (110,), width=2)

    fp = font_path()
    lines = split_lines(words)
    size = 168 if max(len(l) for l in lines) <= 14 else 140
    fonts = [fit_font(d, l, fp, size, W - 150) for l in lines]
    lh = int(max(f.size for f in fonts) * 1.32)
    total = lh * len(lines)
    if layout == "bottom":
        pill_y = H - 300 - total - 124
    else:
        pill_y = 300

    label = distinct_label(label, hook, slot)
    pf = ImageFont.truetype(fp, 50)
    tw = d.textlength(label, font=pf)
    show_label = bool(label)
    px0 = (W - tw) / 2 - 40
    if show_label:
        d.rounded_rectangle((px0, pill_y, px0 + tw + 80, pill_y + 84), radius=42, fill=accent + (255,))
        d.text((W / 2, pill_y + 42), label, font=pf, fill=base + (255,), anchor="mm")

    y = (H - 300 - total) if layout == "bottom" else pill_y + 130
    clipped = False
    for l, f in zip(lines, fonts):
        if d.textlength(l, font=f) > W - 120:
            clipped = True
        d.text((W / 2 + 6, y + 8), l, font=f, fill=(20, 0, 0, 220), anchor="mt")
        d.text((W / 2, y), l, font=f, fill=(255, 236, 170, 255), anchor="mt", stroke_width=5, stroke_fill=(90, 10, 10, 255))
        y += lh

    d.rounded_rectangle((W / 2 - 170, H - 236, W / 2 + 170, H - 228), radius=4, fill=accent + (255,))
    dl = date_label(job)
    if dl:
        df = ImageFont.truetype(fp, 52)
        while d.textlength(dl, font=df) > W - 200 and df.size > 34:
            df = ImageFont.truetype(fp, df.size - 2)
        bb = d.textbbox((W / 2, H - 215), dl, font=df, anchor="mt")
        if bb[3] > H - 70 or bb[1] < 0 or bb[0] < 60 or bb[2] > W - 60:
            raise RuntimeError("date line would be clipped")
        d.text((W / 2, H - 215), dl, font=df, fill=(255, 245, 225, 255), anchor="mt")
    badge(img)
    dest.parent.mkdir(parents=True, exist_ok=True)
    rgb = img.convert("RGB")
    rgb.save(dest, "PNG", optimize=True)
    meta = {
        "cover_version": "cover-v2",
        "slot": slot,
        "hook": hook,
        "hook_words": len(words),
        "hook_fallback": fallback,
        "hook_clipped": clipped,
        "badge": True,
        "badge_text": "BK BHAKTI",
        "art": art_path.name,
        "variant": variant,
        "layout": layout,
        "mirror": mirror,
        "date_label": dl,
        "width": W,
        "height": H,
        "dhash": dhash(rgb),
        "phash": phash(rgb),
    }
    return meta


def _gray(img: Image.Image, w: int, h: int) -> list[float]:
    g = img.convert("L").resize((w, h), Image.Resampling.LANCZOS)
    return [float(v) for v in g.getdata()]


def dhash(img: Image.Image) -> str:
    px = _gray(img, 9, 8)
    bits = 0
    for y in range(8):
        for x in range(8):
            bits = (bits << 1) | (1 if px[y * 9 + x] > px[y * 9 + x + 1] else 0)
    return f"{bits:016x}"


def phash(img: Image.Image) -> str:
    n = 32
    px = _gray(img, n, n)
    cos = [[math.cos((2 * x + 1) * u * math.pi / (2 * n)) for x in range(n)] for u in range(8)]
    rows = [[sum(px[y * n + x] * cos[u][x] for x in range(n)) for u in range(8)] for y in range(n)]
    dct = [[sum(rows[y][u] * cos[v][y] for y in range(n)) for u in range(8)] for v in range(8)]
    vals = [dct[v][u] for v in range(8) for u in range(8)]
    med = sorted(vals[1:])[len(vals[1:]) // 2]
    bits = 0
    for v in vals:
        bits = (bits << 1) | (1 if v > med else 0)
    return f"{bits:016x}"


def write_cover_qc(dest: Path, meta: dict[str, Any]) -> Path:
    out = dest.with_name(dest.name.rsplit(".", 1)[0] + ".cover.json")
    out.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out
