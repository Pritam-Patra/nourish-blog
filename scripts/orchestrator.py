"""
The one script a scheduled run calls. Ties together: rate guardrail ->
topic discovery -> Groq API generation -> quality gate -> Hugo content
file -> archive update -> run log.

Design intent: never block on a human. Any recoverable failure (API
error, bad output, daily quota reached) is logged and the run moves on
-- either to the next topic or to a clean no-op -- rather than raising
all the way out and failing the CI job for a transient reason.
"""

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus

import requests
from slugify import slugify

import article_images
import content_writer
import cover_image
import photo_library
import pinterest_image
import rate_guardrail
import research
import topic_discovery
from groq_limits import DEFAULT_MODEL, FALLBACK_MODEL

PROJECT_ROOT = Path(__file__).resolve().parent.parent
POSTS_DIR = PROJECT_ROOT / "site" / "content" / "posts"
LOGS_DIR = PROJECT_ROOT / "logs"

# Rough per-article token estimate used only to decide whether there is
# headroom left in today's quota before attempting a call. Bumped
# alongside content_writer's max_tokens increase (full ingredients/
# steps/health-notes per dish, even in multi-dish roundups, costs more
# output tokens than a short summary did).
ROUGH_TOKEN_ESTIMATE = 6000
# Research query (~1.5K) and fact-check (~4K) calls.
RESEARCH_TOKEN_ESTIMATE = 1500
FACTCHECK_TOKEN_ESTIMATE = 4500

# Empty by default -- affiliate links are only inserted once a real
# Amazon Associates tag is configured (repo variable AMAZON_ASSOCIATE_TAG).
AMAZON_ASSOCIATE_TAG = os.environ.get("AMAZON_ASSOCIATE_TAG", "")


def _affiliate_section(product_category: str) -> str:
    """Builds a safe Amazon *search-results* link from a product category
    the model suggested -- never a specific product URL/ASIN the model
    invented, which risks being broken or outright hallucinated (and
    would violate Associates policy). Includes the exact disclosure
    phrase Amazon's program requires near affiliate links, in addition
    to the sitewide privacy policy disclosure."""
    if not AMAZON_ASSOCIATE_TAG or not product_category:
        return ""
    url = f"https://www.amazon.in/s?k={quote_plus(product_category)}&tag={AMAZON_ASSOCIATE_TAG}"
    return (
        f"\n\n## Related Product\n\n"
        f"Looking for a {product_category}? [Browse options on Amazon]({url}).\n\n"
        f"*As an Amazon Associate we earn from qualifying purchases.*\n"
    )


def _image_queries(article: dict) -> list[str]:
    """Most-concrete-first query candidates for Commons' literal
    (non-fuzzy) search. image_query (a concrete dish name Groq was
    explicitly asked for, e.g. "dal curry") comes first -- focus_keyword
    is SEO-optimized, not photography-optimized, and for roundup/listicle
    topics is often an abstract phrase like "viral recipes still making"
    that Commons has no photos of at all (found via a real published
    article falling back to the generated cover every time)."""
    queries = []
    image_query = article.get("image_query", "").strip()
    if image_query:
        queries.append(image_query)
    focus = article.get("focus_keyword", "").strip()
    if focus:
        words = focus.split()
        if len(words) > 3:
            queries.append(" ".join(words[:3]))
        queries.append(" ".join(words[:2]) if len(words) > 2 else focus)
    if article.get("tags"):
        queries.append(article["tags"][0])
    return queries


def _dish(topic: str, article: dict) -> str:
    """Short subject for image prompts: the dish/food, not the headline."""
    for key in ("image_query", "focus_keyword"):
        if (article.get(key) or "").strip():
            return article[key].strip()
    return (article.get("title") or topic).strip()


def _pick_cover(topic: str, slug: str, article: dict) -> tuple[str, str | None]:
    """Cover photo, best first: a hand-checked e-book library photo of
    the dish, then a fresh AI photo (FLUX, then Pollinations, see
    article_images.py), and only if both sources fail the gradient
    title card -- which is flagged loudly so it can be redone later
    (backfill_photos.py retries those on every run)."""
    try:
        rid = photo_library.match_dish(article.get("title"), article.get("focus_keyword"), article.get("image_query"))
        if rid:
            lib = photo_library.dish_cover(rid, slug)
            print(f"[cover] using library photo of {rid!r}")
            return lib["path"], lib["credit"]
    except Exception as e:
        print(f"[cover] library photo failed: {e}")
    path = article_images.cover(_dish(topic, article), slug)
    if path:
        return path, article_images.last_credit
    print(f"::warning::No cover photo could be generated for '{slug}' (no image source worked); "
          "using the gradient title card. The next run will retry.")
    return cover_image.generate_cover(article["title"] or topic, slug), None


