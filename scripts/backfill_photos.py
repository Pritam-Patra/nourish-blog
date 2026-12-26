"""
Brings existing articles up to date with the e-book photo library.
Safe to run any time (the daily publish run calls it):

  - recipe articles get/refresh `ingredient_photos` (the photo strip
    under their Ingredients heading) as more ingredient photos exist
  - an article whose dish is in the library gets that dish photo as its
    cover (and a matching Pin image), once; marked `cover_photo: <id>`.
    Only AI-generated covers are replaced, never a hand-picked photo.
  - copies the ingredient photos to site/static/ingredients/
  - retries AI photos for the newest posts that still lack them: a
    gradient title-card cover (both image sources were down when the
    post was written) or no in-article photos. Bounded by
    PHOTO_HEAL_LIMIT posts per run (default 3) to stay in the free tier.
    To redo a post's photos (e.g. the wrong-looking dish), add
    `redo_photos: true` to its front matter, plus optionally
    `image_subject: "<what the dish looks like>"` for the prompts.
"""

import json
import os
import re
from pathlib import Path

import yaml

import article_images
import photo_library
import pinterest_image

POSTS = photo_library.PROJECT_ROOT / "site" / "content" / "posts"


def _set_line(fm_text, key, value):
    line = f"{key}: {json.dumps(value, ensure_ascii=False)}"
    pat = re.compile(rf"^{key}:.*$", re.M)
    if pat.search(fm_text):
        return pat.sub(lambda _: line, fm_text, count=1)
    return fm_text.rstrip("\n") + "\n" + line + "\n"


def update(path):
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return []
    _, fm_text, body = text.split("---", 2)
    fm = yaml.safe_load(fm_text) or {}
    changes = []

    if fm.get("ingredients"):
        keys = photo_library.ingredient_keys(fm["ingredients"])
        if keys and keys != fm.get("ingredient_photos"):
            fm_text = _set_line(fm_text, "ingredient_photos", keys)
            changes.append(f"{len(keys)} ingredient photos")

    cover = str(fm.get("cover") or "")
    credit = str(fm.get("photo_credit") or "")
    ai_cover = cover.startswith("/covers/") and (not credit or credit == photo_library.CREDIT)
    if ai_cover and not fm.get("cover_photo"):
        rid = photo_library.match_dish(fm.get("title"), fm.get("focus_keyword"))
        if rid:
            slug = Path(cover).stem
            new = photo_library.dish_cover(rid, slug)
            if Path(cover).suffix.lower() != ".jpg":
                fm_text = _set_line(fm_text, "cover", new["path"])
            fm_text = _set_line(fm_text, "photo_credit", new["credit"])
            fm_text = _set_line(fm_text, "cover_photo", rid)
            pinterest_image.generate_pin_image(new["path"], str(fm.get("title") or ""), path.stem[11:])
            changes.append(f"cover from {rid}")

    if changes:
        path.write_text("---" + fm_text + "---" + body, encoding="utf-8")
    return changes


def needs_photos(fm, body):
    cover = str(fm.get("cover") or "")
    gradient = cover.startswith("/covers/") and cover.endswith(".png") and not fm.get("photo_credit")
    redo = bool(fm.get("redo_photos"))
    return gradient or redo, redo or not article_images.has_body_photos(body)


def heal(path):
    """Generates missing AI photos for one post. Returns change notes."""
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return []
    _, fm_text, body = text.split("---", 2)
    fm = yaml.safe_load(fm_text) or {}
    gradient, no_body = needs_photos(fm, body)
    title = str(fm.get("title") or "")
    dish = str(fm.get("image_subject") or fm.get("focus_keyword") or title)
    slug = path.stem[11:]
    changes = []
    if fm.get("redo_photos"):
        body = re.sub(rf"\n*!\[[^\]]*\]\(/images/posts/{re.escape(slug)}/\d+\.jpg\)\n?", "\n", body)
    if gradient:
        new = article_images.cover(dish, slug)
        if new:
            fm_text = _set_line(fm_text, "cover", new)
            fm_text = _set_line(fm_text, "photo_credit", article_images.last_credit)
            pinterest_image.generate_pin_image(new, title, slug)
            changes.append("AI cover photo")
    if no_body:
        body, made = article_images.add_body_photos(body, dish, slug)
        if made:
            changes.append(f"{made} in-article photos")
    if fm.get("redo_photos") and changes:
        fm_text = re.sub(r"^redo_photos:.*\n?", "", fm_text, flags=re.M)
    if changes:
        path.write_text("---" + fm_text + "---" + body, encoding="utf-8")
    return changes


def main():
    n = len(photo_library.sync_site_assets())
    print(f"{n} ingredient photos on the site")
    for path in sorted(POSTS.glob("*.md")):
        changes = update(path)
        if changes:
            print(f"  {path.name}: {', '.join(changes)}")

    limit = int(os.environ.get("PHOTO_HEAL_LIMIT", "3"))
    for path in sorted(POSTS.glob("*.md"), reverse=True):
        if limit <= 0:
            break
        text = path.read_text(encoding="utf-8")
        if not text.startswith("---"):
            continue
        _, fm_text, body = text.split("---", 2)
        if not any(needs_photos(yaml.safe_load(fm_text) or {}, body)):
            continue
        limit -= 1
        changes = heal(path)
        print(f"  {path.name}: {', '.join(changes) if changes else 'photo retry failed, will try next run'}")


if __name__ == "__main__":
    main()
