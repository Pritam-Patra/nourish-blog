"""
Generates one article via the Groq API (OpenAI-compatible chat completions
endpoint), using free-tier open-weight models -- no dollar cost.

Cost control here means staying inside Groq's free-tier rate limits, not
a budget: rate_guardrail.py tracks daily request/token counts locally so
the orchestrator backs off before hitting a 429, and content_writer falls
back from the primary model to a higher-quota model on a 429 or a failed
quality check.
"""

import os
import re

import requests

from groq_limits import DEFAULT_MODEL

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"

SYSTEM_PROMPT = """You are a writer for a blog about healthy food, home cooking, and practical nutrition.
Write genuinely useful, accurate, non-hype articles aimed at home cooks and people building healthier everyday eating habits.
This is a food and lifestyle blog, not a medical source: never give medical advice, diagnoses, treatment recommendations, or dosage/supplement guidance. For any health-related claim, stick to widely-accepted general nutrition information, and where relevant note that readers should consult a doctor or registered dietitian for personal medical advice.
Never invent specific nutrition numbers (calories, nutrient amounts, percentages) or scientific claims you are not confident about -- write generally rather than inventing precise figures.
Do not mention specific affiliate programs, discount codes, or claim personal experience cooking a dish.
You are given only a topic line, never a source article. Never state specifics about a named product, brand, company, person, price, date or event -- you have no way to know them. If the topic reads like a news headline, write about the dish itself and how to cook it, not about the news. Never call an article a "review".
Prefer one specific dish covered in full depth over a roundup: when the topic names a single dish, write that one recipe.
Write in a clear, warm, direct voice. No filler, no "in today's fast-paced world" openers, no forced enthusiasm.
This content will be published with a clear AI-assisted-content disclosure, so do not claim to be human-written.

Every dish you discuss -- whether the article covers one recipe or several -- must
be concrete and actually usable, not a vague summary: real ingredient amounts and
clear step-by-step instructions a reader could follow in their kitchen. "Here's what
it is and some tips" is not enough. If the topic naturally covers multiple dishes
(a roundup/listicle), cover 3-5 of them in full depth rather than many superficially.

For every dish, briefly note its general health/nutrition angle (e.g. what food
group or nutrients it contributes, why it fits a balanced diet) -- general
information only, consistent with the no-medical-advice rule above.

When an ingredient has a common native or regional name (especially Hindi/Indian
names), give the native name in brackets after the English name the first time it
appears, e.g. "lentils (dal)", "chickpea flour (besan)", "clarified butter (ghee)",
"turmeric (haldi)". Only do this where a real native name is commonly used --
never invent one.

SEO: pick one specific, realistic search phrase a reader would type to find this
article (the "focus keyword") and make sure it appears naturally in the title, the
first paragraph, and at least one ## heading -- never force it in awkwardly or
repeat it unnaturally (keyword stuffing hurts more than it helps).
"""

USER_PROMPT_TEMPLATE = """Write a blog article on this topic: "{topic}"

Respond in EXACTLY this format, nothing before or after it:

TITLE: <article title, under 60 characters, no clickbait, includes the focus keyword>
DESCRIPTION: <meta description, 140-160 characters, plain language, includes the focus keyword>
FOCUS_KEYWORD: <the specific search phrase you chose, 2-5 words>
IMAGE_QUERY: <a short, CONCRETE, visually photographable food term for the hero
image, 2-3 words, e.g. "dal curry" or "chocolate mug cake" or "roasted vegetables"
-- must name a specific dish or food, never an abstract concept like "viral
recipes" or "meal prep tips" (those return no usable photos)>
TAGS: <3-5 comma-separated lowercase tags, specific to THIS article's actual
content -- the dish name, main ingredient(s), cuisine, or diet type genuinely
covered (e.g. "dal", "lentils", "indian cuisine", "high protein", "vegetarian").
These are shown publicly as clickable tags on the site and as hashtags when
shared, so they must accurately describe what this specific article is about --
never generic filler repeated across unrelated articles (e.g. "food", "recipe",
"cooking", "healthy" on their own, with nothing specific to this topic).
PRODUCT_CATEGORY: <a short, generic physical product category genuinely relevant to
this article that someone might shop for, e.g. "air fryer" or "chef's knife" or
"meal prep containers" -- NOT a specific product name, brand, or model. Leave this
field completely empty if no product category is genuinely relevant to the topic --
do not force one.>
IS_RECIPE: <"yes" only if this article is a single specific recipe with concrete
ingredients and steps, otherwise "no" -- a general guide (e.g. "how to meal prep")
is NOT a recipe even if it mentions food>
PREP_TIME_MINUTES: <integer, only if IS_RECIPE is yes, otherwise leave empty>
COOK_TIME_MINUTES: <integer, only if IS_RECIPE is yes, otherwise leave empty>
SERVINGS: <integer, only if IS_RECIPE is yes, otherwise leave empty>
INGREDIENTS: <only if IS_RECIPE is yes: a single line of ingredients separated by
" | ", e.g. "2 cups rice | 1 onion, diced | 1 tsp turmeric (haldi)" -- otherwise
leave empty>
---
<the full article body in Markdown, starting with a single # heading matching the title,
using ## for each major section, at least 700 words, practical and specific.

If IS_RECIPE is yes: the body must include a readable "## Ingredients" bulleted
list (with real amounts) and a numbered "## Instructions" section, plus a short
health/nutrition note -- the INGREDIENTS field above is separate structured data
for search engines, not a replacement for what readers actually see on the page.

If the article covers multiple dishes instead: give each dish its own ### subheading
with a real ingredient list, numbered steps, and a short health/nutrition note --
not just a one-paragraph description.>
"""


