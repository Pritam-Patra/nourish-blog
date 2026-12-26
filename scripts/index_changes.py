"""
Tells search engines about every new or changed page, AFTER it is live.

Run in two steps around `wrangler pages deploy`:

    python scripts/index_changes.py diff  changed.txt   # before deploy
    python scripts/index_changes.py ping  changed.txt   # after deploy

`diff` compares the freshly built site/public/sitemap.xml with the live
sitemap and writes every URL that is new or whose <lastmod> changed
(new articles, research-refreshed articles, new book pages, the home
and list pages). `ping` waits until each URL answers 200, then submits
them to IndexNow (Bing, Yandex, Seznam, Naver, Yep...).

Google does not take pings (its sitemap ping endpoint was retired in
2023 and the Indexing API is only allowed for job/livestream pages); it
reads the sitemap submitted in Search Console, whose <lastmod> values
are what tells it a page changed.

Best-effort: never fails the workflow (always exits 0).
"""

import re
import sys
import time
from pathlib import Path

import requests

from indexnow import BASE_URL, INDEXNOW_KEY, INDEXNOW_URL

ROOT = Path(__file__).resolve().parent.parent
BUILT_SITEMAP = ROOT / "site" / "public" / "sitemap.xml"
URL_RE = re.compile(r"<url>\s*<loc>([^<]+)</loc>(?:\s*<lastmod>([^<]+)</lastmod>)?", re.S)
UA = {"User-Agent": "Mozilla/5.0 (compatible; NourishSiteBot/1.0)"}


def _parse(xml: str) -> dict[str, str]:
    return {loc.strip(): (mod or "").strip() for loc, mod in URL_RE.findall(xml)}


def diff(out_path: str) -> None:
    if not BUILT_SITEMAP.exists():
        print("[index] no built sitemap; nothing to diff")
        Path(out_path).write_text("", encoding="utf-8")
        return
    new = _parse(BUILT_SITEMAP.read_text(encoding="utf-8"))
    try:
        r = requests.get(f"{BASE_URL}/sitemap.xml", headers=UA, timeout=20)
        r.raise_for_status()
        old = _parse(r.text)
    except requests.RequestException as e:
        # Can't tell what changed: skip rather than flood IndexNow.
        print(f"[index] could not fetch live sitemap ({e}); skipping")
        old = None
    changed = [] if old is None or not old else [u for u, m in new.items() if old.get(u) != m]
    Path(out_path).write_text("\n".join(changed), encoding="utf-8")
    print(f"[index] {len(changed)} new/changed URL(s) of {len(new)}")
    for u in changed[:20]:
        print(f"  {u}")


def _wait_live(urls: list[str], max_wait: int = 180) -> list[str]:
    """Cloudflare Pages is usually live within seconds; poll a little."""
    pending, live = list(urls), []
    deadline = time.time() + max_wait
    while pending and time.time() < deadline:
        still = []
        for u in pending:
            try:
                ok = requests.get(u, headers=UA, timeout=15).status_code == 200
            except requests.RequestException:
                ok = False
            (live if ok else still).append(u)
        pending = still
        if pending:
            time.sleep(15)
    for u in pending:
        print(f"[index] not live after {max_wait}s, skipped: {u}")
    return live


def ping(in_path: str) -> None:
    p = Path(in_path)
    urls = [u for u in p.read_text(encoding="utf-8").split() if u] if p.exists() else []
    if not urls:
        print("[index] nothing to ping")
        return
    urls = _wait_live(urls)
    if not urls:
        return
    try:
        r = requests.post(
            INDEXNOW_URL,
            json={
                "host": BASE_URL.split("://", 1)[1],
                "key": INDEXNOW_KEY,
                "keyLocation": f"{BASE_URL}/{INDEXNOW_KEY}.txt",
                "urlList": urls[:10000],
            },
            timeout=30,
        )
        # 200 = accepted, 202 = accepted (key check pending)
        print(f"[index] IndexNow HTTP {r.status_code} for {len(urls)} URL(s)")
        if r.status_code >= 300:
            print(f"[index] response: {r.text[:300]}")
    except requests.RequestException as e:
        print(f"[index] IndexNow ping failed (non-fatal): {e}")


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "diff":
            diff(sys.argv[2])
        elif len(sys.argv) == 3 and sys.argv[1] == "ping":
            ping(sys.argv[2])
        else:
            print(__doc__)
    except Exception as e:  # never break a deploy
        print(f"[index] unexpected error (non-fatal): {e}")
    sys.exit(0)
