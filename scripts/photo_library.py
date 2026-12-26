"""
Reuses the e-book photo library (products/books/images/) for blog
articles and Shorts:

  - match_dish(...)      finds the library recipe an article is about
  - dish_cover(...)      article cover cut from that recipe's dish photo
  - ingredient_keys(...) ingredient photos for an article's ingredient list
  - dish_slide / ingredient_slide   9:16 slides for Shorts

The photos are AI-generated (Cloudflare Workers AI, FLUX.1 schnell);
callers credit them the same way as other AI images.
"""

import json
import re
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BOOKS = PROJECT_ROOT / "products" / "books"
sys.path.insert(0, str(BOOKS))
import images as _lib  # noqa: E402
from recipes import LIBRARY  # noqa: E402

SITE_STATIC = PROJECT_ROOT / "site" / "static"
SITE_ING = SITE_STATIC / "ingredients"
SITE_DATA = PROJECT_ROOT / "site" / "data" / "ingredients.json"
FONT = PROJECT_ROOT / "products" / "meal-plan" / "fonts" / "Poppins-SemiBold.ttf"
CREDIT = "AI-generated image"

# Words that describe the cooking style rather than the dish.
_NOISE = r"\b(light|less-oil|whole-wheat|whole wheat|homemade|home-style|air-fryer|pan-cooked|steamed|baked|tawa|easy|simple)\b"


def _core(name):
    n = re.sub(r"\(.*?\)", " ", name.lower())
    n = re.sub(_NOISE, " ", n)
    return re.sub(r"[^a-z ]+", " ", n).split()


def _words(text):
    return re.sub(r"[^a-z ]+", " ", (text or "").lower()).split()


def match_dish(*texts):
    """Recipe id whose full name (minus style words like "light") appears
    as a phrase in any of the texts, longest name first. Only returns a
    recipe whose dish photo exists. None if nothing fits."""
    hay = [" " + " ".join(_words(t)) + " " for t in texts if t]
    best, best_len = None, 0
    for rid, r in LIBRARY.items():
        core = _core(r.name)
        if not core or len(" ".join(core)) < 5:
            continue
        phrase = " " + " ".join(core) + " "
        if any(phrase in h for h in hay) and len(phrase) > best_len:
            if (_lib.DISH_DIR / f"{rid}.jpg").exists():
                best, best_len = rid, len(phrase)
    return best


def _cover_crop(img, w, h):
    return _lib._fit(img, (w, h))


def dish_cover(rid, slug, width=1200, height=630):
    """Writes site/static/covers/<slug>.jpg from the dish photo and
    returns {"path", "credit"} like ai_image.generate_ai_cover."""
    src = Image.open(_lib.DISH_DIR / f"{rid}.jpg").convert("RGB")
    out = SITE_STATIC / "covers" / f"{slug}.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    _cover_crop(src, width, height).save(out, quality=85, optimize=True)
    return {"path": f"/covers/{slug}.jpg", "credit": CREDIT}


def ingredient_keys(lines, limit=8):
    keys = _lib.ingredient_keys_for_lines([str(x) for x in lines or []], limit=20)
    return [k for k in keys if (_lib.ING_DIR / f"{k}.jpg").exists()][:limit]


def label(key):
    return _lib.ING_BY_KEY[key][0]


def sync_site_assets():
    """Copies the ingredient photos the site can show into
    site/static/ingredients/ (small web size) and writes their labels to
    site/data/ingredients.json for the article template."""
    SITE_ING.mkdir(parents=True, exist_ok=True)
    labels = {}
    for key, lab, _, _ in _lib.INGREDIENTS:
        src = _lib.ING_DIR / f"{key}.jpg"
        if not src.exists():
            continue
        labels[key] = lab
        out = SITE_ING / f"{key}.jpg"
        if not out.exists() or out.stat().st_mtime < src.stat().st_mtime:
            Image.open(src).convert("RGB").resize((240, 240), Image.LANCZOS).save(out, quality=80, optimize=True)
    SITE_DATA.parent.mkdir(parents=True, exist_ok=True)
    SITE_DATA.write_text(json.dumps(labels, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return labels


# ---------------------------------------------------------------- Shorts

def dish_slide(rid, out_path, size=(1080, 1920)):
    """Square dish photo centred on a blurred, darkened copy of itself,
    so it fills a 9:16 frame without being blown up."""
    W, H = size
    src = Image.open(_lib.DISH_DIR / f"{rid}.jpg").convert("RGB")
    bg = _cover_crop(src, W, H).filter(ImageFilter.GaussianBlur(40))
    bg = Image.blend(bg, Image.new("RGB", (W, H), (0, 0, 0)), 0.35)
    fg = src.resize((W, W), Image.LANCZOS)
    bg.paste(fg, (0, (H - W) // 2))
    bg.save(out_path, quality=90)
    return out_path


def ingredient_slide(keys, out_path, size=(1080, 1920)):
    """2-column grid of ingredient photos with labels; None if there are
    fewer than 4 to show."""
    keys = keys[:6]
    if len(keys) < 4:
        return None
    W, H = size
    img = Image.new("RGB", (W, H), (250, 246, 238))
    d = ImageDraw.Draw(img)
    title_font = ImageFont.truetype(str(FONT), 76)
    label_font = ImageFont.truetype(str(FONT), 40)
    d.text((W // 2, 170), "You'll need", font=title_font, fill=(28, 38, 32), anchor="mm")
    cols, gap, tile = 2, 40, 460
    rows = (len(keys) + 1) // 2
    total_h = rows * (tile + 80) - 20
    y0 = 290 + max(0, (H - 290 - 120 - total_h) // 2)
    x0 = (W - (cols * tile + gap)) // 2
    for n, k in enumerate(keys):
        r, c = divmod(n, cols)
        x, y = x0 + c * (tile + gap), y0 + r * (tile + 80)
        img.paste(Image.open(_lib.ING_DIR / f"{k}.jpg").convert("RGB").resize((tile, tile), Image.LANCZOS), (x, y))
        d.text((x + tile // 2, y + tile + 36), label(k), font=label_font, fill=(60, 70, 64), anchor="mm")
    img.save(out_path, quality=90)
    return out_path


if __name__ == "__main__":
    print(f"{len(sync_site_assets())} ingredient photos synced to the site")
