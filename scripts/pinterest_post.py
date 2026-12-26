"""
Posts a Pin to Pinterest for each published article -- best-effort,
same resilience pattern as indexnow.py/stock_image.py: never raises,
never blocks the publish run, just skips (with a logged reason) if
anything about Pinterest isn't working.

Auth: OAuth 2.0 refresh-token flow. The one-time authorization-code
exchange (the step only a human can do -- clicking "Allow" on
Pinterest) is handled separately by pinterest_oauth_setup.py, run
locally once. From then on, this module only ever uses the refresh
token to mint a fresh access token at the start of each run, which
keeps the refresh token itself alive indefinitely (Pinterest expires
it after 60 days of non-use; we refresh multiple times a week).

Endpoint details confirmed against Pinterest's live docs (2026-11-04):
- OAuth token endpoint, request/response shape: confirmed verbatim.
- POST /v5/pins body shape (board_id, title, description, link,
  media_source.source_type/url/is_standard): confirmed verbatim from
  Pinterest's own guide examples.
- GET /v5/boards (list boards, to resolve a board name to board_id):
  Pinterest's reference page for this returned an empty JS shell when
  checked, so this specific path is inferred from their consistent
  REST naming (pins-create -> /v5/pins, boards-create -> /v5/boards),
  not verified against a live reference. If this run returns a 404,
  that is the first thing to check against developers.pinterest.com's
  reference once reachable.
"""

import base64
import os

import requests

import indexnow

PINTEREST_API = "https://api.pinterest.com/v5"
TOKEN_URL = f"{PINTEREST_API}/oauth/token"

CLIENT_ID = os.environ.get("PINTEREST_CLIENT_ID", "")
CLIENT_SECRET = os.environ.get("PINTEREST_CLIENT_SECRET", "")
REFRESH_TOKEN = os.environ.get("PINTEREST_REFRESH_TOKEN", "")
BOARD_NAME = os.environ.get("PINTEREST_BOARD_NAME", "")

SITE_BASE_URL = "https://autonomous-money-making-system.pages.dev"


def _basic_auth_header() -> str:
    raw = f"{CLIENT_ID}:{CLIENT_SECRET}".encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")


def _refresh_access_token() -> str | None:
    try:
        resp = requests.post(
            TOKEN_URL,
            headers={
                "Authorization": _basic_auth_header(),
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data={"grant_type": "refresh_token", "refresh_token": REFRESH_TOKEN},
            timeout=20,
        )
        if resp.status_code != 200:
            print(f"[pinterest] token refresh failed ({resp.status_code}): {resp.text[:300]}")
            return None
        return resp.json()["access_token"]
    except (requests.RequestException, KeyError, ValueError) as e:
        print(f"[pinterest] token refresh error: {type(e).__name__}: {e}")
        return None


def _get_board_id(access_token: str, board_name: str) -> str | None:
    try:
        resp = requests.get(
            f"{PINTEREST_API}/boards",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=20,
        )
        if resp.status_code != 200:
            print(f"[pinterest] boards list failed ({resp.status_code}): {resp.text[:300]}")
            return None
        for board in resp.json().get("items", []):
            if board.get("name", "").strip().lower() == board_name.strip().lower():
                return board.get("id")
        print(f"[pinterest] no board named {board_name!r} found among your boards")
        return None
    except (requests.RequestException, KeyError, ValueError) as e:
        print(f"[pinterest] boards list error: {type(e).__name__}: {e}")
        return None


def _create_pin(access_token: str, board_id: str, title: str, description: str, link: str, image_url: str) -> bool:
    try:
        resp = requests.post(
            f"{PINTEREST_API}/pins",
            headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
            json={
                "board_id": board_id,
                "title": title[:100],
                "description": description[:500],
                "link": link,
                "media_source": {
                    "source_type": "image_url",
                    "url": image_url,
                    "is_standard": True,
                },
            },
            timeout=30,
        )
        if resp.status_code not in (200, 201):
            print(f"[pinterest] pin creation failed ({resp.status_code}): {resp.text[:300]}")
            return False
        pin_id = resp.json().get("id", "?")
        print(f"[pinterest] created pin {pin_id} on board {board_id}")
        return True
    except requests.RequestException as e:
        print(f"[pinterest] pin creation error: {type(e).__name__}: {e}")
        return False


def post_to_pinterest(slug: str, title: str, description: str, pin_image_path: str) -> bool:
    """pin_image_path is the site-relative path (e.g. "/pins/foo.jpg")
    from pinterest_image.generate_pin_image -- Pinterest fetches the
    image itself from the live URL, so this must be called after the
    site has actually deployed (not before). Returns False (never
    raises) if not configured yet or anything fails -- a missing
    Pinterest setup should never break the publish run."""
    if not (CLIENT_ID and CLIENT_SECRET and REFRESH_TOKEN and BOARD_NAME):
        print("[pinterest] not configured yet (missing client id/secret/refresh token/board name), skipping")
        return False

    access_token = _refresh_access_token()
    if not access_token:
        return False

    board_id = _get_board_id(access_token, BOARD_NAME)
    if not board_id:
        return False

    article_url = indexnow.article_url(slug)
    image_url = f"{SITE_BASE_URL}{pin_image_path}"
    return _create_pin(access_token, board_id, title, description, article_url, image_url)
