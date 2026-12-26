"""
Photos for articles (and Shorts scenes), trying free sources in order:

  1. FLUX.1 schnell on Cloudflare Workers AI (CLOUDFLARE_AI_TOKEN +
     CLOUDFLARE_ACCOUNT_ID; 10,000 free neurons a day, ~170 photos)
  2. FLUX.1 schnell Free on Together AI (TOGETHER_API_KEY, free account)
  3. Pollinations.ai gen API (POLLINATIONS_TOKEN = an sk_ key from
     enter.pollinations.ai; FLUX schnell, then Z-Image Turbo, paid from
     the account's pollen balance)
  4. Pexels real photos (PEXELS_API_KEY, free; no attribution required)
  5. Pixabay real photos (PIXABAY_API_KEY, free; no attribution required)
  6. Openverse openly licensed photos (no key; CC0 / public domain, plus
     CC BY where the caller records the credit)

Free-every-day sources come first and paid-per-image ones last among the
AI sources. Each source has its own fallback: a second model
(Pollinations), a retry after a short rate limit (FLUX), or a
shorter search when the full one finds nothing (stock photos). A source
without its key is skipped; one that runs out of quota or refuses us is
switched off for the rest of the run. Every image is
checked before it is used (opens, big enough, not a blank or
single-colour frame). Nothing here raises: a caller gets None and
decides what to fall back to. `last_credit` holds the photo credit of
the last image made (AI-generated, or the stock photographer).
"""

import base64
import io
import os
import random
import re
import time
from pathlib import Path
from urllib.parse import quote

import requests
from PIL import Image, ImageStat

import photo_library

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC = PROJECT_ROOT / "site" / "static"
COVERS_DIR = STATIC / "covers"
POST_IMG_DIR = STATIC / "images" / "posts"

POLLINATIONS = "https://gen.pollinations.ai/image/"
# Cheapest first: FLUX.1 schnell (0.002 pollen), then Z-Image Turbo (0.004).
POLLINATIONS_MODELS = "flux,zimage"
STYLE = ("appetizing professional food photography, natural window light, shallow depth of field, "
         "realistic, high detail, no text, no watermark, no people, no hands, no faces")
CREDIT = "AI-generated image"
MAX_BODY_PHOTOS = 3
SOURCES = ("flux", "together", "pollinations", "pexels", "pixabay", "openverse")
STOCK = ("pexels", "pixabay", "openverse")
OPENVERSE_UA = "NourishSiteImages/1.0 (+https://autonomous-money-making-system.pages.dev)"

_off: set[str] = set()         # sources out of quota / refusing us, for the rest of the run
_used_stock: set[str] = set()  # stock photos already used this run (no repeats)
last_credit = CREDIT


def valid_image(path: Path) -> bool:
    """True if the file is a real, non-blank photo."""
    try:
        if path.stat().st_size < 8_000:
            return False
        with Image.open(path) as im:
            im.load()
            if min(im.size) < 256:
                return False
            stat = ImageStat.Stat(im.convert("L").resize((64, 64)))
            return stat.stddev[0] >= 8  # flat colour / blank frame
    except Exception:
        return False


# ------------------------------------------------------------ AI sources

def _flux(prompt: str, width: int, height: int) -> Image.Image | None:
    if not (os.environ.get("CLOUDFLARE_AI_TOKEN") and os.environ.get("CLOUDFLARE_ACCOUNT_ID")):
        return None
    lib = photo_library._lib
    try:
        try:
            return lib._generate(prompt)
        except lib.QuotaExhausted as e:
            # A 429 can be a short rate limit, not the daily allowance:
            # wait once and retry before giving up on FLUX for the run.
            print(f"[images] FLUX said: {str(e)[:200]} -- retrying in 60s")
            time.sleep(60)
            return lib._generate(prompt)
    except lib.QuotaExhausted as e:
        print(f"[images] FLUX daily quota used up ({str(e)[:200]}); using the other sources for the rest of this run")
        _off.add("flux")
    except SystemExit as e:  # _generate exits on 400/401/403
        print(f"[images] FLUX refused the request ({e})")
        _off.add("flux")
    except Exception as e:
        print(f"[images] FLUX failed: {e}")
    return None


