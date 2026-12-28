#!/usr/bin/env python3
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
candidates = [
    ROOT / "samples" / "lal-kitab-hub" / "image-01.jpg",
    ROOT / "samples" / "lal-kitab-hub" / "image-01.png",
]
src = next(p for p in candidates if p.is_file())
out = ROOT / "output" / "lal-kitab-hub-sample-thumb.png"
out.parent.mkdir(parents=True, exist_ok=True)
img = Image.open(src).convert("RGB")
w, h = 1080, 1920
scale = max(w / img.width, h / img.height)
img = img.resize((int(img.width * scale), int(img.height * scale)), Image.Resampling.LANCZOS)
left = (img.width - w) // 2
top = (img.height - h) // 2
img = img.crop((left, top, left + w, top + h))
shade = Image.new("RGBA", (w, h), (0, 0, 0, 0))
draw = ImageDraw.Draw(shade)
draw.rectangle((0, 980, w, 1920), fill=(20, 8, 0, 150))
img = Image.alpha_composite(img.convert("RGBA"), shade)
draw = ImageDraw.Draw(img)
font_paths = [
    "/usr/share/fonts/truetype/noto/NotoSansTamil-Bold.ttf",
    "/usr/share/fonts/truetype/lohit-tamil/Lohit-Tamil.ttf",
]
font_path = next(p for p in font_paths if Path(p).is_file())
font_big = ImageFont.truetype(font_path, 92)
font_small = ImageFont.truetype(font_path, 78)

def center(text, y, font, fill):
    box = draw.textbbox((0, 0), text, font=font)
    tw = box[2] - box[0]
    draw.text(((w - tw) / 2, y), text, font=font, fill=fill, stroke_width=6, stroke_fill=(40, 16, 0, 255))

center("கடன் தொல்லை தீர", 1180, font_big, (255, 214, 90, 255))
center("லால் கிதாப் பரிகாரங்கள்", 1360, font_small, (255, 248, 230, 255))
img.convert("RGB").save(out, "PNG")
print(out)
