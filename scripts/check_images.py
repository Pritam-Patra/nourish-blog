"""
Image check for articles, run at the end of the daily publish workflow.

  - every image a post points to (cover, in-article photos) must exist
    and be a real, non-blank picture            -> error
  - the newest post must have a photo cover and in-article photos,
    not the gradient title card                  -> error
  - older posts still without photos             -> warning (the
    backfill step retries them a few per run)

Exits 1 on any error, so the GitHub run turns red and you get an email.
It runs after deploy, so a failed check never stops an article going out.
"""

import re
import sys
from pathlib import Path

import yaml

from article_images import has_body_photos, valid_image

ROOT = Path(__file__).resolve().parent.parent
POSTS = ROOT / "site" / "content" / "posts"
STATIC = ROOT / "site" / "static"
BODY_IMG = re.compile(r"!\[[^\]]*\]\((/[^)\s]+)\)")


def main() -> int:
    errors, warnings = [], []
    posts = []
    for path in POSTS.glob("*.md"):
        text = path.read_text(encoding="utf-8")
        if text.startswith("---"):
            _, fm_text, body = text.split("---", 2)
            fm = yaml.safe_load(fm_text) or {}
            posts.append((str(fm.get("date") or path.name), path, fm, body))
    posts.sort(key=lambda p: p[0], reverse=True)  # newest first, by publish time
    for i, (_, path, fm, body) in enumerate(posts):
        cover = str(fm.get("cover") or "")
        for src in ([cover] if cover else []) + BODY_IMG.findall(body):
            f = STATIC / src.lstrip("/")
            if not f.exists():
                errors.append(f"{path.name}: image missing: {src}")
            elif f.suffix.lower() in (".jpg", ".jpeg") and not valid_image(f):
                errors.append(f"{path.name}: image is blank or broken: {src}")
        problems = []
        if not cover or (cover.endswith(".png") and not fm.get("photo_credit")):
            problems.append("no cover photo (gradient title card)")
        if not has_body_photos(body):
            problems.append("no in-article photos")
        if problems:
            (errors if i == 0 else warnings).append(f"{path.name}: {', '.join(problems)}")

    for w in warnings:
        print(f"::warning::{w}")
    for e in errors:
        print(f"::error::{e}")
    print(f"[check_images] {len(posts)} posts, {len(errors)} errors, {len(warnings)} still waiting for photos")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
