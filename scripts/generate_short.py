"""
The entry point a scheduled Shorts run calls. Picks the most recent
published article that hasn't already had a Short made from it,
generates a narration script (Groq, repurposing the article -- no
fresh topic-discovery quota spent), synthesizes TTS narration, builds
a vertical video with FFmpeg, uploads it to YouTube, and records the
result. Never blocks on a human; any recoverable failure is logged
and the run ends cleanly rather than failing the CI job.
"""

import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote_plus

import requests
import yaml

import article_images
import photo_library
import video_render
import topic_discovery
import rate_guardrail
import video_assembly
import video_script
import video_tts
import youtube_comment
import youtube_upload

# Faceless-short genre convention (confirmed via research, not guessed):
# general short-form retention advice calls for a visual change every
# 2-3s; we land softer at ~5s/image (8 images over a ~40s narration) to
# keep pace with a calm recipe-recap tone rather than frantic meme-cut
# speed, while still being a meaningful jump from one static image for
# the whole clip.
IMAGE_VARIANTS = [
    "finished dish, close-up", "ingredients laid out on a counter", "being cooked in a pan",
    "close-up of the texture", "served on a plate, top down", "side angle, garnished",
    "on a dining table with sides", "a spoonful being lifted",
]

# Rough per-short token estimate -- shares the same daily rate_ledger.json
# budget as article generation (both draw from the same Groq account), so
# this must go through the same guardrail rather than tracking separately.
ROUGH_TOKEN_ESTIMATE = 4000

PROJECT_ROOT = Path(__file__).resolve().parent.parent
POSTS_DIR = PROJECT_ROOT / "site" / "content" / "posts"
DATA_DIR = PROJECT_ROOT / "data"
ARCHIVE_PATH = DATA_DIR / "shorts_archive.json"
# Read by the site's /videos/ page (the YouTube profile link lands there).
SITE_SHORTS_PATH = PROJECT_ROOT / "site" / "data" / "shorts.json"
WORK_DIR = PROJECT_ROOT / "shorts_work"

SITE_BASE_URL = "https://autonomous-money-making-system.pages.dev"
AMAZON_ASSOCIATE_TAG = os.environ.get("AMAZON_ASSOCIATE_TAG", "")
# Repo variable; empty until the Instamojo product page is live.
MEAL_PLAN_URL = os.environ.get("MEAL_PLAN_URL", "")