def _dims(width: int, height: int, longest: int = 1024) -> tuple[int, int]:
    s = longest / max(width, height)
    return max(256, round(width * s / 64) * 64), max(256, round(height * s / 64) * 64)



def _together(prompt: str, width: int, height: int) -> Image.Image | None:
    key = os.environ.get("TOGETHER_API_KEY")
    if not key:
        return None
    w, h = _dims(width, height)
    model = os.environ.get("TOGETHER_IMAGE_MODEL") or "black-forest-labs/FLUX.1-schnell-Free"
    try:
        r = requests.post("https://api.together.xyz/v1/images/generations",
                          headers={"Authorization": f"Bearer {key}"}, timeout=120,
                          json={"model": model, "prompt": prompt, "width": w, "height": h,
                                "steps": 4, "n": 1, "response_format": "b64_json"})
        if r.status_code == 200:
            data = base64.b64decode(r.json()["data"][0]["b64_json"])
            return Image.open(io.BytesIO(data)).convert("RGB")
        print(f"[images] Together HTTP {r.status_code}: {r.text[:200]}")
        if r.status_code in (400, 401, 402, 403, 404) or (r.status_code == 429 and "quota" in r.text.lower()):
            _off.add("together")
    except Exception as e:
        print(f"[images] Together error: {e}")
    return None


def _pollinations(prompt: str, width: int, height: int, attempts: int = 3) -> Image.Image | None:
    url = POLLINATIONS + quote(prompt)
    token = os.environ.get("POLLINATIONS_TOKEN")
    if not token:  # the gen API serves only cached URLs without a key
        return None
    headers = {"Authorization": f"Bearer {token}"}
    for i in range(attempts):
        try:
            r = requests.get(url, headers=headers, timeout=75,
                             params={"model": POLLINATIONS_MODELS, "width": width, "height": height,
                                     "seed": random.randint(0, 2**31 - 1)})
            if r.status_code == 200 and r.headers.get("Content-Type", "").startswith("image/"):
                return Image.open(io.BytesIO(r.content)).convert("RGB")
            print(f"[images] Pollinations HTTP {r.status_code} (attempt {i + 1}/{attempts}): {r.text[:200]}")
            if r.status_code in (401, 402, 403):  # wants an account/payment: retrying won't help
                _off.add("pollinations")
                return None
        except Exception as e:
            print(f"[images] Pollinations error (attempt {i + 1}/{attempts}): {e}")
        if i + 1 < attempts:
            time.sleep(15 * (i + 1))
    return None


# ------------------------------------------------------------ stock photos

_FILLER = re.compile(r"\b(a|an|the|of|in|on|with|and|for|ready|to|eat|being|close-up|top-down|photo|that|"
                     r"illustrates|simple|fresh|served|plated|mid-preparation|laid|out|table|setting|side)\b", re.I)


def _query(subject: str) -> str:
    """Short stock-photo search from an image subject."""
    first = re.split(r"[,.;:'\"]| for a video about ", subject)[0]
    words = _FILLER.sub(" ", first).split()
    return " ".join(words[:5]) or first[:40]


def _queries(subject: str) -> list[str]:
    """The search, then shorter fallbacks that keep only the dish words
    ('bowl dal tadka rice' -> 'dal tadka'), for when the full one finds
    nothing."""
    q = _query(subject)
    words = q.split()
    dish = [w for w in words if w.lower() not in _GENERIC]
    out = [q, " ".join(dish[:3]), " ".join(dish[:2])]
    return [x for i, x in enumerate(out) if x and x not in out[:i]]


