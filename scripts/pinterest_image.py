"""
Generates a vertical Pin image (Pinterest's recommended 2:3 ratio,
1000x1500) per article. If the article has a real photo (from
stock_image.py), uses it as a full-bleed background with a dark
gradient overlay for text legibility -- this is how most well-
performing recipe Pins actually look (photo-forward, not a plain
graphic card). Falls back to the same gradient+text treatment as
cover_image.py, scaled to Pin dimensions, when only the generated
cover exists.
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

import brand as brand_logo
from cover_image import FONT_CANDIDATES, PALETTE, _gradient, _load_font, _wrap_title
import hashlib

PROJECT_ROOT = Path(__file__).resolve().parent.parent
COVERS_DIR = PROJECT_ROOT / "site" / "static" / "covers"
PINS_DIR = PROJECT_ROOT / "site" / "static" / "pins"

PIN_SIZE = (1000, 1500)  # 2:3 -- Pinterest's recommended Pin aspect ratio
MARGIN = 70


def _crop_to_fill(img: Image.Image, target_size: tuple[int, int]) -> Image.Image:
    """Resize + center-crop an image to exactly fill target_size,
    preserving aspect ratio (equivalent to CSS object-fit: cover)."""
    target_w, target_h = target_size
    src_w, src_h = img.size
    scale = max(target_w / src_w, target_h / src_h)
    new_w, new_h = round(src_w * scale), round(src_h * scale)
    img = img.resize((new_w, new_h), Image.LANCZOS)
    left = (new_w - target_w) // 2
    top = (new_h - target_h) // 2
    return img.crop((left, top, left + target_w, top + target_h))


def _photo_based_pin(photo_path: Path, title: str, brand: str) -> Image.Image:
    base = Image.open(photo_path).convert("RGB")
    base = _crop_to_fill(base, PIN_SIZE)

    overlay_height = int(PIN_SIZE[1] * 0.42)
    overlay = Image.new("RGBA", PIN_SIZE, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for y in range(overlay_height):
        alpha = int(200 * (y / overlay_height) ** 1.5)
        y_pos = PIN_SIZE[1] - overlay_height + y
        draw.line([(0, y_pos), (PIN_SIZE[0], y_pos)], fill=(0, 0, 0, alpha))

    img = Image.alpha_composite(base.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(img)

    max_text_width = PIN_SIZE[0] - 2 * MARGIN
    font_size = 58
    font = _load_font(FONT_CANDIDATES, font_size)
    lines = _wrap_title(draw, title, font, max_text_width, max_lines=4)
    while len(lines) > 4 and font_size > 36:
        font_size -= 4
        font = _load_font(FONT_CANDIDATES, font_size)
        lines = _wrap_title(draw, title, font, max_text_width, max_lines=4)

    line_height = int(font_size * 1.25)
    y = PIN_SIZE[1] - MARGIN - line_height * len(lines) - 50
    for line in lines:
        draw.text((MARGIN, y), line, font=font, fill=(255, 255, 255))
        y += line_height

    if brand and not brand_logo.paste_logo(img, MARGIN, PIN_SIZE[1] - MARGIN + 40, 76):
        brand_font = _load_font(FONT_CANDIDATES, 32)
        draw.text((MARGIN, PIN_SIZE[1] - MARGIN), brand, font=brand_font, fill=(255, 255, 255))
    return img


def _gradient_based_pin(title: str, slug: str, brand: str) -> Image.Image:
    palette_index = int(hashlib.sha256(slug.encode("utf-8")).hexdigest(), 16) % len(PALETTE)
    c1, c2 = PALETTE[palette_index]
    img = _gradient(*PIN_SIZE, c1, c2)
    draw = ImageDraw.Draw(img)

    max_text_width = PIN_SIZE[0] - 2 * MARGIN
    font_size = 64
    font = _load_font(FONT_CANDIDATES, font_size)
    lines = _wrap_title(draw, title, font, max_text_width, max_lines=5)
    while len(lines) > 5 and font_size > 36:
        font_size -= 4
        font = _load_font(FONT_CANDIDATES, font_size)
        lines = _wrap_title(draw, title, font, max_text_width, max_lines=5)

    line_height = int(font_size * 1.25)
    block_height = line_height * len(lines)
    y = (PIN_SIZE[1] - block_height) // 2
    for line in lines:
        draw.text((MARGIN, y), line, font=font, fill=(255, 255, 255))
        y += line_height

    if brand and not brand_logo.paste_logo(img, MARGIN, PIN_SIZE[1] - MARGIN + 40, 76):
        brand_font = _load_font(FONT_CANDIDATES, 32)
        draw.text((MARGIN, PIN_SIZE[1] - MARGIN), brand, font=brand_font, fill=(255, 255, 255))
    return img


def generate_pin_image(cover_path: str, title: str, slug: str, brand: str = "Nourish") -> str:
    """cover_path is the site-relative path already chosen for the
    article (e.g. "/covers/foo.jpg" or "/covers/foo.png") -- if it's a
    real photo (.jpg), build a photo-based Pin; if it's our generated
    .png cover, build a matching gradient-based Pin instead of reusing
    the square graphic at the wrong aspect ratio. Returns the site-
    relative path to the new Pin image."""
    PINS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = PINS_DIR / f"{slug}.jpg"

    local_cover = COVERS_DIR / Path(cover_path).name
    if local_cover.suffix.lower() in (".jpg", ".jpeg") and local_cover.exists():
        img = _photo_based_pin(local_cover, title, brand)
    else:
        img = _gradient_based_pin(title, slug, brand)

    img.save(out_path, format="JPEG", quality=88)
    return f"/pins/{slug}.jpg"
