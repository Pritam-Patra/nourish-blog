"""
The Nourish logo for generated images (covers, Pins, Shorts). The PNGs
are built by make_brand.py and committed under site/static/brand/.
"""

from functools import lru_cache
from pathlib import Path

from PIL import Image

BRAND_DIR = Path(__file__).resolve().parent.parent / "site" / "static" / "brand"
LOGO_WHITE = BRAND_DIR / "logo-white-900.png"  # mark + white wordmark, transparent
LOGO_DARK = BRAND_DIR / "logo-dark-900.png"    # mark + dark wordmark, transparent
MARK = BRAND_DIR / "mark-256.png"              # mark only, transparent


@lru_cache(maxsize=8)
def _scaled(path: Path, height: int) -> Image.Image:
    im = Image.open(path).convert("RGBA")
    return im.resize((round(im.width * height / im.height), height), Image.LANCZOS)


def logo(height: int, white: bool = True, mark_only: bool = False) -> Image.Image | None:
    """The logo scaled to height px (RGBA), or None if the file is missing."""
    path = MARK if mark_only else (LOGO_WHITE if white else LOGO_DARK)
    return _scaled(path, height).copy() if path.exists() else None


def paste_logo(img: Image.Image, x: int, bottom: int, height: int) -> bool:
    """Pastes the white logo with its bottom edge at `bottom`. Returns False
    (and changes nothing) if the logo file is missing, so callers can fall
    back to plain text."""
    lg = logo(height)
    if lg is None:
        return False
    img.paste(lg, (x, bottom - height), lg)
    return True
