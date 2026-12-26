"""
Posts a top-level comment on an uploaded Short with the blog link.
Note: YouTube has made links in Shorts comments and descriptions
unclickable for every channel since Aug 2023 (anti-spam), so the
link is copyable text only; the clickable route is the link on the
channel profile.

NOT a substitute for pinning the comment -- the YouTube Data API has
no pin endpoint or field on either commentThreads or comments
(confirmed against the official reference pages, not assumed). Pinning
still has to be done by hand in YouTube Studio; this only posts the
comment for you to then pin.

Needs a broader OAuth scope than uploading does: youtube.force-ssl,
not just youtube.upload. The existing YOUTUBE_REFRESH_TOKEN was
authorized before this scope was added, so it won't work here until
re-authorized -- same resilience pattern as everywhere else in this
pipeline: best-effort, logs and skips rather than failing the run.
"""

import os

import requests

TOKEN_URL = "https://oauth2.googleapis.com/token"
COMMENT_URL = "https://www.googleapis.com/youtube/v3/commentThreads?part=snippet"

CLIENT_ID = os.environ.get("YOUTUBE_CLIENT_ID", "")
CLIENT_SECRET = os.environ.get("YOUTUBE_CLIENT_SECRET", "")
REFRESH_TOKEN = os.environ.get("YOUTUBE_REFRESH_TOKEN", "")


def _refresh_access_token() -> str | None:
    try:
        resp = requests.post(
            TOKEN_URL,
            data={
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "refresh_token": REFRESH_TOKEN,
                "grant_type": "refresh_token",
            },
            timeout=20,
        )
        if resp.status_code != 200:
            print(f"[youtube_comment] token refresh failed ({resp.status_code}): {resp.text[:300]}")
            return None
        return resp.json()["access_token"]
    except (requests.RequestException, KeyError, ValueError) as e:
        print(f"[youtube_comment] token refresh error: {type(e).__name__}: {e}")
        return None


def post_comment(video_id: str, text: str) -> bool:
    """Returns False (never raises) if not configured or anything
    fails -- a missing/insufficient-scope token should never break
    the publish run, since the upload itself already succeeded."""
    if not (CLIENT_ID and CLIENT_SECRET and REFRESH_TOKEN):
        print("[youtube_comment] not configured yet, skipping")
        return False

    access_token = _refresh_access_token()
    if not access_token:
        return False

    try:
        resp = requests.post(
            COMMENT_URL,
            headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
            json={"snippet": {"videoId": video_id, "topLevelComment": {"snippet": {"textOriginal": text}}}},
            timeout=30,
        )
    except requests.RequestException as e:
        print(f"[youtube_comment] request error: {type(e).__name__}: {e}")
        return False

    if resp.status_code not in (200, 201):
        print(f"[youtube_comment] comment post failed ({resp.status_code}): {resp.text[:300]}")
        return False

    print(f"[youtube_comment] posted comment on video {video_id} -- remember to pin it by hand in Studio")
    return True
