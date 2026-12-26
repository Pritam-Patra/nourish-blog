"""
AI-generated cover photos via Pollinations.ai -- free, no API key, no
account, no rate-limit headaches (replaces the old Wikimedia Commons
stock-photo path, which was spending most of a CI run retrying 429s
from GitHub's shared runner IPs and still falling back to the plain
generated-gradient cover most of the time anyway -- see stock_image.py's
git history). Single request per article, bounded by one timeout, with
the same generated-gradient cover as the fallback on any failure.

No attribution is required for Pollinations output, but the image is
disclosed as AI-generated in the post frontmatter for transparency,
same spirit as the sitewide AI-assistance disclosure for article text.
"""

import random
from pathlib import Path
from urllib.parse import quote

import requests

PROJECT_ROOT = Path(__file__).resolve().parent.parent
COVERS_DIR = PROJECT_ROOT / "site" / "static" / "covers"

POLLINATIONS_BASE = "https://image.pollinations.ai/prompt/"
WIDTH = 1200
HEIGHT = 630

CREDIT_TEXT = "AI-generated image"


def generate_ai_cover(query: str, slug: str, width: int = WIDTH, height: int = HEIGHT) -> dict | None:
    """Returns {"path": "/covers/<slug>.jpg", "credit": CREDIT_TEXT} on
    success, or None on any failure (caller falls back to
    cover_image.generate_cover()). Never raises."""
    query = (query or "").strip()
    if not query:
        return None

    prompt = f"professional food photography of {query}, appetizing, natural lighting, no text, no watermark"
    url = POLLINATIONS_BASE + quote(prompt)

    try:
        resp = requests.get(
            url,
            # Pollinations derives a deterministic seed from the prompt
            # text when none is given -- confirmed by a real run where
            # 4 closely-worded variant prompts ("X", "X, close-up", "X,
            # on a plate", ...) for one Shorts slideshow all rendered as
            # the same image. An explicit random seed forces genuinely
            # different output even for near-identical prompt text.
            params={"width": width, "height": height, "nologo": "true", "seed": random.randint(0, 2**31 - 1)},
            timeout=90,
        )
    except requests.RequestException as e:
        print(f"[ai_image] request failed for {query!r}: {e}")
        return None

    if resp.status_code != 200 or not resp.content:
        print(f"[ai_image] generation failed ({resp.status_code}) for {query!r}")
        return None

    content_type = resp.headers.get("Content-Type", "")
    if not content_type.startswith("image/"):
        print(f"[ai_image] unexpected content-type {content_type!r} for {query!r}")
        return None

    COVERS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = COVERS_DIR / f"{slug}.jpg"
    out_path.write_bytes(resp.content)

    print(f"[ai_image] generated cover for {slug!r} from query {query!r}")
    return {"path": f"/covers/{slug}.jpg", "credit": CREDIT_TEXT}
