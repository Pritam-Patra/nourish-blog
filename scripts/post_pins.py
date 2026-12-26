"""
Separate CI step, run AFTER the Cloudflare Pages deploy succeeds.
Posting to Pinterest must happen here, not during content generation
(orchestrator.py) -- Pinterest's image_url Pin type has Pinterest's
own servers fetch the image from its live URL, which doesn't exist
from the outside world's perspective until this run's deploy has
actually gone out.

Reads the most recent run log to find this run's published slugs,
re-reads each article's frontmatter for title/description, and posts
one Pin per article. Best-effort throughout -- a missing Pinterest
config or any posting failure is logged and skipped, never fails the
job (this step runs after the site is already live either way).
"""

import glob
import json
import re
from pathlib import Path

import pinterest_post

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


def main() -> int:
    run_log = _latest_run_log()
    if not run_log:
        print("[post_pins] no run log found, nothing to do")
        return 0

    published = [e for e in run_log.get("entries", []) if e.get("status") == "published"]
    if not published:
        print("[post_pins] no articles published this run, nothing to do")
        return 0

    for entry in published:
        slug = entry["slug"]
        post_file = _find_post_file(slug)
        if not post_file:
            print(f"[post_pins] could not find post file for slug {slug!r}, skipping")
            continue

        text = post_file.read_text(encoding="utf-8")
        title = _frontmatter_field(text, "title")
        description = _frontmatter_field(text, "description")
        pin_image_path = f"/pins/{slug}.jpg"

        pinterest_post.post_to_pinterest(slug, title, description, pin_image_path)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