def _load_archive() -> dict:
    if not ARCHIVE_PATH.exists():
        return {"published": []}
    with open(ARCHIVE_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def _save_archive(archive: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(ARCHIVE_PATH, "w", encoding="utf-8") as f:
        json.dump(archive, f, indent=2, sort_keys=True)
    write_site_shorts(archive)


def write_site_shorts(archive: dict) -> None:
    """Uploaded Shorts, newest first, as post file stems for /videos/."""
    stems = {p.stem[11:]: p.stem for p in POSTS_DIR.glob("*.md")}
    rows = [{"stem": stems[e["slug"]], "video_id": e.get("video_id", "")}
            for e in reversed(archive["published"]) if e.get("uploaded") and e["slug"] in stems]
    SITE_SHORTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SITE_SHORTS_PATH.write_text(json.dumps(rows, indent=1), encoding="utf-8")


def _frontmatter(text: str) -> dict:
    """Parses the YAML front matter. A real parser rather than regexes,
    because articles written in the admin panel (Sveltia CMS) are saved
    as standard YAML: unquoted titles and multi-line tag lists."""
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}
    try:
        data = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def _strip_markdown(body: str) -> str:
    # Citation markers ([[1]](#ref-1) / [1]) must never be read aloud.
    body = re.sub(r"\s*\[\[\d+\]\]\(#ref-\d+\)", "", body)
    body = re.sub(r"\s*\[\d+(?:\s*[,-]\s*\d+)*\]", "", body)
    body = re.sub(r"^#+\s*", "", body, flags=re.MULTILINE)
    body = re.sub(r"[*_`]", "", body)
    body = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", body)
    return body


def _pick_article(archive: dict) -> Path | None:
    """Sorts by the date embedded in the filename, not file mtime --
    a fresh git checkout gives every file the same mtime (checkout
    time), which made mtime-based sorting pick an essentially random
    file rather than the actual most recent article (caught on the
    first live run: it picked a several-days-old article over much
    newer ones)."""
    done_slugs = {e["slug"] for e in archive["published"]}
    candidates = sorted(POSTS_DIR.glob("*.md"), key=lambda p: p.stem[:10], reverse=True)
    for path in candidates:
        slug = path.stem[11:]  # strip the "YYYY-MM-DD-" date prefix
        if slug in done_slugs:
            continue
        # Recipe articles only: the slideshow images and narration are
        # built around a dish, and came out mismatched for anything else.
        fm = _frontmatter(path.read_text(encoding="utf-8"))
        if fm.get("is_recipe") is True and not fm.get("draft"):
            return path
    return None



def scene_image(prompt: str, title: str, out_path: Path) -> Path | None:
    """AI photo for a scene: FLUX (Cloudflare Workers AI) first,
    Pollinations portrait as the backup, each checked for a blank or
    broken frame (article_images.py). Returns None if both fail."""
    subject = f"{prompt}, for a video about {title}"
    return out_path if article_images.generate(subject, out_path, (1080, 1920), fit=False) else None


def main() -> int:
    if not os.environ.get("GROQ_API_KEY"):
        print("[fatal] GROQ_API_KEY is not set")
        return 1

    archive = _load_archive()
    post_path = _pick_article(archive)
    if not post_path:
        print("[info] no unprocessed articles available, nothing to do")
        return 0

    slug = post_path.stem[11:]
    text = post_path.read_text(encoding="utf-8")
    fm = _frontmatter(text)
    title = str(fm.get("title") or "")
    description = str(fm.get("description") or "")
    cover = str(fm.get("cover") or "")
    tags = [str(t) for t in (fm.get("tags") or [])]
    focus_keyword = str(fm.get("focus_keyword") or "")
    body = text.split("---", 2)[-1]
    body = _strip_markdown(body)

    if not rate_guardrail.can_make_request(ROUGH_TOKEN_ESTIMATE):
        print(f"[skip] daily quota reached, skipping short for {slug!r}")
        return 0

    try:
        refs = fm.get("references") or []
        research = ""
        if refs:
            research = "Research cited:\n" + "\n".join(
                f"- {r.get('year')} {r.get('kind', 'study')} in {r.get('journal')}: {r.get('title')}" for r in refs[:4])
        script, usage = video_script.generate_script(title, description, body, research)
        rate_guardrail.record_usage(**usage, note=f"short: {slug}")
    except (video_script.GroqAPIError, requests.RequestException) as e:
        print(f"[error] script generation failed for {slug!r}: {e}")
        return 0

    raw_script = script
    short_title, hook_text, script = video_script.parse_script(raw_script)
    scenes = video_script.parse_scenes(raw_script)
    if len(scenes) >= 3:
        script = " ".join(n for n, _ in scenes)
    else:
        # Model ignored the scene format: one scene per sentence, generic visuals.
        sents = [x for x in re.split(r"(?<=[.!?])\s+", _strip_markdown(script).strip()) if x]
        scenes = [(x, f"{title}, step {i + 1}") for i, x in enumerate(sents)]
    scenes = [(video_render.plain(_strip_markdown(n)).strip(), img) for n, img in scenes]
    script = video_render.plain(_strip_markdown(script))
    hook_text = video_render.plain(hook_text)
    if not video_script.quality_check(script):
        print(f"[skip] narration script failed quality check for {slug!r}: {script!r}")
        return 0

    WORK_DIR.mkdir(parents=True, exist_ok=True)
    audio_path = WORK_DIR / f"{slug}.mp3"
    video_path = WORK_DIR / f"{slug}.mp4"
    cover_path = PROJECT_ROOT / "site" / "static" / cover.lstrip("/")

    # One image per scene, matching what is being said. Library photos
    # (checked by hand) for the finished dish and the ingredients; FLUX on
    # Cloudflare Workers AI for the rest; Pollinations, then the article
    # cover, as fallbacks.
    rid = None
    ing_slide = None
    try:
        rid = photo_library.match_dish(title, focus_keyword)
        keys = photo_library.ingredient_keys(fm.get("ingredients") or [], limit=6)
        ing_slide = photo_library.ingredient_slide(keys, WORK_DIR / f"{slug}-ingredients.jpg")
    except Exception as e:
        print(f"[warn] library photos skipped: {e}")
    ing_scene = None
    if ing_slide:
        for i, (n, img) in enumerate(scenes[1:-1], start=1):
            if re.search(r"\b(you'?ll need|ingredients?|grab|take)\b", n + " " + img, re.I):
                ing_scene = i
                break

    # If a scene's AI photo fails, use a different picture each time (the
    # article's own in-article photos, then the ingredient slide) before
    # repeating the cover, so the Short isn't one photo for 40 seconds.
    spares = sorted((PROJECT_ROOT / "site" / "static" / "images" / "posts" / slug).glob("*.jpg"))
    if ing_slide and ing_scene is None:
        spares.append(ing_slide)

    image_paths = []
    for i, (narration, prompt) in enumerate(scenes):
        out = WORK_DIR / f"{slug}-scene-{i + 1}.jpg"
        if rid and i in (0, len(scenes) - 1):
            image_paths.append(photo_library.dish_slide(rid, out))
            continue
        if i == ing_scene:
            image_paths.append(ing_slide)
            continue
        path = scene_image(prompt, title, out)
        if not path and spares:
            path = spares.pop(0)
            print(f"[warn] scene {i + 1}: no AI photo, using {path.name}")
        image_paths.append(path or cover_path)
    print(f"[info] {len(scenes)} scenes: " + " / ".join(p[:40] for _, p in scenes))

    music_path = video_assembly.pick_music(slug)
    try:
        indian = topic_discovery._is_indian(" ".join([title, focus_keyword] + tags))
        voice = video_tts.VOICE_INDIAN if indian else video_tts.VOICE
        words = video_tts.generate_narration(script, audio_path, voice=voice)
        duration = video_assembly._probe_duration(audio_path) + 0.6
        starts = video_render.scene_starts([n for n, _ in scenes], words, duration)
        video_render.render(list(zip(image_paths, starts)), words, script, audio_path, video_path, duration,
                            hook_text=hook_text, music=music_path)
    except Exception as e:
        detail = getattr(e, "stderr", None) or str(e)
        print(f"[error] video assembly failed for {slug!r}: {type(e).__name__}: {detail}")
        return 0

    article_url = f"{SITE_BASE_URL}/posts/{post_path.stem}/"
    amazon_url = None
    if AMAZON_ASSOCIATE_TAG and focus_keyword:
        amazon_url = f"https://www.amazon.in/s?k={quote_plus(focus_keyword)}&tag={AMAZON_ASSOCIATE_TAG}"

    hashtags = " ".join(["#shorts", "#recipe"] + ["#" + "".join(w.capitalize() for w in t.replace("-", " ").split()) for t in tags[:3]])
    # YouTube made links in Shorts descriptions and comments unclickable
    # for every channel in Aug 2023 (anti-spam). The only clickable link
    # a Short can lead to is the one on the channel profile, so point
    # viewers there and keep the URL as copyable text.
    description_lines = [description, "", "Tap the link in our channel profile for the full recipe.", f"Full article: {article_url}"]
    if MEAL_PLAN_URL:
        description_lines += ["", f"7-Day Healthy Indian Meal Plan (PDF, 16 recipes + grocery list): {MEAL_PLAN_URL}"]
    if amazon_url:
        description_lines += ["", f"Related products: {amazon_url}", "(As an Amazon Associate we earn from qualifying purchases.)"]
    if music_path:
        attribution = video_assembly.music_attribution(music_path)
        if attribution:
            description_lines += ["", attribution]
    refs = fm.get("references") or []
    if refs:
        description_lines += ["", "Sources (peer-reviewed):"] + [
            f"- {r.get('title')} ({r.get('journal')}, {r.get('year')}) {r.get('url')}" for r in refs[:3]]
        description_lines += ["General information, not medical advice."]
    description_lines += ["", hashtags]
    full_description = "\n".join(description_lines)

    # Comment is just the blog link (owner asked for no Amazon link here).
    comment_text = f"Full recipe: {article_url}\n(Tap our channel name, then the link: the newest recipe is at the top.)"

    video_title = f"{(short_title or title)[:88]} #shorts"
    if os.environ.get("SHORTS_DRY_RUN"):
        print(f"[dry-run] built {video_path.name} ({len(scenes)} scenes); not uploading.")
        print(f"TITLE: {video_title}\nSCRIPT: {script}\nDESCRIPTION:\n{full_description}")
        return 0
    video_id = youtube_upload.post_to_youtube(video_path, video_title, full_description, tags)
    if video_id:
        # No API for pinning (confirmed against the official reference
        # docs) -- a human pins it in Studio.
        youtube_comment.post_comment(video_id, comment_text)

    archive["published"].append({"slug": slug, "uploaded": bool(video_id), "video_id": video_id or ""})
    _save_archive(archive)
    print(f"[{'ok' if video_id else 'done'}] short for {slug!r} {'uploaded' if video_id else 'generated but not uploaded (YouTube not configured)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