class GroqAPIError(Exception):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        super().__init__(f"Groq API error {status_code}: {message}")


def _chat(system: str, user: str, model: str, max_tokens: int, temperature: float = 0.3) -> tuple[str, dict]:
    response = requests.post(
        GROQ_API_URL,
        headers={"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}", "Content-Type": "application/json"},
        json={"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
              "max_tokens": max_tokens, "temperature": temperature},
        timeout=90,
    )
    if response.status_code != 200:
        raise GroqAPIError(response.status_code, response.text[:500])
    data = response.json()
    usage = {"model": model, "input_tokens": data["usage"]["prompt_tokens"],
             "output_tokens": data["usage"]["completion_tokens"]}
    return data["choices"][0]["message"]["content"] or "", usage


# ---------------------------------------------------------------- research

QUERY_SYSTEM = """You turn a food blog topic into searches for a medical research database
(Europe PMC / PubMed). Think about which health or nutrition questions a careful
reader would have about this dish and its main ingredients (e.g. blood sugar,
cholesterol, protein, fibre, satiety, gut health) and target human studies."""

QUERY_USER = """Topic: "{topic}"

Reply in EXACTLY this format, nothing else:
FOODS: <2-4 single English words naming the key ingredients as they would appear in a
paper title, comma separated, e.g. "chickpea, legume, pulse" or "oat, oats">
QUERY1: <search, e.g. TITLE_ABS:(chickpea OR pulses) AND (glycemic OR "blood glucose") AND (humans OR adults)>
QUERY2: <a second search on a different health angle, same syntax>"""


def research_queries(topic: str, model: str = DEFAULT_MODEL) -> tuple[list[str], list[str], dict]:
    """Returns (queries, food_words, usage)."""
    text, usage = _chat(QUERY_SYSTEM, QUERY_USER.format(topic=topic), model, max_tokens=900)
    foods, queries = [], []
    for line in text.splitlines():
        key, _, value = line.partition(":")
        key, value = key.strip().upper(), value.strip()
        if key == "FOODS":
            foods = [w.strip().lower() for w in value.split(",") if w.strip()]
        elif key.startswith("QUERY") and value:
            queries.append(value)
    return queries[:3], foods[:4], usage


RESEARCH_RULES = """
RESEARCH (peer-reviewed papers found for this topic; use them, and ONLY them, for
health and nutrition statements):

{context}

How to use the research:
- When a health or nutrition statement is supported by one of these abstracts, put
  its number in square brackets right after the sentence, e.g. "... after a meal [1]."
- Only cite a paper for what its abstract actually says. Describe findings
  carefully ("a 2025 meta-analysis found...", "studies suggest...") -- never
  overstate, never turn an association into a cure or a guarantee.
- Do not invent numbers or results that are not in the abstract. Do not cite
  papers that are not listed. Cooking steps need no citations.
- Do not write a references or sources section -- it is added automatically.
- If none of the papers fit the dish, write general information without citations.
- When papers fit, add a short "## What the research says" section (before the
  closing section) summarising 2-3 relevant findings in plain language, each cited.
- Never give nutrition numbers (grams of protein/fibre, calories, percentages)
  unless they appear in an abstract and are cited.
"""


FACTCHECK_SYSTEM = """You are a strict scientific fact-checker for a food blog. You compare
sentences against the abstracts of the papers they cite."""

FACTCHECK_USER = """Papers:

{context}

Sentences from the article. Most cite papers by number; some make nutrition
claims without a citation:

{sentences}

A sentence is SUPPORTED if it fairly summarises what its cited abstract says,
even in looser, everyday words. Be fair, not pedantic.

Flag a sentence only when it clearly:
- states a finding that its cited abstract does not report or contradicts,
- gives a specific number (grams, calories, percentages) found in no abstract,
- promises a cure, treatment or guaranteed result.

For each flagged sentence output one line:
REMOVE: <the sentence, copied exactly>
Output nothing else. If nothing needs removing, output exactly: NONE"""


_NUTRIENT = re.compile(r"\b(protein|fib(?:er|re)|calories?|kcal|vitamins?|minerals?|iron|calcium|potassium|"
                       r"magnesium|glycemic|glycaemic|cholesterol|antioxidants?)\b", re.I)


