"""
Pings IndexNow (api.indexnow.org) after publishing, so Bing/Yandex (and
other participating engines) can crawl new articles within minutes
instead of waiting for their own discovery schedule -- free, no
account, no API key beyond a verification file hosted on the site
itself. Does not cover Google (Google doesn't participate in
IndexNow); Google discovery still relies on the sitemap + Search
Console, which are already wired up separately.

Best-effort only: a failed ping never blocks or fails the publish run
-- worst case, the engine just finds the new page on its normal crawl
schedule instead of immediately.
"""

from pathlib import Path

import requests

INDEXNOW_KEY = "5ae66ccc5c310601c7898c73eedf5a93"
INDEXNOW_URL = "https://api.indexnow.org/indexnow"
BASE_URL = "https://autonomous-money-making-system.pages.dev"
POSTS_DIR = Path(__file__).resolve().parent.parent / "site" / "content" / "posts"


def article_url(slug: str) -> str:
    """Live URL of an article. Post URLs include the date from the file
    name (/posts/2026-11-28-<slug>/); a bare /posts/<slug>/ only works
    through the 301s that sync_redirects.py writes."""
    matches = sorted(POSTS_DIR.glob(f"*-{slug}.md"))
    return f"{BASE_URL}/posts/{matches[-1].stem if matches else slug}/"


def ping(urls: list[str]) -> None:
    if not urls:
        return
    try:
        requests.post(
            INDEXNOW_URL,
            json={
                "host": BASE_URL.replace("https://", "").replace("http://", ""),
                "key": INDEXNOW_KEY,
                "keyLocation": f"{BASE_URL}/{INDEXNOW_KEY}.txt",
                "urlList": urls,
            },
            timeout=15,
        )
    except requests.RequestException as e:
        print(f"[info] IndexNow ping failed (non-fatal): {e}")