def _write_post(topic: str, article: dict) -> str:
    now = datetime.now(timezone.utc)
    slug = slugify(article["title"] or topic)[:80]
    filename = f"{now.strftime('%Y-%m-%d')}-{slug}.md"
    cover_path, photo_credit = _pick_cover(topic, slug, article)
    article["body"], photos = article_images.add_body_photos(article["body"], _dish(topic, article), slug)
    if photos == 0:
        print(f"::warning::No in-article photos could be generated for '{slug}'. The next run will retry.")
    article["_images"] = {"cover_photo": photo_credit is not None,
                          "body_photos": photos}

    # Generated now (cheap, local, no network) but only actually posted
    # to Pinterest by the separate post-deploy step, since Pinterest
    # fetches the image from its live URL -- it doesn't exist yet from
    # the outside world's perspective until Cloudflare has deployed it.
    pinterest_image.generate_pin_image(cover_path, article["title"] or topic, slug)

    frontmatter = {
        "title": article["title"],
        "date": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "description": article["description"],
        "tags": article["tags"],
        "draft": False,
        "ai_assisted": True,
        "cover": cover_path,
    }
    if photo_credit:
        frontmatter["photo_credit"] = photo_credit
    if article.get("references"):
        frontmatter["references"] = article["references"]
    if article.get("focus_keyword"):
        frontmatter["focus_keyword"] = article["focus_keyword"]

    if article.get("is_recipe"):
        frontmatter["is_recipe"] = True
        for key in ("prep_time_minutes", "cook_time_minutes", "servings"):
            raw = str(article.get(key, "")).strip()
            if raw.isdigit():
                frontmatter[key] = int(raw)
        if article.get("ingredients"):
            frontmatter["ingredients"] = article["ingredients"]
            photos = photo_library.ingredient_keys(article["ingredients"])
            if photos:
                frontmatter["ingredient_photos"] = photos

    fm_lines = ["---"]
    for key, value in frontmatter.items():
        if isinstance(value, list):
            fm_lines.append(f"{key}: {json.dumps(value)}")
        elif isinstance(value, bool):
            fm_lines.append(f"{key}: {str(value).lower()}")
        elif isinstance(value, int):
            fm_lines.append(f"{key}: {value}")
        else:
            fm_lines.append(f'{key}: "{value}"')
    fm_lines.append("---")
    fm_lines.append("")

    affiliate_section = _affiliate_section(article.get("product_category", ""))

    POSTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = POSTS_DIR / filename
    out_path.write_text(
        "\n".join(fm_lines) + article["body"] + affiliate_section + "\n", encoding="utf-8"
    )
    return slug


def _find_research(topic: str) -> tuple[list[dict], str]:
    """Peer-reviewed papers for the topic (Europe PMC). Best effort: any
    failure just means an article without citations, never no article."""
    if not rate_guardrail.can_make_request(RESEARCH_TOKEN_ESTIMATE + ROUGH_TOKEN_ESTIMATE):
        return [], ""
    try:
        queries, foods, usage = content_writer.research_queries(topic)
        rate_guardrail.record_usage(**usage, note=f"research queries: {topic}")
        papers = research.find_papers(queries, must=foods) if queries else []
    except Exception as e:
        print(f"[research] skipped: {e}")
        return [], ""
    for p in papers:
        print(f"[research] [{p['n']}] {p['kind']}, {p['year']}: {p['title'][:90]}")
    return papers, research.research_context(papers)


def _apply_evidence(article: dict, papers: list[dict], context: str, run_log: list, topic: str) -> dict:
    """Fact-checks cited sentences against the abstracts, then keeps only
    valid citations and attaches the reference list."""
    if not papers:
        article["references"] = []
        article["body"] = research.strip_bad_citations(article["body"], set())
        return article
    body = article["body"]
    if rate_guardrail.can_make_request(FACTCHECK_TOKEN_ESTIMATE):
        try:
            body, removed, usage = content_writer.fact_check(body, context)
            if usage:
                rate_guardrail.record_usage(**usage, note=f"fact-check: {topic}")
            for sent in removed:
                print(f"[fact-check] removed unsupported claim: {sent[:120]}")
            run_log.append({"topic": topic, "status": "fact_checked", "removed": len(removed)})
        except Exception as e:
            print(f"[fact-check] skipped: {e}")
    article["body"], article["references"] = research.finalize_citations(body, papers)
    print(f"[research] {len(article['references'])} of {len(papers)} papers cited")
    return article


