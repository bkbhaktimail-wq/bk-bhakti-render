#!/usr/bin/env python3
"""BK Bhakti Qikink POD uploader.

Prepares 300 DPI print files to Qikink Creator Store rules and, in live mode,
submits them on creator.qikink.com with Playwright.

Credentials are read only from QIKINK_EMAIL and QIKINK_PASSWORD.
They are never written to logs, screenshots names, or the result JSON.

Dry-run (--dry-run) does image processing and validation only.
It never signs in and never opens Qikink.
"""

from __future__ import annotations

import argparse
import time
import base64
import json
import os
import re
import sys
import traceback
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = 80_000_000

TITLE_MAX = 50
FILENAME_MAX_EXCLUSIVE = 25  # Qikink: file name under 25 characters
MAX_FILE_BYTES = 25 * 1024 * 1024
DPI = (300, 300)
CREATOR = "https://creator.qikink.com"
# Signed-out visitors see the email/password form on the site root.
# /login is HTTP 404. /auth/login also renders the same form, but the verified entry is the root.
LOGIN_URL = CREATOR + "/"
MY_PRODUCTS = CREATOR + "/products/my-products"
ADD_PRODUCT = CREATOR + "/products/add-new-product"
DESCRIPTION_MAX = 2000

# Verified Qikink print areas used by BK Bhakti (300 DPI).
# Catalog names and variants match creator.qikink.com / server.qikink.com catalog, 29 Dec 2026.
SPECS: dict[str, dict[str, Any]] = {
    "tote": {
        "width": 3000,
        "height": 3600,
        "transparent": True,
        "label": "Unisex Tote Bag Zipper",
        "catalog_name": "Unisex Tote Bag Zipper",
        "catalog_id": 19,
        "catalog_search": "tote",
        "color": "White",
        "print_type": "DTG",
        "placement": "front",
        "default_price": 349,
        "profit_margin": 82.38,
        "min_price": 299,
        "max_price": 799,
    },
    "a5_poster": {
        "width": 1748,
        "height": 2480,
        "transparent": False,
        "label": "Poster A5",
        "catalog_name": "Poster",
        "catalog_id": 124,
        "catalog_search": "poster",
        "size": "A5 poster",
        "default_price": 149,
        "profit_margin": 96.27,
        "min_price": 129,
        "max_price": 499,
    },
    "frame_5x7": {
        "width": 1500,
        "height": 2100,
        "transparent": False,
        "label": "Acrylic Photo Frame With Stand",
        "catalog_name": "Acrylic Photo Frame With Stand",
        "catalog_id": 349,
        "catalog_search": "frame",
        "type": "Standard",
        "default_price": 379,
        "profit_margin": 141.19,
        "min_price": 299,
        "max_price": 899,
    },
    "mug": {
        "width": 2550,
        "height": 1080,
        "transparent": False,
        "label": "White Coffee Mug 11 oz",
        "catalog_name": "White Coffee Mug",
        "catalog_id": 26,
        "catalog_search": "mug",
        "size": "11 OZ",
        "wrap_inches": "8.5 x 3.6",
        "fit_to_print_area": True,
        "default_price": 279,
        "profit_margin": 150.71,
        "min_price": 229,
        "max_price": 599,
    },
    "keychain": {
        "width": 591,
        "height": 591,
        "transparent": False,
        "label": "Acrylic Keychain Square 5 cm",
        "catalog_name": "Keychain",
        "catalog_id": 298,
        "catalog_search": "keychain",
        "type": "Square",
        "default_price": 179,
        "profit_margin": 91.69,
        "min_price": 129,
        "max_price": 399,
    },
    "sticker": {
        "width": 1500,
        "height": 1500,
        "transparent": True,
        "label": "2x2 die-cut sticker",
        "catalog_name": "Stickers",
        "catalog_id": 58,
        "catalog_search": "sticker",
        "size": "2x2",
        "default_price": 129,
        "profit_margin": 84.30,
        "min_price": 99,
        "max_price": 299,
    },
}

AI_NOTE_EN = (
    "AI-generated art. Not hand-painted. Generic devotional illustration; "
    "no specific temple depicted. This is a finished printed product for your own use and gifting. "
    "The design may not be reproduced."
)
AI_NOTE_TA = (
    "AI மூலம் உருவாக்கப்பட்ட கலை. கையால் வரையப்பட்டது அல்ல. பொதுவான பக்தி ஓவியம்; "
    "குறிப்பிட்ட எந்தக் கோயிலும் காட்டப்படவில்லை. இது சொந்தப் பயன்பாட்டுக்கும் பரிசாக வழங்குவதற்கும் ஏற்ற, "
    "முடிக்கப்பட்ட அச்சுப் பொருள். இந்த ஓவியத்தை நகலெடுக்கவோ வேறு பொருட்கள் தயாரிக்கவோ கூடாது."
)

SECRET_ENV = ("QIKINK_EMAIL", "QIKINK_PASSWORD", "HUB_CALLBACK_SECRET", "HUB_TOKEN")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def redact(text: str) -> str:
    out = str(text)
    for name in SECRET_ENV:
        value = os.environ.get(name) or ""
        if value:
            out = out.replace(value, "[redacted]")
    return out


def log(message: str) -> None:
    print(redact(message), flush=True)


def grapheme_clusters(text: str) -> list[str]:
    """Split text so Tamil vowel signs, virama and ZWJ sequences stay intact."""
    clusters: list[str] = []
    join_next = False
    for ch in text:
        cat = unicodedata.category(ch)
        combining = cat in {"Mn", "Mc", "Me"} or ch in {"\u200d", "\u200c"}
        if not clusters or (not combining and not join_next):
            clusters.append(ch)
        else:
            clusters[-1] += ch
        join_next = ch in {"\u200d", "\u0bcd"}  # ZWJ or Tamil virama
    return clusters


