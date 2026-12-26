"""
Picks the next topic(s) to write about.

Tries free Google Trends data (via pytrends) first, falls back to a
curated seed list on any failure (rate limiting, network issues, API
shape changes) -- topic discovery must never be the reason a scheduled
run fails outright.
"""

import json
import re
import xml.etree.ElementTree as ET
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import quote_plus

import requests

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
ARCHIVE_PATH = DATA_DIR / "archive.json"
SEED_PATH = DATA_DIR / "seed_topics.json"

SEED_KEYWORDS = ["healthy recipes", "nutrition tips", "meal prep", "healthy indian food"]

# Free, no-key Google News RSS search -- used to catch food/health news
# and recipes that have "gained massive traction" recently, which a
# fixed evergreen seed list by definition can't. Checked first, ahead
# of Google Trends and the seed list, since recency/virality is the
# point of this source.
NEWS_QUERIES = ["viral recipe", "easy recipe", "indian recipe"]

# Free, no-key Google Autocomplete -- real phrasings people actually
# search for, used for topic-gap analysis: what's consistently in
# demand in this niche that the archive doesn't cover yet. This is a
# query/keyword signal, not competitor content -- never used to copy
# or paraphrase another site's writing, only to see what readers are
# searching for.
AUTOCOMPLETE_SEEDS = [
    "healthy indian ", "easy recipe for ", "how to cook ", "benefits of eating ",
    "healthy breakfast ", "quick dinner ", "meal prep ", "vegetarian ",
]

# Google Trends' "rising related queries" can return noise unrelated to
# the seed keyword (observed in production, back when this site covered
# AI tools: a raw substring check on "ai" matched inside "repAIrs",
# letting a car-repair topic through; the generic stem "tool" matched
# "cooking tools", letting an unrelated recipe topic through). A
# trending candidate is only accepted if it plausibly belongs to this
# site's niche, matched on whole words (or a safe prefix for longer
# stems) -- deliberately excluding words too generic in everyday
# English to serve as a reliable single-word signal. This matters more
# than it looks: an off-niche article hurts both SEO topical authority
# and AdSense/affiliate approval odds.
NICHE_SHORT_EXACT = {"diet", "vegan", "keto", "paleo"}
NICHE_STEM_PREFIXES = [
    "recipe", "nutrit", "healthy", "cook", "meal", "kitchen",
    "ingredient", "vegetarian", "protein", "calorie", "snack",
    "breakfast", "dinner", "lunch", "smoothie", "grocery", "pantry", "bake",
    # Indian cuisine terms -- specific enough to be unambiguous food
    # signals on their own, unlike a bare "indian" (which could mean
    # anything from politics to cricket and isn't included here).
    "curry", "paneer", "dal", "lentil", "roti", "chapati", "biryani",
    "masala", "chutney", "tandoori", "dosa", "idli", "sabzi", "samosa",
]


def _is_on_niche(topic: str) -> bool:
    words = re.findall(r"[a-z0-9']+", topic.lower())
    for word in words:
        if word in NICHE_SHORT_EXACT:
            return True
        if any(word.startswith(stem) for stem in NICHE_STEM_PREFIXES):
            return True
    return False


def _load_archive() -> dict:
    if not ARCHIVE_PATH.exists():
        return {"published": [], "rejected": []}
    with open(ARCHIVE_PATH, "r", encoding="utf-8") as f:
        archive = json.load(f)
    archive.setdefault("rejected", [])
    return archive


