"""
Uploads a short video to YouTube for each published article -- same
resilience pattern as pinterest_post.py/mastodon_post.py: never
raises, never blocks the run, just skips (with a logged reason) if
not configured or if anything fails.

Auth: OAuth 2.0 refresh-token flow (youtube_oauth_setup.py handles
the one-time human consent step). Uses the resumable-upload protocol
directly via plain HTTP requests rather than the google-api-python-
client SDK, consistent with how every other integration in this repo
is built -- fewer dependencies, easier to audit.

Note: videos uploaded from an unverified Google Cloud OAuth app are
forced to private visibility by Google regardless of what
privacyStatus is requested here -- always requesting "public" is
correct anyway, since once the app passes OAuth verification this
same code starts actually publishing publicly with no change needed.
"""

import os

import requests

TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"

CLIENT_ID = os.environ.get("YOUTUBE_CLIENT_ID", "")
CLIENT_SECRET = os.environ.get("YOUTUBE_CLIENT_SECRET", "")
REFRESH_TOKEN = os.environ.get("YOUTUBE_REFRESH_TOKEN", "")

CATEGORY_ID = "26"  # Howto & Style -- closest standard YouTube category for cooking content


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
            print(f"[youtube] token refresh failed ({resp.status_code}): {resp.text[:300]}")
            return None
        return resp.json()["access_token"]
    except (requests.RequestException, KeyError, ValueError) as e:
        print(f"[youtube] token refresh error: {type(e).__name__}: {e}")
        return None


def _initiate_upload(access_token: str, title: str, description: str, tags: list[str], file_size: int) -> str | None:
    try:
        resp = requests.post(
            UPLOAD_URL,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Length": str(file_size),
                "X-Upload-Content-Type": "video/mp4",
            },
            json={
                "snippet": {
                    "title": title[:100],
                    "description": description[:5000],
                    "tags": tags[:15],
                    "categoryId": CATEGORY_ID,
                },
                "status": {
                    "privacyStatus": "public",
                    "selfDeclaredMadeForKids": False,
                },
            },
            timeout=30,
        )
        if resp.status_code != 200:
            print(f"[youtube] upload initiation failed ({resp.status_code}): {resp.text[:300]}")
            return None
        location = resp.headers.get("Location")
        if not location:
            print("[youtube] upload initiation response missing Location header")
            return None
        return location
    except requests.RequestException as e:
        print(f"[youtube] upload initiation error: {type(e).__name__}: {e}")
        return None


def _upload_file(upload_url: str, video_path) -> str | None:
    try:
        with open(video_path, "rb") as f:
            video_bytes = f.read()
        resp = requests.put(
            upload_url,
            headers={"Content-Type": "video/mp4", "Content-Length": str(len(video_bytes))},
            data=video_bytes,
            timeout=300,
        )
        if resp.status_code not in (200, 201):
            print(f"[youtube] file upload failed ({resp.status_code}): {resp.text[:300]}")
            return None
        return resp.json().get("id", "?")
    except (requests.RequestException, OSError) as e:
        print(f"[youtube] file upload error: {type(e).__name__}: {e}")
        return None


def post_to_youtube(video_path, title: str, description: str, tags: list[str]) -> str | None:
    """Returns the uploaded video's ID, or None (never raises) if not
    configured yet or anything fails -- a missing YouTube setup should
    never break the publish run."""
    if not (CLIENT_ID and CLIENT_SECRET and REFRESH_TOKEN):
        print("[youtube] not configured yet (missing client id/secret/refresh token), skipping")
        return None

    access_token = _refresh_access_token()
    if not access_token:
        return None

    file_size = os.path.getsize(video_path)
    upload_url = _initiate_upload(access_token, title, description, tags, file_size)
    if not upload_url:
        return None

    video_id = _upload_file(upload_url, video_path)
    if not video_id:
        return None

    print(f"[youtube] uploaded video {video_id}")
    return video_id