def truncate_graphemes(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    clusters = grapheme_clusters(text)
    out: list[str] = []
    size = 0
    for cluster in clusters:
        if size + len(cluster) > limit:
            break
        out.append(cluster)
        size += len(cluster)
    trimmed = "".join(out)
    # Drop the last word only when the cut landed inside that word.
    next_char = text[len(trimmed):len(trimmed) + 1]
    cut_inside_word = bool(next_char) and not next_char.isspace() and next_char not in "|,-–—/"
    if cut_inside_word and " " in trimmed:
        boundary = trimmed.rsplit(" ", 1)[0]
        if len(boundary) >= max(8, limit // 3):
            trimmed = boundary
    return trimmed.rstrip(" |,-–—/")


def enforce_title(raw: str) -> dict[str, Any]:
    original = re.sub(r"\s+", " ", (raw or "").strip())
    original = original.replace("<", "").replace(">", "")
    suffix = " | BK Bhakti"
    truncated = False
    title = original
    if len(title) > TITLE_MAX:
        truncated = True
        if suffix in title and len(suffix) < TITLE_MAX - 8:
            head_src = title.split(suffix, 1)[0].rstrip()
            head = head_src if len(head_src) <= TITLE_MAX - len(suffix) else truncate_graphemes(head_src, TITLE_MAX - len(suffix))
            title = (head + suffix) if head else truncate_graphemes(title, TITLE_MAX)
        else:
            title = truncate_graphemes(title, TITLE_MAX)
    if len(title) > TITLE_MAX:
        title = truncate_graphemes(title, TITLE_MAX)
        truncated = True
    return {
        "title": title,
        "original_title": original,
        "original_length": len(original),
        "title_length": len(title),
        "truncated": truncated or title != original,
        "within_50": len(title) <= TITLE_MAX and bool(title),
    }


def normalize_product_type(value: str) -> str:
    t = (value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if t in SPECS:
        return t
    if "tote" in t or t in {"bag", "cotton_tote"}:
        return "tote"
    if "sticker" in t:
        return "sticker"
    if "mug" in t or "cup" in t:
        return "mug"
    if "frame" in t:
        return "frame_5x7"
    if "poster" in t or t in {"a5"}:
        return "a5_poster"
    if "key" in t:
        return "keychain"
    raise ValueError(f"Unknown Qikink product type: {value!r}")


def safe_filename(proposed: str, product_type: str, index: int) -> str:
    stem = Path(proposed or "").name
    stem = re.sub(r"\.(png|jpe?g|webp)$", "", stem, flags=re.I)
    stem = stem.lower()
    stem = re.sub(r"[^a-z0-9_-]+", "-", stem).strip("-_")
    code = {
        "tote": "tote",
        "a5_poster": "a5",
        "frame_5x7": "frm",
        "mug": "mug",
        "keychain": "key",
        "sticker": "stk",
    }[product_type]
    if not stem:
        stem = f"bkb-{code}-{index + 1}"
    name = stem + ".png"
    if len(name) >= FILENAME_MAX_EXCLUSIVE:
        # Keep extension and stay strictly under 25 characters.
        keep = FILENAME_MAX_EXCLUSIVE - 1 - len(".png")
        stem = stem[:keep].rstrip("-_") or f"bkb{index + 1}"
        name = stem + ".png"
    if len(name) >= FILENAME_MAX_EXCLUSIVE or not re.fullmatch(r"[a-z0-9_-]+\.png", name):
        name = f"bkb-{code}-{index + 1}.png"
    return name


def parse_price(value: Any, spec: dict[str, Any]) -> dict[str, Any]:
    notes: list[str] = []
    price = None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        price = float(value)
    elif isinstance(value, str) and value.strip():
        digits = re.sub(r"[^\d.]", "", value)
        if digits:
            price = float(digits)
    if price is None:
        price = float(spec["default_price"])
        notes.append(f"No retail price supplied; using planned default ₹{int(price)}.")
    clamped = min(max(price, float(spec["min_price"])), float(spec["max_price"]))
    if clamped != price:
        notes.append(
            f"Retail price ₹{price:g} was outside the safe ₹{spec['min_price']}–₹{spec['max_price']} band and was clamped to ₹{clamped:g}."
        )
        price = clamped
    price_i = int(round(price))
    return {"retail_price_inr": price_i, "price_notes": notes}


def load_bytes_from_source(source: str, base_dir: Path) -> bytes:
    source = source.strip()
    if source.startswith("data:") and "," in source:
        return base64.b64decode(source.split(",", 1)[1])
    if re.fullmatch(r"[A-Za-z0-9+/=\s]+", source) and len(source) > 200 and not source.startswith("http"):
        try:
            return base64.b64decode(source, validate=False)
        except Exception:
            pass
    if source.startswith("http://") or source.startswith("https://"):
        req = urllib.request.Request(source, headers={"User-Agent": "bk-bhakti-qikink-uploader"})
        with urllib.request.urlopen(req, timeout=60) as res:
            return res.read()
    path = Path(source)
    if not path.is_absolute():
        path = (base_dir / path).resolve()
    return path.read_bytes()


def decode_pack_b64(value: str) -> dict[str, Any]:
    raw = base64.b64decode(value.strip())
    return json.loads(raw.decode("utf-8"))


def fetch_json(url: str) -> Any:
    headers = {"User-Agent": "bk-bhakti-qikink-uploader", "Accept": "application/json"}
    token = os.environ.get("HUB_TOKEN") or os.environ.get("HUB_CALLBACK_SECRET") or ""
    if token:
        headers["Authorization"] = "Bearer " + token
        headers["X-Hub-Callback-Secret"] = token
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as res:
        return json.loads(res.read().decode("utf-8"))


def fetch_slot_pack(slot_id: str) -> dict[str, Any]:
    base = (os.environ.get("HUB_BASE_URL") or "https://hub.bkbhakti.com").rstrip("/")
    candidates = [
        f"{base}/api/pod/pack?slot_id={urllib.parse.quote(slot_id)}",
    ]
    errors = []
    for url in candidates:
        try:
            data = fetch_json(url)
            if isinstance(data, dict):
                data.setdefault("slot_id", slot_id)
                return data
        except Exception as exc:
            errors.append(f"{url}: {type(exc).__name__}")
    raise RuntimeError(
        "Could not fetch POD pack for slot_id from hub.bkbhakti.com. "
        "Pass pack_json_b64 or pack_url instead. Attempts: " + "; ".join(errors)
    )


def normalize_pack(data: Any, slot_id: str | None) -> dict[str, Any]:
    if isinstance(data, list):
        data = {"products": data}
    if not isinstance(data, dict):
        raise ValueError("POD pack must be a JSON object or a list of products.")
    products = data.get("products")
    if products is None and isinstance(data.get("pack"), dict):
        products = data["pack"].get("products")
    if not isinstance(products, list) or not products:
        raise ValueError("POD pack has no products array.")
    pack = dict(data)
    fixed = [dict(p) if isinstance(p, dict) else p for p in products]
    counts: dict[str, int] = {}
    for p in fixed:
        if isinstance(p, dict):
            t = str(p.get("store_title") or p.get("title") or p.get("product_name") or "").strip().lower()
            counts[t] = counts.get(t, 0) + 1
    suffixes = {"keychain": "Keychain", "a5_poster": "Poster", "frame_5x7": "Photo Frame", "mug": "Mug", "tote": "Tote Bag", "sticker": "Sticker"}
    for p in fixed:
        if isinstance(p, dict):
            title = str(p.get("store_title") or p.get("title") or p.get("product_name") or "").strip()
            if title and counts.get(title.lower(), 0) > 1:
                kind = normalize_product_type(str(p.get("product_type") or p.get("type") or ""))
                suffix = " - " + suffixes[kind]
                p["store_title"] = truncate_graphemes(title, TITLE_MAX - len(suffix)).rstrip() + suffix
    pack["products"] = fixed
    if slot_id and not pack.get("slot_id"):
        pack["slot_id"] = slot_id
    return pack


def has_transparency(im: Image.Image) -> bool:
    if im.mode in {"RGBA", "LA"} or (im.mode == "P" and "transparency" in im.info):
        alpha = im.convert("RGBA").getchannel("A")
        extrema = alpha.getextrema()
        return bool(extrema and extrema[0] < 250)
    return False


def trim_transparent(im: Image.Image) -> tuple[Image.Image, bool]:
    rgba = im.convert("RGBA")
    alpha = rgba.getchannel("A")
    bbox = alpha.point(lambda a: 255 if a > 8 else 0).getbbox()
    if not bbox:
        return rgba, False
    if bbox == (0, 0, rgba.width, rgba.height):
        return rgba, False
    return rgba.crop(bbox), True


def corner_background(im: Image.Image) -> tuple[int, int, int] | None:
    rgb = im.convert("RGB")
    w, h = rgb.size
    samples = [
        rgb.getpixel((0, 0)),
        rgb.getpixel((w - 1, 0)),
        rgb.getpixel((0, h - 1)),
        rgb.getpixel((w - 1, h - 1)),
    ]
    avg = tuple(sum(px[i] for px in samples) // 4 for i in range(3))
    if all(sum(abs(px[i] - avg[i]) for i in range(3)) <= 36 for px in samples):
        return avg  # type: ignore[return-value]
    return None


def remove_solid_background(im: Image.Image, tolerance: int = 28) -> tuple[Image.Image, bool]:
    """Make a near-uniform edge background transparent. Conservative: corners must agree."""
    bg = corner_background(im)
    if bg is None:
        return im.convert("RGBA"), False
    rgba = im.convert("RGBA")
    pixels = rgba.load()
    w, h = rgba.size
    # Only clear pixels connected to the border, so interior highlights stay.
    seen = bytearray(w * h)
    stack = []
    for x in range(w):
        stack.append((x, 0))
        stack.append((x, h - 1))
    for y in range(h):
        stack.append((0, y))
        stack.append((w - 1, y))
    cleared = 0
    while stack:
        x, y = stack.pop()
        idx = y * w + x
        if seen[idx]:
            continue
        seen[idx] = 1
        r, g, b, a = pixels[x, y]
        if a < 8:
            for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                if 0 <= nx < w and 0 <= ny < h and not seen[ny * w + nx]:
                    stack.append((nx, ny))
            continue
        if abs(r - bg[0]) + abs(g - bg[1]) + abs(b - bg[2]) > tolerance * 3:
            continue
        pixels[x, y] = (r, g, b, 0)
        cleared += 1
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= nx < w and 0 <= ny < h and not seen[ny * w + nx]:
                stack.append((nx, ny))
    return rgba, cleared > 0


def fit_on_canvas(im: Image.Image, width: int, height: int, transparent: bool) -> tuple[Image.Image, str]:
    src_ratio = im.width / im.height
    dst_ratio = width / height
    stretch = abs(src_ratio - dst_ratio) / dst_ratio
    if stretch <= 0.02:
        resized = im.resize((width, height), Image.Resampling.LANCZOS)
        mode = "exact-resize-within-2pct"
    else:
        contained = ImageOps.contain(im, (width, height), Image.Resampling.LANCZOS)
        if transparent:
            canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            if contained.mode != "RGBA":
                contained = contained.convert("RGBA")
            canvas.paste(contained, ((width - contained.width) // 2, (height - contained.height) // 2), contained)
        else:
            canvas = Image.new("RGB", (width, height), (255, 255, 255))
            if contained.mode == "RGBA":
                canvas.paste(contained, ((width - contained.width) // 2, (height - contained.height) // 2), contained)
            else:
                canvas.paste(contained.convert("RGB"), ((width - contained.width) // 2, (height - contained.height) // 2))
        resized = canvas
        mode = "contain-centered"
    if transparent:
        if resized.mode != "RGBA":
            resized = resized.convert("RGBA")
    else:
        if resized.mode == "RGBA":
            bg = Image.new("RGB", resized.size, (255, 255, 255))
            bg.paste(resized, mask=resized.getchannel("A"))
            resized = bg
        elif resized.mode != "RGB":
            resized = resized.convert("RGB")
    return resized, mode


def save_png(im: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, format="PNG", dpi=DPI, optimize=True, compress_level=9)
    if path.stat().st_size >= MAX_FILE_BYTES:
        # Last free fallback: palette PNG, only if still over the 25 MB cap.
        quantized = im.convert("RGBA").quantize(colors=256, method=Image.Quantize.FASTOCTREE)
        quantized.save(path, format="PNG", dpi=DPI, optimize=True)
    if path.stat().st_size >= MAX_FILE_BYTES:
        raise RuntimeError(f"{path.name} is still >= 25 MB after compression.")


def inspect_png(path: Path) -> dict[str, Any]:
    with Image.open(path) as im:
        dpi = im.info.get("dpi")
        dpi_x = float(dpi[0]) if dpi else None
        dpi_y = float(dpi[1]) if dpi else None
        return {
            "width": im.width,
            "height": im.height,
            "mode": im.mode,
            "dpi": [round(dpi_x, 4) if dpi_x else None, round(dpi_y, 4) if dpi_y else None],
            "dpi_ok": bool(dpi_x and dpi_y and abs(dpi_x - 300) < 1 and abs(dpi_y - 300) < 1),
            "bytes": path.stat().st_size,
            "under_25mb": path.stat().st_size < MAX_FILE_BYTES,
            "filename": path.name,
            "filename_length": len(path.name),
            "filename_ok": len(path.name) < FILENAME_MAX_EXCLUSIVE and bool(re.fullmatch(r"[a-z0-9_-]+\.png", path.name)),
        }


def build_description(product: dict[str, Any], spec_label: str) -> str:
    desc = str(product.get("store_description") or product.get("description") or "").strip()
    if not desc:
        name = str(product.get("product_name") or product.get("store_title") or spec_label)
        desc = (
            f"{name}. Tamil devotional art from BK Bhakti, printed as a {spec_label}. "
            f"Suitable for daily worship, home decor and gifting. https://bkbhakti.qikink.com"
        )
    if "AI-generated" not in desc and "AI மூலம்" not in desc:
        desc = desc.rstrip() + "\n\n" + AI_NOTE_EN + "\n\n" + AI_NOTE_TA
    if "bkbhakti.qikink.com" not in desc:
        desc = desc.rstrip() + "\n\nhttps://bkbhakti.qikink.com"
    if len(desc) > DESCRIPTION_MAX:
        desc = desc[:DESCRIPTION_MAX].rstrip()
    return desc


def artwork_source(product: dict[str, Any]) -> str | None:
    for key in ("image_path", "artwork_path", "file_path", "image_url", "artwork_url", "image_b64", "artwork_b64"):
        value = product.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    file_info = product.get("file")
    if isinstance(file_info, dict):
        for key in ("path", "url", "source"):
            value = file_info.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    if isinstance(file_info, str) and file_info.strip() and ("/" in file_info or file_info.lower().endswith((".png", ".jpg", ".jpeg"))):
        return file_info.strip()
    return None


def prepare_product(product: dict[str, Any], index: int, base_dir: Path, out_dir: Path) -> dict[str, Any]:
    product_type = normalize_product_type(str(product.get("product_type") or product.get("type") or ""))
    spec = SPECS[product_type]
    title_info = enforce_title(str(product.get("store_title") or product.get("title") or product.get("product_name") or ""))
    if not title_info["title"]:
        raise ValueError(f"Product {index + 1} has an empty title.")
    price_info = parse_price(
        product.get("retail_price_inr", product.get("price", product.get("selling_price"))),
        spec,
    )
    proposed_name = ""
    file_info = product.get("file")
    if isinstance(file_info, dict):
        proposed_name = str(file_info.get("filename") or "")
    proposed_name = str(product.get("filename") or proposed_name or "")
    filename = safe_filename(proposed_name, product_type, index)
    source = artwork_source(product)
    if not source:
        raise ValueError(f"Product {index + 1} ({title_info['title']}) has no artwork path, URL, or base64.")

    raw = load_bytes_from_source(source, base_dir)
    from io import BytesIO

    with Image.open(BytesIO(raw)) as opened:
        im = ImageOps.exif_transpose(opened)
        im.load()
        source_size = [im.width, im.height]
        source_mode = im.mode

    notes: list[str] = []
    trimmed = False
    bg_removed = False
    if has_transparency(im):
        im, trimmed = trim_transparent(im)
        if trimmed:
            notes.append("Trimmed transparent margins.")
    elif spec["transparent"]:
        im, bg_removed = remove_solid_background(im)
        if bg_removed:
            im, trimmed = trim_transparent(im)
            notes.append("Removed solid edge background and trimmed the result.")
        else:
            notes.append("Solid background was not uniform enough to remove safely; kept original pixels.")

    fitted, fit_mode = fit_on_canvas(im, spec["width"], spec["height"], bool(spec["transparent"]))
    # After placement, trim only if the canvas itself is larger than the spec — it is not.
    # Transparent products may still have empty margins if the art is smaller; Qikink asks to trim those.
    if spec["transparent"] and has_transparency(fitted):
        fitted, trimmed_after = trim_transparent(fitted)
        if trimmed_after:
            # Re-fit onto the exact canvas so pixel dimensions stay exact.
            fitted, fit_mode = fit_on_canvas(fitted, spec["width"], spec["height"], True)
            notes.append("Trimmed transparency, then placed back on the exact print canvas.")

    dest = out_dir / "print" / filename
    # Avoid collisions inside one pack.
    if dest.exists():
        stem = dest.stem[: max(1, FILENAME_MAX_EXCLUSIVE - 1 - len(".png") - 2)]
        filename = safe_filename(f"{stem}-{index + 1}", product_type, index)
        dest = out_dir / "print" / filename
    save_png(fitted, dest)
    qc = inspect_png(dest)
    ok = (
        qc["width"] == spec["width"]
        and qc["height"] == spec["height"]
        and qc["dpi_ok"]
        and qc["under_25mb"]
        and qc["filename_ok"]
        and title_info["within_50"]
    )
    sku = str(product.get("sku") or "").strip()
    tags = product.get("tags") if isinstance(product.get("tags"), list) else []
    return {
        "index": index + 1,
        "product_type": product_type,
        "qikink_product": spec["label"],
        "sku": sku,
        "title": title_info["title"],
        "title_check": title_info,
        "description": build_description(product, spec["label"]),
        "retail_price_inr": price_info["retail_price_inr"],
        "price_notes": price_info["price_notes"],
        "tags": [str(t) for t in tags][:10],
        "source": source if not source.startswith("data:") and len(source) < 300 else "[inline-image]",
        "source_size": source_size,
        "source_mode": source_mode,
        "fit_mode": fit_mode,
        "notes": notes + price_info["price_notes"],
        "print_file": str(dest),
        "qc": qc,
        "expected": {"width": spec["width"], "height": spec["height"], "dpi": 300},
        "qc_passed": ok,
    }


def write_result(path: Path, result: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def post_callback(url: str, result: dict[str, Any]) -> dict[str, Any]:
    if not url:
        return {"sent": False, "reason": "no callback_url"}
    body = json.dumps(result, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "bk-bhakti-qikink-uploader"}
    secret = os.environ.get("HUB_CALLBACK_SECRET") or ""
    if secret:
        headers["X-Hub-Callback-Secret"] = secret
        headers["Authorization"] = "Bearer " + secret
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            return {"sent": True, "status": res.status}
    except Exception as exc:
        return {"sent": False, "reason": redact(f"{type(exc).__name__}: {exc}")}


# ---------------------------------------------------------------------------
# Playwright live uploader
# ---------------------------------------------------------------------------

def shot(page: Any, out_dir: Path, name: str) -> str:
    shots = out_dir / "screenshots"
    shots.mkdir(parents=True, exist_ok=True)
    path = shots / f"{name}.png"
    page.screenshot(path=str(path), full_page=True)
    return str(path)


def page_text(page: Any) -> str:
    try:
        return page.inner_text("body")
    except Exception:
        return ""


def looks_like_challenge(page: Any) -> str | None:
    """Detect a real CAPTCHA/OTP/2FA step.

    Do not scan raw HTML or the URL. The login page background is served as
    %2FAuthBg.png, which contains the letters "2fa", and the form itself has a
    "Login with OTP" button. Either would falsely stop a normal password login.
    """
    text = page_text(page).lower()
    url = (page.url or "").lower()
    if "/auth/mfa" in url or "/auth/otp" in url:
        return "otp"
    phrases = [
        ("verify you are human", "captcha"),
        ("i'm not a robot", "captcha"),
        ("recaptcha", "captcha"),
        ("hcaptcha", "captcha"),
        ("enter otp", "otp"),
        ("enter the otp", "otp"),
        ("one time password", "otp"),
        ("one-time password", "otp"),
        ("verification code", "otp"),
        ("two-factor", "2fa"),
        ("two factor", "2fa"),
        ("authenticator app", "2fa"),
    ]
    for needle, kind in phrases:
        if needle in text:
            return kind
    try:
        if page.locator('iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[title*="captcha" i]').count() > 0:
            return "captcha"
    except Exception:
        pass
    return None


def fill_first(page: Any, selectors: list[str], value: str) -> bool:
    for sel in selectors:
        loc = page.locator(sel)
        try:
            if loc.count() > 0 and loc.first.is_visible():
                loc.first.fill(value)
                return True
        except Exception:
            continue
    return False


def click_first(page: Any, selectors: list[str], timeout: int = 8000) -> bool:
    for sel in selectors:
        loc = page.locator(sel)
        try:
            if loc.count() > 0 and loc.first.is_visible():
                loc.first.click(timeout=timeout)
                return True
        except Exception:
            continue
    return False


def click_exact_button(page: Any, name: str, timeout: int = 8000) -> bool:
    try:
        btn = page.get_by_role("button", name=name, exact=True)
        if btn.count() > 0 and btn.first.is_visible():
            btn.first.click(timeout=timeout)
            return True
    except Exception:
        pass
    return click_first(page, [f'button:text-is("{name}")', f'a:text-is("{name}")'], timeout=timeout)


def login_form_visible(page: Any) -> bool:
    try:
        email = page.locator('input[type="email"], input[placeholder="Enter your email"], input[aria-label="Email"]')
        password = page.locator('input[type="password"], input[placeholder="Enter Password"], input[aria-label="Password"]')
        return email.count() > 0 and password.count() > 0 and password.first.is_visible()
    except Exception:
        return False


LOGIN_DIAGNOSTICS: list[dict[str, Any]] = []
LOGIN_REPORT = [""]


def safe_login_text(text: str) -> str:
    out = redact(text)
    out = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[email]", out)
    out = re.sub(r"\b[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_-]+)?\b", "[token]", out)
    return re.sub(r"\s+", " ", out).strip()


def report_login(page: Any, reason: str) -> None:
    path = urllib.parse.urlparse(page.url or "").path
    alerts: list[str] = []
    try:
        loc = page.locator('[role="alert"], [data-sonner-toast], .Toastify__toast, .toast, [aria-live="assertive"], [class*="error" i]')
        for i in range(min(loc.count(), 8)):
            if loc.nth(i).is_visible():
                t = safe_login_text(loc.nth(i).inner_text())[:200]
                if t and t not in alerts:
                    alerts.append(t)
    except Exception:
        pass
    message = {"reason": reason, "path": path, "responses": LOGIN_DIAGNOSTICS, "alerts": alerts}
    LOGIN_DIAGNOSTICS[:] = LOGIN_DIAGNOSTICS[:5]
    log("Qikink login diagnostic: " + json.dumps(message, ensure_ascii=False))
    LOGIN_REPORT[0] = safe_login_text(json.dumps(message, ensure_ascii=False))[:500]


def login(page: Any, out_dir: Path, shots: list[str]) -> str | None:
    email = os.environ.get("QIKINK_EMAIL") or ""
    password = os.environ.get("QIKINK_PASSWORD") or ""
    if not email or not password:
        return "missing_credentials"
    page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_selector('input[type="email"], input[type="password"], text=My Products, text=Add New Product', timeout=20000)
    except Exception:
        page.wait_for_timeout(2000)
    if not login_form_visible(page) and ("my-products" in page.url or "dashboard" in page.url or "add-new-product" in page.url):
        shots.append(shot(page, out_dir, "01-already-signed-in"))
        return None
    if not login_form_visible(page):
        # Root can land on the dashboard when a session already exists.
        body = page_text(page).lower()
        if "my products" in body or "add new product" in body or "dashboard" in body:
            shots.append(shot(page, out_dir, "01-already-signed-in"))
            return None
    challenge = looks_like_challenge(page)
    if challenge:
        shots.append(shot(page, out_dir, "login-challenge"))
        return challenge
    try:
        page.wait_for_load_state("networkidle", timeout=10000)
    except Exception:
        pass
    filled_email = fill_first(
        page,
        [
            'input[type="email"]',
            'input[placeholder="Enter your email"]',
            'input[aria-label="Email"]',
            'input[name="email"]',
        ],
        email,
    )
    filled_password = fill_first(
        page,
        [
            'input[type="password"]',
            'input[placeholder="Enter Password"]',
            'input[aria-label="Password"]',
            'input[name="password"]',
        ],
        password,
    )
    shots.append(shot(page, out_dir, "02-login-form"))
    if not filled_email or not filled_password:
        shots.append(shot(page, out_dir, "login-form-missing"))
        return "login_form_not_found"
    LOGIN_DIAGNOSTICS.clear()

    def on_login_response(response: Any) -> None:
        try:
            path = urllib.parse.urlparse(response.url).path
            if "/auth/login" in path and response.request.method == "POST":
                LOGIN_DIAGNOSTICS.append({"path": path, "status": response.status})
                try:
                    data = response.json()
                except Exception:
                    data = None
                if isinstance(data, dict):
                    entry = LOGIN_DIAGNOSTICS[-1]
                    # Record only flags and error messages; never tokens or user data.
                    for key in ("requiresMfa", "requires2FA", "requiresOtp", "mfaRequired", "requiresVerification", "code"):
                        if key in data and isinstance(data[key], (bool, int, str)):
                            entry[key] = safe_login_text(str(data[key]))[:120]
                    if response.status >= 400:
                        for key in ("message", "error"):
                            value = data.get(key)
                            if isinstance(value, str):
                                entry[key] = safe_login_text(value)[:200]
                            elif isinstance(value, list):
                                entry[key] = safe_login_text(" ".join(str(v) for v in value))[:200]
                    payload = data.get("data") if isinstance(data.get("data"), dict) else data
                    if payload.get("requiresMfa") or payload.get("requires2FA") or payload.get("requiresOtp") or payload.get("mfaRequired") or payload.get("requiresVerification"):
                        entry["challenge"] = "otp"
        except Exception:
            pass

    page.on("response", on_login_response)
    try:
        # Exact "Login" only. "Login with OTP" and "Google" must not be clicked.
        if not click_exact_button(page, "Login"):
            click_first(page, ['button[type="submit"]'])
        # The creator portal can take longer than four seconds to finish signing in.
        deadline = time.monotonic() + 30
        absent = 0
        while time.monotonic() < deadline:
            page.wait_for_timeout(1000)
            challenge = looks_like_challenge(page)
            if not challenge and any(d.get("challenge") for d in LOGIN_DIAGNOSTICS):
                challenge = "otp"
            if not challenge:
                try:
                    otp = page.locator('input[autocomplete="one-time-code"], input[name="otp"], input[id*="otp" i]')
                    if otp.count() and otp.first.is_visible():
                        challenge = "otp"
                except Exception:
                    pass
            if challenge:
                report_login(page, "challenge: " + challenge)
                shots.append(shot(page, out_dir, "login-challenge"))
                return challenge
            if login_form_visible(page):
                absent = 0
            else:
                absent += 1
                # Wait for the authenticated page rather than treating a transient redirect as success.
                body = page_text(page).lower()
                api_ok = any(200 <= int(d.get("status") or 0) < 300 for d in LOGIN_DIAGNOSTICS)
                if any(k in page.url.lower() for k in ("dashboard", "my-products", "/products", "/home")) or "my products" in body or "add new product" in body or (absent >= 3 and body.strip() and (api_ok or absent >= 8)):
                    log("Qikink login succeeded.")
                    shots.append(shot(page, out_dir, "03-after-login"))
                    return None
            if any(int(d.get("status") or 0) >= 400 for d in LOGIN_DIAGNOSTICS):
                page.wait_for_timeout(1000)
                challenge = looks_like_challenge(page)
                report_login(page, "server rejected login")
                shots.append(shot(page, out_dir, "login-challenge" if challenge else "login-failed"))
                return challenge or "login_failed"
        report_login(page, "timed out waiting for signed-in page")
        shots.append(shot(page, out_dir, "login-failed"))
        return "login_failed"
    finally:
        page.remove_listener("response", on_login_response)


def normalize_title(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip().lower()


def collect_existing_products(page: Any) -> list[dict[str, str]]:
    page.goto(MY_PRODUCTS, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(2000)
    rows_out: list[dict[str, str]] = []
    for _ in range(12):
        rows = page.locator("table tbody tr")
        count = rows.count()
        for i in range(count):
            try:
                text = rows.nth(i).inner_text()
            except Exception:
                continue
            product_id = ""
            match = re.search(r"C\d+_\d+", text)
            if match:
                product_id = match.group(0)
            rows_out.append({"text": text, "product_id": product_id})
        next_btn = page.locator('button[aria-label="Next"], button:has-text("Next"), [aria-label="Go to next page"]')
        try:
            if next_btn.count() == 0 or not next_btn.first.is_enabled():
                break
            next_btn.first.click()
            page.wait_for_timeout(1200)
        except Exception:
            break
    return rows_out


def search_my_products(page: Any, title: str) -> list[dict[str, str]]:
    page.goto(MY_PRODUCTS, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(1200)
    search = page.locator('input[placeholder="Search Product"], input[placeholder*="Search" i]')
    if search.count() > 0:
        try:
            search.first.fill(title)
            page.wait_for_timeout(1500)
        except Exception:
            pass
    found: list[dict[str, str]] = []
    rows = page.locator("table tbody tr")
    for i in range(rows.count()):
        try:
            text = rows.nth(i).inner_text()
        except Exception:
            continue
        product_id = ""
        match = re.search(r"C\d+_\d+", text)
        if match:
            product_id = match.group(0)
        found.append({"text": text, "product_id": product_id})
    return found


def is_duplicate(existing: list[dict[str, str]], title: str, sku: str) -> dict[str, str] | None:
    title_n = normalize_title(title)
    sku_n = sku.strip().lower()
    for row in existing:
        row_n = normalize_title(row.get("text") or "")
        if title_n and title_n in row_n:
            return row
        if sku_n and sku_n in row_n:
            return row
    return None


def select_variant(page: Any, label: str) -> bool:
    if not label:
        return False
    selectors = [
        f'button:text-is("{label}")',
        f'[role="button"]:text-is("{label}")',
        f'button[aria-label="Select {label}"]',
        f'button[title="{label}"]',
    ]
    if click_first(page, selectors):
        page.wait_for_timeout(400)
        return True
    # Color swatches use aria-label "Select White".
    try:
        loc = page.get_by_role("button", name=re.compile(rf"^(Select )?{re.escape(label)}$", re.I))
        if loc.count() > 0 and loc.first.is_visible():
            loc.first.click()
            page.wait_for_timeout(400)
            return True
    except Exception:
        pass
    return False


def place_design_in_editor(page: Any, print_file: Path, item: dict[str, Any], out_dir: Path, shots: list[str], tag: str) -> None:
    try:
        page.wait_for_selector('#upload-input, input[type="file"], button:has-text("Continue")', timeout=30000)
    except Exception:
        page.wait_for_timeout(2000)
    file_input = page.locator('#upload-input, input[type="file"]')
    if file_input.count() == 0:
        click_first(page, ['button:has-text("Upload from Device")', 'text=Upload from Device', 'text=Uploads', '[aria-label="Upload images and assets"]'])
        page.wait_for_timeout(800)
        file_input = page.locator('#upload-input, input[type="file"]')
    if file_input.count() == 0:
        raise RuntimeError("Design upload input was not found in the Qikink design editor.")
    file_input.first.set_input_files(str(print_file))
    page.wait_for_timeout(3000)
    click_exact_button(page, "Apply")
    page.wait_for_timeout(800)
    # Uploaded art is placed at 60% of the printable area. Fit it, especially the mug wrap (8.5 x 3.6 in).
    fitted = click_first(
        page,
        [
            '[aria-label="Fit to Print Area"]',
            'button[aria-label="Fit to Print Area"]',
        ],
    )
    if not fitted and SPECS[item["product_type"]].get("fit_to_print_area"):
        raise RuntimeError("Mug wrap was not fitted to the 8.5 x 3.6 in print area (Fit to Print Area control not found).")
    item["fit_to_print_area_clicked"] = bool(fitted)
    shots.append(shot(page, out_dir, f"{tag}-design-placed"))
    if not click_exact_button(page, "Continue"):
        if not click_first(page, ['button:text-is("Continue")', 'button:has-text("Continue")']):
            raise RuntimeError("Continue was not found after placing the design.")
    page.wait_for_timeout(2000)


def choose_catalog_product(page: Any, item: dict[str, Any], out_dir: Path, shots: list[str], tag: str) -> None:
    spec = SPECS[item["product_type"]]
    page.goto(ADD_PRODUCT, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(1500)
    search = page.locator('input[placeholder="Search Product"], input[placeholder*="Search" i], input[type="search"]')
    if search.count() > 0:
        try:
            search.first.fill(spec["catalog_search"])
            page.wait_for_timeout(1200)
        except Exception:
            pass
    catalog_name = spec["catalog_name"]
    clicked = False
    try:
        exact = page.get_by_text(catalog_name, exact=True)
        if exact.count() > 0:
            exact.first.click(timeout=8000)
            clicked = True
    except Exception:
        clicked = False
    if not clicked:
        # Direct catalog URL is stable: /products/add-new-product/{catalog_id}
        page.goto(f"{ADD_PRODUCT}/{spec['catalog_id']}", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(1500)
        clicked = True
    page.wait_for_timeout(1200)
    if spec.get("color"):
        select_variant(page, str(spec["color"]))
    if spec.get("print_type"):
        select_variant(page, str(spec["print_type"]))
    if spec.get("size"):
        select_variant(page, str(spec["size"]))
    if spec.get("type"):
        select_variant(page, str(spec["type"]))
    shots.append(shot(page, out_dir, f"{tag}-catalog"))
    if "design-editor" not in page.url:
        if not click_exact_button(page, "Design and Sell"):
            if not click_first(page, ['button:text-is("Design and Sell")', 'a:text-is("Design and Sell")']):
                # Some catalog cards open the detail page; try the direct detail URL once.
                page.goto(f"{ADD_PRODUCT}/{spec['catalog_id']}", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(1200)
                if spec.get("color"):
                    select_variant(page, str(spec["color"]))
                if spec.get("print_type"):
                    select_variant(page, str(spec["print_type"]))
                if spec.get("size"):
                    select_variant(page, str(spec["size"]))
                if spec.get("type"):
                    select_variant(page, str(spec["type"]))
                if not click_exact_button(page, "Design and Sell"):
                    raise RuntimeError(f"Design and Sell was not found for {catalog_name}.")
        page.wait_for_timeout(2000)
    place_design_in_editor(page, Path(item["print_file"]), item, out_dir, shots, tag)


def read_selling_price(page: Any) -> float | None:
    text = page_text(page)
    match = re.search(r"Selling Price:\s*₹?\s*([0-9]+(?:\.[0-9]+)?)", text)
    if match:
        return float(match.group(1))
    return None


def set_margin_for_price(page: Any, target: float, planned_margin: float | None = None) -> dict[str, Any]:
    margin = page.locator('[data-field="profitMargin"] input, input[name*="margin" i], label:has-text("Profit Margin") >> xpath=following::input[1]')
    if margin.count() == 0:
        margin = page.get_by_label(re.compile("Profit Margin", re.I))
    if margin.count() == 0:
        return {"adjusted": False, "reason": "Profit Margin field not found", "selling_price": read_selling_price(page)}
    field = margin.first
    if planned_margin is not None:
        field.fill(f"{planned_margin:.2f}")
        field.press("Tab")
        page.wait_for_timeout(700)
        shown = read_selling_price(page)
        if shown is not None and abs(shown - target) <= 1.5:
            return {"adjusted": True, "profit_margin": round(planned_margin, 2), "selling_price": shown, "target": target, "method": "planned_margin"}
    current = read_selling_price(page)
    try:
        current_margin = float(re.sub(r"[^\d.]", "", field.input_value() or "0") or 0)
    except Exception:
        current_margin = 0.0
    probe = current_margin + 10
    field.fill(f"{probe:.2f}")
    field.press("Tab")
    page.wait_for_timeout(700)
    probed_price = read_selling_price(page)
    if current is None or probed_price is None or abs(probed_price - current) < 0.01:
        field.fill(f"{current_margin:.2f}")
        return {"adjusted": False, "reason": "Could not read selling-price response", "selling_price": current}
    slope = (probed_price - current) / 10.0
    desired_margin = max(0.0, current_margin + (target - current) / slope)
    field.fill(f"{desired_margin:.2f}")
    field.press("Tab")
    page.wait_for_timeout(700)
    shown = read_selling_price(page)
    if shown is not None and abs(shown - target) > 1 and slope:
        desired_margin = max(0.0, desired_margin + (target - shown) / slope)
        field.fill(f"{desired_margin:.2f}")
        field.press("Tab")
        page.wait_for_timeout(700)
        shown = read_selling_price(page)
    return {
        "adjusted": shown is not None and abs(shown - target) <= 1.5,
        "profit_margin": round(desired_margin, 2),
        "selling_price": shown,
        "target": target,
    }


def fill_tags(page: Any, tags: list[str]) -> bool:
    cleaned: list[str] = []
    for tag in tags:
        value = re.sub(r"\s+", " ", str(tag)).strip()[:30]
        if value and value.lower() not in {t.lower() for t in cleaned}:
            cleaned.append(value)
        if len(cleaned) >= 10:
            break
    if not cleaned:
        cleaned = ["BK Bhakti"]
    field = page.locator('input[placeholder="Enter Product Highlights"], input[placeholder*="Product Highlights" i], input[placeholder*="tag" i]')
    if field.count() == 0:
        return False
    added = 0
    for tag in cleaned:
        try:
            field.first.click()
            field.first.fill(tag)
            field.first.press("Enter")
            page.wait_for_timeout(250)
            added += 1
        except Exception:
            continue
    return added > 0


def fill_listing(page: Any, item: dict[str, Any], out_dir: Path, shots: list[str], tag: str) -> dict[str, Any]:
    try:
        page.wait_for_selector('input[placeholder="Enter product name"], [data-field="name"] input', timeout=20000)
    except Exception:
        page.wait_for_timeout(1000)
    name_filled = fill_first(
        page,
        [
            'input[placeholder="Enter product name"]',
            '[data-field="name"] input',
            'input[name*="name" i]',
            'label:has-text("Product Name") >> xpath=following::input[1]',
        ],
        item["title"],
    )
    desc_filled = False
    editors = page.locator('[contenteditable="true"], textarea[placeholder="Describe your product..."], textarea')
    if editors.count() > 0:
        try:
            editors.first.click()
            editors.first.fill(item["description"])
            desc_filled = True
        except Exception:
            try:
                editors.first.click()
                page.keyboard.press("Control+A")
                page.keyboard.type(item["description"][:DESCRIPTION_MAX])
                desc_filled = True
            except Exception:
                desc_filled = False
    tags_filled = fill_tags(page, item.get("tags") or [])
    spec = SPECS[item["product_type"]]
    price = set_margin_for_price(page, float(item["retail_price_inr"]), float(spec["profit_margin"]))
    shots.append(shot(page, out_dir, f"{tag}-listing-filled"))
    return {
        "name_filled": name_filled,
        "description_filled": desc_filled,
        "tags_filled": tags_filled,
        "pricing": price,
    }


def submit_for_review(page: Any, out_dir: Path, shots: list[str], tag: str) -> bool:
    if not click_exact_button(page, "Submit for Review"):
        clicked = click_first(page, ['button:text-is("Submit for Review")'])
        if not clicked:
            shots.append(shot(page, out_dir, f"{tag}-submit-missing"))
            return False
    page.wait_for_timeout(3000)
    shots.append(shot(page, out_dir, f"{tag}-submitted"))
    text = page_text(page).lower()
    return "submitted for review" in text or "pending review" in text or "my-products" in page.url


def find_submitted_product(page: Any, title: str) -> dict[str, str]:
    rows = search_my_products(page, title)
    title_n = normalize_title(title)
    for row in rows:
        if title_n and title_n in normalize_title(row.get("text") or ""):
            status = ""
            low = (row.get("text") or "").lower()
            if "pending review" in low:
                status = "pending_review"
            elif "draft" in low:
                status = "draft"
            elif "published" in low:
                status = "published"
            return {"product_id": row.get("product_id") or "", "qikink_status": status, "row": row.get("text") or ""}
    return {"product_id": "", "qikink_status": "", "row": ""}


def run_live(prepared: list[dict[str, Any]], out_dir: Path, result: dict[str, Any]) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    shots: list[str] = []
    created: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    errors: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 1100}, locale="en-IN")
        page = context.new_page()
        try:
            login_issue = login(page, out_dir, shots)
            if login_issue:
                status = "needs_user_login" if login_issue in {"captcha", "otp", "2fa", "login_failed", "login_form_not_found", "missing_credentials"} else "error"
                result.update(
                    {
                        "status": status,
                        "login_issue": login_issue,
                        "created_products": [],
                        "skipped_duplicates": [],
                        "errors": [f"Login stopped: {login_issue}. No retry was attempted." + (" " + LOGIN_REPORT[0] if LOGIN_REPORT[0] else "")],
                        "screenshots": shots,
                    }
                )
                return result
            existing = collect_existing_products(page)
            shots.append(shot(page, out_dir, "04-my-products"))
            for item in prepared:
                tag = f"p{item['index']}-{item['product_type']}"
                if not item.get("qc_passed"):
                    errors.append(f"{item['title']}: print QC failed; not submitted.")
                    continue
                duplicate = is_duplicate(existing, item["title"], item.get("sku") or "")
                if duplicate is None:
                    searched = search_my_products(page, item["title"])
                    duplicate = is_duplicate(searched, item["title"], item.get("sku") or "")
                if duplicate is not None:
                    skipped.append({
                        "title": item["title"],
                        "sku": item.get("sku") or "",
                        "product_id": duplicate.get("product_id") or "",
                        "reason": "duplicate title or SKU already in My Products",
                    })
                    continue
                try:
                    choose_catalog_product(page, item, out_dir, shots, tag)
                    listing = fill_listing(page, item, out_dir, shots, tag)
                    if not listing["name_filled"]:
                        raise RuntimeError("Product Name field was not filled.")
                    if not listing["description_filled"]:
                        raise RuntimeError("Description field was not filled.")
                    if not listing["tags_filled"]:
                        raise RuntimeError("Product Highlights tags were not filled. Qikink requires at least one tag.")
                    if len(item["title"]) > TITLE_MAX:
                        raise RuntimeError("Product title exceeds 50 characters.")
                    submitted = submit_for_review(page, out_dir, shots, tag)
                    found = find_submitted_product(page, item["title"])
                    if found.get("qikink_status") and found["qikink_status"] != "pending_review":
                        raise RuntimeError(f"Qikink status after submit was {found['qikink_status']}, not Pending Review.")
                    if not submitted and found.get("qikink_status") != "pending_review":
                        raise RuntimeError("Submit for Review did not confirm Pending Review.")
                    created.append(
                        {
                            "title": item["title"],
                            "sku": item.get("sku") or "",
                            "product_type": item["product_type"],
                            "qikink_product": SPECS[item["product_type"]]["label"],
                            "product_id": found.get("product_id") or "",
                            "qikink_status": found.get("qikink_status") or "pending_review",
                            "retail_price_inr": item["retail_price_inr"],
                            "pricing": listing["pricing"],
                            "fit_to_print_area_clicked": item.get("fit_to_print_area_clicked"),
                            "status": "submitted_for_review",
                            "submitted_at": utc_now(),
                        }
                    )
                    existing.append({"text": item["title"] + " " + (item.get("sku") or ""), "product_id": found.get("product_id") or ""})
                except Exception as exc:
                    shots.append(shot(page, out_dir, f"{tag}-error"))
                    errors.append(redact(f"{item['title']}: {type(exc).__name__}: {exc}"))
        finally:
            context.close()
            browser.close()

    if created and not errors:
        status = "submitted_for_review"
    elif created and errors:
        status = "partial"
    elif skipped and not errors and not created:
        status = "skipped_duplicates"
    else:
        status = "error"
    result.update(
        {
            "status": status,
            "created_products": created,
            "skipped_duplicates": skipped,
            "errors": errors,
            "screenshots": shots,
        }
    )
    return result


def load_input_pack(args: argparse.Namespace) -> tuple[dict[str, Any], Path]:
    base_dir = Path.cwd()
    if args.pack:
        path = Path(args.pack)
        base_dir = path.parent.resolve()
        return normalize_pack(json.loads(path.read_text(encoding="utf-8")), args.slot_id), base_dir
    if args.pack_json_b64:
        return normalize_pack(decode_pack_b64(args.pack_json_b64), args.slot_id), base_dir
    if args.pack_url:
        return normalize_pack(fetch_json(args.pack_url), args.slot_id), base_dir
    if args.slot_id:
        return normalize_pack(fetch_slot_pack(args.slot_id), args.slot_id), base_dir
    env_b64 = os.environ.get("PACK_JSON_B64") or ""
    if env_b64.strip():
        return normalize_pack(decode_pack_b64(env_b64), os.environ.get("SLOT_ID")), base_dir
    env_url = os.environ.get("PACK_URL") or ""
    if env_url.strip():
        return normalize_pack(fetch_json(env_url.strip()), os.environ.get("SLOT_ID")), base_dir
    env_slot = os.environ.get("SLOT_ID") or ""
    if env_slot.strip():
        return normalize_pack(fetch_slot_pack(env_slot.strip()), env_slot.strip()), base_dir
    raise ValueError("Provide a pack JSON file, --pack-json-b64, --pack-url, or --slot-id.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare and optionally submit BK Bhakti Qikink POD products.")
    parser.add_argument("pack", nargs="?", help="Path to a POD pack JSON file")
    parser.add_argument("--pack-json-b64", default="")
    parser.add_argument("--pack-url", default="")
    parser.add_argument("--slot-id", default="")
    parser.add_argument("--dry-run", action="store_true", help="Process and validate only. Do not sign in to Qikink.")
    parser.add_argument("--output-dir", default="output")
    parser.add_argument("--callback-url", default="")
    parser.add_argument("--result-json", default="")
    args = parser.parse_args()

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    result_path = Path(args.result_json) if args.result_json else out_dir / "qikink-result.json"
    result: dict[str, Any] = {
        "status": "error",
        "dry_run": bool(args.dry_run),
        "slot_id": args.slot_id or None,
        "created_products": [],
        "skipped_duplicates": [],
        "errors": [],
        "products": [],
        "generated_at": utc_now(),
    }
    try:
        pack, base_dir = load_input_pack(args)
        result["slot_id"] = pack.get("slot_id") or args.slot_id or None
        prepared = []
        seen_titles: dict[str, int] = {}
        for i, product in enumerate(pack["products"]):
            if not isinstance(product, dict):
                result["errors"].append(f"Product {i + 1} is not an object.")
                continue
            try:
                item = prepare_product(product, i, base_dir, out_dir)
            except Exception as exc:
                result["errors"].append(redact(f"Product {i + 1}: {type(exc).__name__}: {exc}"))
                continue
            key = item["title"].lower()
            if key in seen_titles:
                item["duplicate_in_pack"] = True
                result["skipped_duplicates"].append({"title": item["title"], "reason": "duplicate title inside this pack"})
            else:
                seen_titles[key] = i
            prepared.append(item)
            if not item["qc_passed"]:
                result["errors"].append(f"{item['title']}: QC failed {json.dumps(item['qc'])}")
        result["products"] = prepared

        if args.dry_run:
            result["status"] = "dry_run_ok" if prepared and not result["errors"] else "dry_run_failed"
            result["qikink_touched"] = False
            result["note"] = "Dry-run completed image processing and validation only. Qikink was not opened."
        else:
            live_items = [p for p in prepared if not p.get("duplicate_in_pack")]
            if not live_items:
                result["status"] = "error"
                result["errors"].append("No products left to submit.")
            else:
                result = run_live(live_items, out_dir, result)
    except Exception as exc:
        result["status"] = "error"
        result["errors"].append(redact(f"{type(exc).__name__}: {exc}"))
        log(redact(traceback.format_exc()))

    callback_url = args.callback_url or os.environ.get("CALLBACK_URL") or ""
    if callback_url and not args.dry_run:
        result["callback"] = post_callback(callback_url, result)
    elif callback_url and args.dry_run:
        result["callback"] = {"sent": False, "reason": "dry-run does not call back"}

    write_result(result_path, result)
    log(json.dumps({k: result.get(k) for k in ("status", "slot_id", "dry_run", "errors")}, ensure_ascii=False))
    if result["status"] in {"dry_run_ok", "submitted_for_review", "skipped_duplicates"}:
        return 0
    if result["status"] == "needs_user_login":
        return 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