_GENERIC = {"bowl", "plate", "glass", "cup", "mug", "jar", "pot", "pan", "slice", "piece", "serving", "raw",
            "ingredients", "cooked", "cooking", "wooden", "kitchen", "stove", "top-down"}
_OV_LICENSE = {"cc0": "CC0", "pdm": "public domain", "by": "CC BY"}


def _openverse_hits(q: str, allow_by: bool) -> list[tuple[str, str, str]] | None:
    r = requests.get("https://api.openverse.org/v1/images/", timeout=30, headers={"User-Agent": OPENVERSE_UA},
                     params={"q": q[:100], "license": "cc0,pdm,by" if allow_by else "cc0,pdm",
                             "mature": "false", "page_size": 20})
    if r.status_code != 200:
        return _stock_fail("openverse", r.status_code)
    hits = []
    for p in r.json().get("results", []):
        if (p.get("width") or 0) < 800 and (p.get("height") or 0) < 800:
            continue
        lic = _OV_LICENSE.get(p.get("license"), str(p.get("license")).upper())
        if p.get("license") == "by":
            lic += f" {p.get('license_version') or ''}".rstrip()
        by = p.get("creator") or "unknown author"
        hits.append((str(p["id"]), p["url"], f'Photo by {by} ({lic}), via Openverse'))
    return hits


def _stock_hits(source: str, key: str, q: str, portrait: bool) -> list[tuple[str, str, str]] | None:
    if source == "pexels":
        r = requests.get("https://api.pexels.com/v1/search", headers={"Authorization": key}, timeout=30,
                         params={"query": q, "per_page": 20, "orientation": "portrait" if portrait else "landscape"})
        if r.status_code != 200:
            return _stock_fail(source, r.status_code)
        return [(str(p["id"]), p["src"]["large2x"], f'Photo by {p.get("photographer") or "a photographer"} on Pexels')
                for p in r.json().get("photos", [])]
    r = requests.get("https://pixabay.com/api/", timeout=30,
                     params={"key": key, "q": q[:100], "image_type": "photo", "safesearch": "true",
                             "per_page": 20, "orientation": "vertical" if portrait else "horizontal"})
    if r.status_code != 200:
        return _stock_fail(source, r.status_code)
    return [(str(p["id"]), p["largeImageURL"], f'Photo by {p.get("user") or "a photographer"} on Pixabay')
            for p in r.json().get("hits", [])]


def _stock_fail(source: str, status: int) -> None:
    print(f"[images] {source} HTTP {status}")
    if status in (400, 401, 403, 429):
        _off.add(source)
    return None


def _stock(source: str, subject: str, width: int, height: int,
           allow_by: bool = False) -> tuple[Image.Image, str] | None:
    key = {"pexels": os.environ.get("PEXELS_API_KEY"), "pixabay": os.environ.get("PIXABAY_API_KEY"),
           "openverse": "none needed"}[source]
    if not key:
        return None
    for q in _queries(subject):
        if source in _off:
            return None
        try:
            if source == "openverse":
                hits = _openverse_hits(q, allow_by) or []
            else:
                hits = _stock_hits(source, key, q, height > width) or []
        except Exception as e:
            print(f"[images] {source} error: {e}")
            return None
        for pid, url, credit in hits[:6]:
            if f"{source}:{pid}" in _used_stock:
                continue
            try:
                r = requests.get(url, timeout=60, headers={"User-Agent": OPENVERSE_UA})
                if r.status_code != 200:
                    continue
                img = Image.open(io.BytesIO(r.content)).convert("RGB")
            except Exception:
                continue
            if min(img.size) < 400:
                continue
            _used_stock.add(f"{source}:{pid}")
            print(f"[images] {source} search {q!r}")
            return img, credit
        print(f"[images] {source}: nothing for {q!r}")
    return None


# ------------------------------------------------------------ public API