def _save_archive(archive: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(ARCHIVE_PATH, "w", encoding="utf-8") as f:
        json.dump(archive, f, indent=2, sort_keys=True)


def _is_similar(a: str, b: str, threshold: float = 0.6) -> bool:
    return SequenceMatcher(None, a.lower(), b.lower()).ratio() >= threshold


def _dedupe(candidates: list[str], already_published: list[str]) -> list[str]:
    fresh = []
    for c in candidates:
        if c not in fresh and not any(_is_similar(c, p) for p in already_published):
            fresh.append(c)
    return fresh


# News search pulls in more than consumer food stories: market-research
# press releases ("Healthy Food Market Size, Share, Trends 2036") and
# clinical/academic study titles ("...Enteral Nutrition in Mechanically
# Ventilated ICU Patients: A Propensity-Matched Cohort Study") both
# match our niche keywords but are not remotely suitable source
# material for a consumer recipe/nutrition blog -- the clinical-study
# case especially: picking that as a topic at all is a YMYL risk the
# writing-time guardrails shouldn't have to catch alone.
NOT_CONSUMER_CONTENT = [
    "market size", "market share", "market forecast",
    "cohort study", "clinical trial", "randomized controlled",
    "retrospective", "propensity-matched", "systematic review",
    "meta-analysis", "intensive care unit", "mechanically ventilated",
    "enteral nutrition", "peer-reviewed",
]


# A news headline is only usable if it is about a dish someone can cook.
# Product launches, retail/brand news, reviews, people and policy stories
# all matched the niche keywords before (a skincare brand called "Glow
# Recipe", a protein-bar retail launch, a nonprofit's funding) and were
# then written up from the headline alone, which means invented details.
NOT_COOKABLE = [
    "launch", "review", "arrive", "recall", "retail", "store", "shoppe",
    "ulta", "sephora", "skincare", "beauty", "mask", "brand", "announce",
    "partner", "nonprofit", "funding", "standard", "policy", "school",
    "childcare", "study", "stock", "sales", "ceo", "restaurant", "olympic",
    "athlete", "lawsuit", "price", "deal", "sale", "gift", "cookbook",
    "show", "season", "episode", "judge", "celebrity",
]
INDIAN_TERMS = [
    "indian", "curry", "paneer", "dal", "roti", "chapati", "biryani",
    "masala", "chutney", "tandoori", "dosa", "idli", "sabzi", "samosa",
    "poha", "upma", "khichdi", "chilla", "rajma", "chana", "sambar",
    "pulao", "kadhi", "thepla", "bharta", "raita", "paratha",
]


def _words(topic: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", topic.lower())


def _is_indian(topic: str) -> bool:
    return any(w.startswith(term) for w in _words(topic) for term in INDIAN_TERMS)


def _is_cookable_headline(headline: str) -> bool:
    words = _words(headline)
    if any(w.startswith(bad) for w in words for bad in NOT_COOKABLE):
        return False
    return any(w.startswith("recipe") for w in words) or _is_indian(headline)


def _news_candidates() -> list[str]:
    """Google News RSS search, no account/key needed. Best-effort: any
    failure (network, parse error, malformed feed) just yields no
    candidates from this source rather than failing the run."""
    candidates = []
    try:
        for query in NEWS_QUERIES:
            url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
            resp = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
            resp.raise_for_status()
            root = ET.fromstring(resp.content)
            for item in root.findall(".//item")[:6]:
                title_el = item.find("title")
                if title_el is not None and title_el.text:
                    # Google News titles are typically "Headline - Source"
                    title = title_el.text.rsplit(" - ", 1)[0].strip()
                    candidates.append(title)
    except Exception:
        return []
    candidates = [c for c in candidates if not any(bad in c.lower() for bad in NOT_CONSUMER_CONTENT)]
    return [c for c in candidates if _is_cookable_headline(c)]


def _trending_candidates() -> list[str]:
    """Rising queries -- recent/viral spikes, not consistently popular
    evergreen topics (that's _gap_candidates below)."""
    try:
        from pytrends.request import TrendReq

        pytrends = TrendReq(hl="en-US", tz=0, timeout=(5, 10))
        candidates = []
        for kw in SEED_KEYWORDS:
            pytrends.build_payload([kw], timeframe="now 7-d")
            related = pytrends.related_queries().get(kw, {})
            rising = related.get("rising")
            if rising is not None and not rising.empty:
                candidates.extend(rising["query"].tolist())
        return [c for c in candidates if _is_on_niche(c)]
    except Exception:
        return []


# Autocomplete surfaces real search demand, but some of it is intent
# we can't actually serve with a blog article: local/"near me" lookups
# (we're not a restaurant directory) and dictionary-style "X meaning"
# queries (a one-line definition isn't a useful article).
NOT_ARTICLE_INTENT = ["near me", "meaning", "restaurant", "cafe"]


def _autocomplete_candidates() -> list[str]:
    """Google Autocomplete (free, no key) for a set of niche seed
    prefixes -- surfaces real, consistently-searched phrasings (not
    just this week's spikes) that we may not have covered yet."""
    candidates = []
    try:
        for prefix in AUTOCOMPLETE_SEEDS:
            url = f"https://suggestqueries.google.com/complete/search?client=firefox&q={quote_plus(prefix)}"
            resp = requests.get(url, timeout=10)
            resp.raise_for_status()
            suggestions = resp.json()[1]
            candidates.extend(suggestions)
    except Exception:
        return []
    candidates = [c for c in candidates if not any(bad in c.lower() for bad in NOT_ARTICLE_INTENT)]
    return [c for c in candidates if _is_on_niche(c)]


def _gap_candidates() -> list[str]:
    """Evergreen, consistently-popular topics (Google Trends' 'top'
    related queries, plus Autocomplete) -- the actual topic-gap
    signal: what's reliably in demand in this niche, as distinct from
    this week's viral spikes (_trending_candidates) or breaking news
    (_news_candidates). Filtering against the published archive (done
    once, in get_new_topics) is what turns "popular" into "a gap"."""
    candidates = list(_autocomplete_candidates())
    try:
        from pytrends.request import TrendReq

        pytrends = TrendReq(hl="en-US", tz=0, timeout=(5, 10))
        for kw in SEED_KEYWORDS:
            pytrends.build_payload([kw], timeframe="today 12-m")
            related = pytrends.related_queries().get(kw, {})
            top = related.get("top")
            if top is not None and not top.empty:
                candidates.extend(top["query"].tolist())
    except Exception:
        pass
    return [c for c in candidates if _is_on_niche(c)]


# Which source each candidate in the current pool came from, so
# mark_published can record it -- the news cap and the Indian share
# below are both computed from that history.
_SOURCES: dict[str, str] = {}

NEWS_EVERY = 5  # at most one news-derived post in any five


def _interleave(first: list[str], second: list[str]) -> list[str]:
    out = []
    for i in range(max(len(first), len(second))):
        if i < len(first):
            out.append(first[i])
        if i < len(second):
            out.append(second[i])
    return out


def get_new_topics(n: int = 1) -> list[str]:
    archive = _load_archive()
    # Excludes both published topics and ones already tried and rejected,
    # so a failing topic can't keep winning the same slot run after run.
    excluded = [p["topic"] for p in archive["published"]] + [r["topic"] for r in archive["rejected"]]
    # Posts from before sources were recorded were mostly news rewrites.
    history = [p.get("source", "news") for p in archive["published"]]

    with open(SEED_PATH, "r", encoding="utf-8") as f:
        seeds = json.load(f)
    gap = _gap_candidates()

    # Evergreen dishes lead: the curated single-dish seeds first, then
    # autocomplete/Trends demand. News rewrites can't outrank the outlet
    # that broke the story and go stale in days, so they are capped.
    indian = seeds["indian"] + [c for c in gap if _is_indian(c)]
    general = seeds["general"] + [c for c in gap if not _is_indian(c)]

    # Indian cuisine is every second post.
    if history and history[-1] == "indian":
        evergreen = _interleave(general, indian)
    else:
        evergreen = _interleave(indian, general)

    # News/viral rewrites are switched off (Nov 2026): AdSense flagged the
    # site's content, and trend pieces ("viral recipes", celebrity diets)
    # were the weakest, least on-niche posts. Evergreen dishes only.
    news = []

    _SOURCES.clear()
    for topic in general:
        _SOURCES[topic] = "general"
    for topic in indian:
        _SOURCES[topic] = "indian"
    for topic in news:
        _SOURCES[topic] = "news"

    return _dedupe(news + evergreen, excluded)[:n]


def mark_published(topic: str, slug: str) -> None:
    archive = _load_archive()
    archive["published"].append({"topic": topic, "slug": slug, "source": _SOURCES.get(topic, "general")})
    _save_archive(archive)


def mark_rejected(topic: str, reason: str) -> None:
    """Called when a topic was attempted but never published (quality
    check failed on every model, or an unrecoverable API/network error)
    -- keeps it out of future candidate pools so it can't keep occupying
    the top slot forever. Not a verdict on the topic itself, just
    "already tried, didn't pan out, move on"."""
    archive = _load_archive()
    archive["rejected"].append({"topic": topic, "reason": reason})
    _save_archive(archive)
