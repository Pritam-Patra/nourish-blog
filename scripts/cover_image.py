"""
Generates a branded cover/hero image per article -- a diagonal gradient
plus the article title, rendered locally with Pillow. No stock-photo
API, no account, no risk of a model (or a search query) picking a
photo that doesn't actually match the article.

Deterministic: the gradient is picked from a small curated palette by
hashing the slug, so a given article always renders the same cover
across runs (stable git diffs, no pointless re-renders).
"""

import hashlib
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import brand as brand_logo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
COVERS_DIR = PROJECT_ROOT / "site" / "static" / "covers"

CANVAS_SIZE = (1200, 630)  # 1.91:1 -- standard OG-image ratio, also works as a card thumbnail
MARGIN = 90

PALETTE = [
    ((22, 163, 74), (20, 83, 45)),    # fresh green
    ((13, 148, 136), (19, 78, 74)),   # teal
    ((234, 88, 12), (124, 45, 18)),   # citrus orange
    ((220, 38, 38), (127, 29, 29)),   # tomato red
    ((217, 119, 6), (120, 53, 15)),   # turmeric gold
    ((5, 150, 105), (6, 78, 59)),     # emerald
]

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]
BRAND_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "C:/Windows/Fonts/arial.ttf",
]


def _load_font(candidates: list[str], size: int) -> ImageFont.FreeTypeFont:
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size=size)


def _gradient(width: int, height: int, c1: tuple, c2: tuple) -> Image.Image:
    t = np.add.outer(np.linspace(0.0, 1.0, height), np.linspace(0.0, 1.0, width)) / 2
    arr = np.empty((height, width, 3), dtype=np.uint8)
    for i in range(3):
        arr[:, :, i] = (c1[i] + (c2[i] - c1[i]) * t).astype(np.uint8)
    return Image.fromarray(arr)


def _wrap_title(draw: ImageDraw.ImageDraw, title: str, font: ImageFont.FreeTypeFont, max_width: int, max_lines: int = 3) -> list[str]:
    words = title.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if draw.textlength(candidate, font=font) <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
        if len(lines) == max_lines:
            break
    if current and len(lines) < max_lines:
        lines.append(current)
    if len(lines) == max_lines and draw.textlength(lines[-1], font=font) > max_width:
        while lines[-1] and draw.textlength(lines[-1] + "...", font=font) > max_width:
            lines[-1] = lines[-1][:-1].rstrip()
        lines[-1] += "..."
    return lines


def generate_cover(title: str, slug: str, brand: str = "Nourish") -> str:
    """Writes site/static/covers/<slug>.png and returns the site-relative
    URL path ("/covers/<slug>.png") to store in frontmatter."""
    palette_index = int(hashlib.sha256(slug.encode("utf-8")).hexdigest(), 16) % len(PALETTE)
    c1, c2 = PALETTE[palette_index]

    img = _gradient(*CANVAS_SIZE, c1, c2)
    draw = ImageDraw.Draw(img)

    # Subtle decorative circle for texture -- outline only (no fill: a
    # fill tuple's alpha channel is silently ignored on an RGB-mode
    # image, which previously rendered this as solid white and clipped
    # the title text underneath it).
    circle_r = 200
    draw.ellipse(
        [CANVAS_SIZE[0] - circle_r * 0.7, -circle_r * 0.8, CANVAS_SIZE[0] + circle_r * 1.1, circle_r * 1.1],
        outline=(255, 255, 255),
        width=2,
    )

    max_text_width = CANVAS_SIZE[0] - 2 * MARGIN - 140
    title_font_size = 64
    title_font = _load_font(FONT_CANDIDATES, title_font_size)
    lines = _wrap_title(draw, title, title_font, max_text_width)
    while len(lines) > 3 and title_font_size > 36:
        title_font_size -= 4
        title_font = _load_font(FONT_CANDIDATES, title_font_size)
        lines = _wrap_title(draw, title, title_font, max_text_width)

    line_height = int(title_font_size * 1.25)
    block_height = line_height * len(lines)
    y = (CANVAS_SIZE[1] - block_height) // 2 - 20
    for line in lines:
        draw.text((MARGIN, y), line, font=title_font, fill=(255, 255, 255))
        y += line_height

    if brand and not brand_logo.paste_logo(img, MARGIN, CANVAS_SIZE[1] - MARGIN + 40, 62):
        brand_font = _load_font(BRAND_FONT_CANDIDATES, 28)
        draw.text((MARGIN, CANVAS_SIZE[1] - MARGIN), brand, font=brand_font, fill=(255, 255, 255))

    COVERS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = COVERS_DIR / f"{slug}.png"
    img.save(out_path, format="PNG", optimize=True)
    return f"/covers/{slug}.png"


def generate_brand_card(tagline: str = "Healthy recipes, home cooking and practical nutrition") -> str:
    """The site-wide share image (covers/default.png): big centred logo + tagline."""
    img = _gradient(*CANVAS_SIZE, (41, 37, 36), (20, 18, 16))
    lg = brand_logo.logo(150)
    if lg is not None:
        img.paste(lg, ((CANVAS_SIZE[0] - lg.width) // 2, 190), lg)
    draw = ImageDraw.Draw(img)
    font = _load_font(BRAND_FONT_CANDIDATES, 38)
    draw.text((CANVAS_SIZE[0] // 2, 420), tagline, font=font, fill=(250, 250, 249), anchor="mm")
    COVERS_DIR.mkdir(parents=True, exist_ok=True)
    img.save(COVERS_DIR / "default.png", format="PNG", optimize=True)
    return "/covers/default.png"


if __name__ == "__main__":
    print(generate_brand_card())
