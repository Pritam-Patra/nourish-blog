"""
Separate CI step, run after the Cloudflare Pages deploy (consistent
with post_pins.py's ordering, though Mastodon itself doesn't require
the image to already be live the way Pinterest's image_url Pin type
does -- media is uploaded directly as file bytes here).

Reads the most recent run log to find this run's published slugs,
re-reads each article's frontmatter for title/description/cover, and
posts one status per article. Best-effort throughout -- a missing
Mastodon config or any posting failure is logged and skipped, never
fails the job.
"""

import glob
import json
import re
from pathlib import Path

import mastodon_post

PROJECT_ROOT = Path(__file__).resolve().parent.parent
POSTS_DIR = PROJECT_ROOT / "site" / "content" / "posts"
LOGS_DIR = PROJECT_ROOT / "logs"


def _latest_run_log() -> dict | None:
    log_files = sorted(glob.glob(str(LOGS_DIR / "run-*.json")))
    if not log_files:
        return None
    with open(log_files[-1], "r", encoding="utf-8") as f:
        return json.load(f)


def _find_post_file(slug: str) -> Path | None:
    matches = list(POSTS_DIR.glob(f"*-{slug}.md"))
    return matches[0] if matches else None


def _frontmatter_field(text: str, field: str) -> str:
    match = re.search(rf'^{field}:\s*"(.*)"\s*$', text, re.MULTILINE)
    return match.group(1) if match else ""


def _frontmatter_tags(text: str) -> list[str]:
    match = re.search(r'^tags:\s*(\[.*\])\s*$', text, re.MULTILINE)
    if not match:
        return []
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError:
        return []


def main() -> int:
    run_log = _latest_run_log()
    if not run_log:
        print("[post_mastodon] no run log found, nothing to do")
        return 0

    published = [e for e in run_log.get("entries", []) if e.get("status") == "published"]
    if not published:
        print("[post_mastodon] no articles published this run, nothing to do")
        return 0

    for entry in published:
        slug = entry["slug"]
        post_file = _find_post_file(slug)
        if not post_file:
            print(f"[post_mastodon] could not find post file for slug {slug!r}, skipping")
            continue

        text = post_file.read_text(encoding="utf-8")
        title = _frontmatter_field(text, "title")
        description = _frontmatter_field(text, "description")
        cover_path = _frontmatter_field(text, "cover")
        tags = _frontmatter_tags(text)

        mastodon_post.post_to_mastodon(slug, title, description, cover_path, tags)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