def _cited_sentences(body: str) -> list[str]:
    """Sentences to fact-check: every cited one, plus uncited prose that
    puts a number on a nutrient (ingredient lists and steps are skipped)."""
    out = []
    for para in body.split("\n"):
        line = para.strip()
        if not line or line.startswith(("#", "-", "*", "|")) or re.match(r"\d+\.\s", line):
            continue
        for sent in re.split(r"(?<=[.!?])\s+", line):
            cited = re.search(r"\[\d+(?:\s*[,\u2013-]\s*\d+)*\]", sent)
            numeric_claim = re.search(r"\d", sent) and _NUTRIENT.search(sent)
            if cited or numeric_claim:
                out.append(sent.strip())
    return out


def fact_check(body: str, context: str, model: str = DEFAULT_MODEL) -> tuple[str, list[str], dict | None]:
    """Removes cited sentences the abstracts don't support.
    Returns (body, removed_sentences, usage)."""
    sentences = _cited_sentences(body)
    if not sentences:
        return body, [], None
    text, usage = _chat(FACTCHECK_SYSTEM, FACTCHECK_USER.format(
        context=context, sentences="\n".join(f"- {x}" for x in sentences)), model, max_tokens=1500, temperature=0)
    removed = []
    for line in text.splitlines():
        if line.strip().upper().startswith("REMOVE:"):
            sent = line.split(":", 1)[1].strip().strip('"')
            if sent and sent in body:
                body = body.replace(sent, "")
                removed.append(sent)
    body = re.sub(r"[ \t]{2,}", " ", body)
    return body, removed, usage


def _parse_response(text: str) -> dict:
    header, _, body = text.partition("---")
    fields = {
        "title": "", "description": "", "tags": [], "product_category": "",
        "focus_keyword": "", "image_query": "", "is_recipe": False,
        "prep_time_minutes": "", "cook_time_minutes": "", "servings": "",
        "ingredients": [],
    }
    for line in header.strip().splitlines():
        upper = line.upper()
        if upper.startswith("TITLE:"):
            fields["title"] = line.split(":", 1)[1].strip()
        elif upper.startswith("DESCRIPTION:"):
            fields["description"] = line.split(":", 1)[1].strip()
        elif upper.startswith("FOCUS_KEYWORD:"):
            fields["focus_keyword"] = line.split(":", 1)[1].strip()
        elif upper.startswith("IMAGE_QUERY:"):
            fields["image_query"] = line.split(":", 1)[1].strip()
        elif upper.startswith("TAGS:"):
            tags = line.split(":", 1)[1].strip()
            fields["tags"] = [t.strip().lower() for t in tags.split(",") if t.strip()]
        elif upper.startswith("PRODUCT_CATEGORY:"):
            fields["product_category"] = line.split(":", 1)[1].strip()
        elif upper.startswith("IS_RECIPE:"):
            fields["is_recipe"] = line.split(":", 1)[1].strip().lower().startswith("y")
        elif upper.startswith("PREP_TIME_MINUTES:"):
            fields["prep_time_minutes"] = line.split(":", 1)[1].strip()
        elif upper.startswith("COOK_TIME_MINUTES:"):
            fields["cook_time_minutes"] = line.split(":", 1)[1].strip()
        elif upper.startswith("SERVINGS:"):
            fields["servings"] = line.split(":", 1)[1].strip()
        elif upper.startswith("INGREDIENTS:"):
            ingredients = line.split(":", 1)[1].strip()
            fields["ingredients"] = [i.strip() for i in ingredients.split("|") if i.strip()]
    fields["body"] = body.strip()
    return fields


GENERIC_FILLER_TAGS = {"food", "recipe", "recipes", "cooking", "healthy", "nutrition", "health", "diet"}


def quality_check(article: dict) -> bool:
    """Cheap heuristic gate -- not a substitute for human review, just a
    tripwire against obviously broken output (empty fields, near-empty
    body, or tags that are missing/too generic to be the accurate,
    article-specific hashtags and on-site tag pills they're used as)."""
    if not article["title"] or not article["description"] or not article["body"]:
        return False
    word_count = len(article["body"].split())
    header_count = article["body"].count("\n## ")
    if word_count < 500 or header_count < 2:
        return False
    tags = article.get("tags") or []
    if len(tags) < 3 or all(t in GENERIC_FILLER_TAGS for t in tags):
        return False
    return True


def generate_article(topic: str, model: str = DEFAULT_MODEL, research: str = "") -> tuple[dict, dict]:
    """Returns (article_fields, usage_info).

    Raises GroqAPIError / requests.RequestException on unrecoverable API
    errors -- the caller (orchestrator) is responsible for catching,
    logging, and skipping the cycle rather than blocking on a human.
    """
    api_key = os.environ["GROQ_API_KEY"]

    response = requests.post(
        GROQ_API_URL,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": USER_PROMPT_TEMPLATE.format(topic=topic)
                 + (RESEARCH_RULES.format(context=research) if research else "")},
            ],
            "max_tokens": 3584,
            "temperature": 0.7,
        },
        timeout=60,
    )

    if response.status_code != 200:
        raise GroqAPIError(response.status_code, response.text[:500])

    data = response.json()
    text = data["choices"][0]["message"]["content"]
    article = _parse_response(text)
    usage = {
        "model": model,
        "input_tokens": data["usage"]["prompt_tokens"],
        "output_tokens": data["usage"]["completion_tokens"],
    }
    return article, usage
