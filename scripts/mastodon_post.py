"""
Posts a status (with the article's cover image attached) to Mastodon
for each published article -- best-effort, same resilience pattern as
pinterest_post.py/indexnow.py: never raises, never blocks the publish
run, just skips (with a logged reason) if anything isn't configured
or working.

Auth: unlike Pinterest, Mastodon has no app-review/trial-access gate --
a human generates a long-lived access token directly in their account's
Preferences -> Development -> New Application (scopes write:statuses,
write:media), and that token is used as-is, forever (no refresh flow
needed).

Two-step publish per Mastodon's API: upload the image first
(POST /api/v2/media), then create the status referencing its media id
(POST /api/v1/statuses). Media processing is asynchronous on some
instances -- a freshly uploaded image can come back still processing
(HTTP 202, no url yet), so this polls the attachment a few bounded
times before giving up and posting without the image rather than
hanging indefinitely.
"""

import os
import time
from pathlib import Path

import requests

import indexnow

PROJECT_ROOT = Path(__file__).resolve().parent.parent

INSTANCE_URL = os.environ.get("MASTODON_INSTANCE_URL", "").rstrip("/")
ACCESS_TOKEN = os.environ.get("MASTODON_ACCESS_TOKEN", "")

SITE_BASE_URL = "https://autonomous-money-making-system.pages.dev"

MEDIA_POLL_ATTEMPTS = 4
MEDIA_POLL_DELAY_SECONDS = 3


def _auth_header() -> dict:
    return {"Authorization": f"Bearer {ACCESS_TOKEN}"}


def _upload_media(image_path: Path, alt_text: str) -> str | None:
    try:
        with open(image_path, "rb") as f:
            resp = requests.post(
                f"{INSTANCE_URL}/api/v2/media",
                headers=_auth_header(),
                files={"file": (image_path.name, f)},
                data={"description": alt_text[:1500]},
                timeout=30,
            )
    except (requests.RequestException, OSError) as e:
        print(f"[mastodon] media upload error: {type(e).__name__}: {e}")
        return None

    if resp.status_code not in (200, 202):
        print(f"[mastodon] media upload failed ({resp.status_code}): {resp.text[:300]}")
        return None

    media = resp.json()
    media_id = media.get("id")
    if not media_id:
        print(f"[mastodon] media upload response missing id: {media}")
        return None

    if resp.status_code == 200 and media.get("url"):
        return media_id

    # 202 (or 200 with no url yet) -- still processing, poll a bounded
    # number of times rather than attach a media id the status endpoint
    # might reject as not-yet-ready.
    for _ in range(MEDIA_POLL_ATTEMPTS):
        time.sleep(MEDIA_POLL_DELAY_SECONDS)
        try:
            poll = requests.get(f"{INSTANCE_URL}/api/v1/media/{media_id}", headers=_auth_header(), timeout=20)
        except requests.RequestException:
            continue
        if poll.status_code == 200 and poll.json().get("url"):
            return media_id

    print(f"[mastodon] media {media_id} still processing after {MEDIA_POLL_ATTEMPTS} polls, posting without it")
    return None


def _create_status(text: str, media_id: str | None) -> bool:
    payload = {"status": text, "visibility": "public"}
    if media_id:
        payload["media_ids[]"] = media_id

    try:
        resp = requests.post(
            f"{INSTANCE_URL}/api/v1/statuses",
            headers=_auth_header(),
            data=payload,
            timeout=30,
        )
    except requests.RequestException as e:
        print(f"[mastodon] status post error: {type(e).__name__}: {e}")
        return False

    if resp.status_code not in (200, 201):
        print(f"[mastodon] status post failed ({resp.status_code}): {resp.text[:300]}")
        return False

    status_id = resp.json().get("id", "?")
    print(f"[mastodon] posted status {status_id}")
    return True


def _build_hashtags(tags: list[str]) -> str:
    """Mastodon's discovery is almost entirely hashtag-driven (people
    follow/search tags directly, unlike an algorithmic feed) -- using
    the article's own tags instead of always the same fixed three
    surfaces posts to the people actually interested in that specific
    topic (e.g. #IndianCuisine, #MealPrep) rather than only the most
    generic food hashtags. Capped at 4 total; more than that reads as
    spammy and Mastodon's own etiquette norms discourage it."""
    seen = []
    for tag in tags:
        camel = "".join(word.capitalize() for word in tag.replace("-", " ").split())
        if camel and camel not in seen:
            seen.append(camel)
        if len(seen) == 3:
            break
    hashtags = ["#" + t for t in seen] or ["#recipe", "#healthyfood"]
    hashtags.append("#cooking")
    return " ".join(dict.fromkeys(hashtags))  # dedupe, preserve order


def post_to_mastodon(slug: str, title: str, description: str, cover_path: str, tags: list[str] | None = None) -> bool:
    """cover_path is the site-relative path from frontmatter (e.g.
    "/covers/foo.jpg" or "/covers/foo.png"). Returns False (never
    raises) if not configured yet or anything fails -- a missing
    Mastodon setup should never break the publish run."""
    if not (INSTANCE_URL and ACCESS_TOKEN):
        print("[mastodon] not configured yet (missing instance url/access token), skipping")
        return False

    image_path = PROJECT_ROOT / "site" / "static" / cover_path.lstrip("/")
    media_id = _upload_media(image_path, title) if image_path.exists() else None
    if not image_path.exists():
        print(f"[mastodon] cover image not found at {image_path}, posting without it")

    text = compose_status(slug, title, description, tags)
    return _create_status(text, media_id)


def compose_status(slug: str, title: str, description: str, tags: list[str] | None = None) -> str:
    """Status text: title, description (trimmed to fit), article link, hashtags."""
    article_url = indexnow.article_url(slug)
    hashtags = _build_hashtags(tags or [])
    # Mastodon's default per-instance limit is 500 chars; truncate the
    # description (not the title/link/hashtags, which must stay intact)
    # to fit under a conservative budget.
    max_len = 480
    fixed_len = len(title) + len(article_url) + len(hashtags) + 6  # the \n\n separators
    desc_budget = max(0, max_len - fixed_len)
    description = description if len(description) <= desc_budget else description[:desc_budget - 1].rstrip() + "…"
    return f"{title}\n\n{description}\n\n{article_url}\n\n{hashtags}"