def _generate_with_fallback(topic: str, run_log: list) -> dict | None:
    """Try the primary model, fall back to the higher-quota model on a
    429 or a failed quality check. Returns the article dict, or None if
    nothing usable could be generated."""
    papers, context = _find_research(topic)
    for model, reason in ((DEFAULT_MODEL, "primary"), (FALLBACK_MODEL, "fallback")):
        if not rate_guardrail.can_make_request(ROUGH_TOKEN_ESTIMATE):
            run_log.append({"topic": topic, "status": "skipped_quota"})
            print(f"[skip] daily quota reached, skipping: {topic}")
            return None

        try:
            article, usage = content_writer.generate_article(topic, model=model, research=context)
            rate_guardrail.record_usage(**usage, note=f"{topic} ({reason})")
        except content_writer.GroqAPIError as e:
            run_log.append({"topic": topic, "status": "api_error", "model": model, "error": str(e)})
            print(f"[error] Groq API error on '{topic}' with {model}: {e}")
            if e.status_code == 429 and reason == "primary":
                print("[retry] rate-limited on primary model, trying fallback")
                continue
            return None
        except requests.RequestException as e:
            run_log.append({"topic": topic, "status": "network_error", "model": model, "error": str(e)})
            print(f"[error] network error on '{topic}': {e}")
            return None

        if content_writer.quality_check(article):
            return _apply_evidence(article, papers, context, run_log, topic)

        print(f"[retry] quality check failed on '{topic}' with {model}")
        if reason == "primary":
            continue

    run_log.append({"topic": topic, "status": "quality_failed"})
    print(f"[skip] quality check failed on all models, not publishing: {topic}")
    return None


def _process_topic(topic: str, run_log: list) -> str:
    """Returns "published", "quota_exhausted" (caller should stop trying
    more topics this run), or "failed" (quality check / API / network
    error -- the topic is recorded as rejected so it doesn't keep
    occupying the top candidate slot in future runs; caller moves on to
    the next candidate)."""
    article = _generate_with_fallback(topic, run_log)
    if article is None:
        last_status = run_log[-1]["status"] if run_log else "unknown"
        if last_status == "skipped_quota":
            return "quota_exhausted"
        topic_discovery.mark_rejected(topic, last_status)
        return "failed"

    slug = _write_post(topic, article)
    topic_discovery.mark_published(topic, slug)
    run_log.append({"topic": topic, "status": "published", "slug": slug, "images": article.get("_images")})
    print(f"[ok] published '{article['title']}'")
    return "published"


# Bounded backfill: if a candidate topic fails (quality check / API
# error), try more candidates rather than ending the run with zero
# posts -- without this, a single bad topic zeroes out the entire day's
# output (observed in production: the same clickbait-phrased topic
# failed the quality check twice in a row across two separate days,
# and since articles_per_run=1, there was no second candidate in the
# run to fall back to). Bounded rather than unbounded so a long streak
# of bad candidates can't burn unlimited Groq calls in one run.
MAX_EXTRA_ATTEMPTS = 4


def main() -> int:
    if not os.environ.get("GROQ_API_KEY"):
        print("[fatal] GROQ_API_KEY is not set -- this is a setup error, not a transient one. "
              "See README.md Phase A, step 2.")
        return 1

    articles_per_run = int(os.environ.get("ARTICLES_PER_RUN", "1"))
    run_log = []

    candidates = topic_discovery.get_new_topics(articles_per_run + MAX_EXTRA_ATTEMPTS)
    if not candidates:
        print("[info] no new topics available (seed list exhausted and trends empty); nothing to do")
    else:
        published_count = 0
        for topic in candidates:
            if published_count >= articles_per_run:
                break
            outcome = _process_topic(topic, run_log)
            if outcome == "published":
                published_count += 1
            elif outcome == "quota_exhausted":
                break

    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOGS_DIR / f"run-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json"
    log_path.write_text(json.dumps({"entries": run_log}, indent=2), encoding="utf-8")

    published_slugs = [e["slug"] for e in run_log if e["status"] == "published"]
    # IndexNow is pinged after the deploy by index_changes.py (pinging here
    # sent engines to pages that were not live yet).

    print(f"[done] {len(published_slugs)}/{len(run_log)} topics published this run. Log: {log_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