def _make(source: str, subject: str, prompt: str, width: int, height: int,
          allow_by: bool = False) -> tuple[Image.Image, str] | None:
    if source in STOCK:
        return _stock(source, subject, width, height, allow_by)
    fn = {"flux": _flux, "together": _together, "pollinations": _pollinations}[source]
    img = fn(prompt, width, height)
    return (img, CREDIT) if img is not None else None


def generate(subject: str, out_path: Path, size: tuple[int, int], fit: bool = True,
             allow_by: bool = False) -> str | None:
    """Makes one photo of `subject` at out_path (JPEG). Returns the source
    used (see SOURCES) or None if no valid image was made, and sets
    last_credit. fit=False keeps the source's frame (the Shorts renderer
    crops). allow_by=True lets Openverse use CC BY photos: only for
    callers that publish last_credit next to the photo."""
    global last_credit
    prompt = f"{subject}. {STYLE}"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    for source in SOURCES:
        if source in _off:
            continue
        made = _make(source, subject, prompt, *size, allow_by=allow_by)
        if made is None:
            continue
        img, credit = made
        if fit:
            img = photo_library._lib._fit(img, size)
        img.save(out_path, "JPEG", quality=88)
        if valid_image(out_path):
            print(f"[images] {source}: {out_path.parent.name}/{out_path.name}")
            last_credit = credit
            return source
        print(f"[images] {source} gave a blank or broken image; discarding")
        out_path.unlink(missing_ok=True)
    return None


def cover(subject: str, slug: str) -> str | None:
    """1200x630 cover at /covers/<slug>.jpg; returns the site path or None
    (credit in last_credit)."""
    if generate(f"{subject}, plated and ready to eat", COVERS_DIR / f"{slug}.jpg", (1200, 630), allow_by=True):
        return f"/covers/{slug}.jpg"
    return None


# ------------------------------------------------------------ body photos

_SKIP = re.compile(r"ingredient|related|product|reference|faq|question|disclosure|sources", re.I)
_HINTS = [
    (re.compile(r"instruction|method|step|how to|direction|preparation|make", re.I),
     "{d} being cooked in a pan on the stove, mid-preparation, close-up"),
    (re.compile(r"nutrition|health|benefit|protein|fibre|fiber|why", re.I),
     "fresh raw ingredients for {d} laid out on a wooden kitchen table, top-down"),
    (re.compile(r"tip|variation|serv|storage|store|swap|pair", re.I),
     "{d} served in a bowl with a simple side, ready to eat, table setting"),
]
_H2 = re.compile(r"^## +(.+?)\s*$", re.M)


def _hint(heading: str, dish: str) -> str:
    for pat, tpl in _HINTS:
        if pat.search(heading):
            return tpl.format(d=dish)
    return f"{dish}, a photo that illustrates '{heading}'"


def has_body_photos(body: str) -> bool:
    return "/images/posts/" in body


def add_body_photos(body: str, dish: str, slug: str, limit: int = MAX_BODY_PHOTOS) -> tuple[str, int]:
    """Puts up to `limit` photos into the article, each right under one
    of its H2 headings. Returns (new body, photos added)."""
    heads = [m for m in _H2.finditer(body) if not _SKIP.search(m.group(1))][:limit]
    made = 0
    # Insert from the bottom up so earlier match offsets stay valid.
    for n, m in reversed(list(enumerate(heads, start=1))):
        heading = m.group(1).strip().strip("#").strip()
        out = POST_IMG_DIR / slug / f"{n}.jpg"
        if not generate(_hint(heading, dish), out, (1200, 800), allow_by=True):
            continue
        alt = f"{dish} - {heading}".replace('"', "").replace("[", "").replace("]", "")
        tag = f"\n\n![{alt}](/images/posts/{slug}/{n}.jpg)\n"
        if "CC BY" in last_credit:  # attribution required: caption under the photo
            tag += f"\n*{last_credit}*\n"
        body = body[:m.end()] + tag + body[m.end():]
        made += 1
    return body, made
