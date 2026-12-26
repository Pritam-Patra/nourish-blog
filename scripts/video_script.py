"""
Generates a short-video narration script from an already-published
article -- repurposes existing content rather than burning fresh Groq
quota on a brand-new topic, and naturally promotes the blog itself
(the narration explicitly points viewers to the full article).
"""

import os
import re

import requests

from groq_limits import DEFAULT_MODEL, FALLBACK_MODEL

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"

SYSTEM_PROMPT = """You write narration scripts for 25-35 second vertical short-form
videos (YouTube Shorts / Reels style) that repurpose an existing blog article. The
video is a sequence of scenes: each scene is one line of narration plus the single
food image shown while it is spoken, so what the viewer sees must match what they hear.

Structure (this is the actual retention mechanism, not decoration -- follow it in
order):
1. HOOK (first sentence only, at most 12 words): viewers decide in under two
   seconds, so lead with the payoff -- the result, the time, the number, or the
   mistake to avoid (e.g. "Crispy dosa batter in 10 minutes, no fermenting.").
   Never open with "today", "did you know", "hey guys", "in this video" or the
   dish name alone. Pull the sharpest, most specific fact from the article.
2. PROBLEM/TENSION (1-2 sentences): what's actually at stake or confusing here --
   why this matters, or what most people get wrong about it.
3. VALUE (2-4 sentences): the real payoff -- the actual fact, step, or answer,
   specific and concrete (ingredients, numbers, steps), never generic filler.
4. CTA (final sentence): tell the viewer to save the video and that the full
   recipe is at the link in the channel profile, in one short natural line (e.g.
   "Save this, full recipe's at the link in my profile."). Links inside Shorts are
   not clickable, so never say "link below" or "in the description".

Other rules:
- Spoken, conversational tone -- this will be read aloud by text-to-speech, not read
  on a page. Short sentences, punchy, direct address ("you"). No markdown, no
  headers, no emoji.
- 60-85 words total (roughly 25-35 seconds). Every sentence must earn its place:
  concrete actions and specifics, no filler like "it's so easy" or "you'll love it".
- Write for the ear: numbers as words a speaker would say ("one cup", "ten
  minutes"), no abbreviations ("tbsp" -> "tablespoon"), no parentheses.
- Never invent facts, numbers, or claims not actually in the source article.
- If a "Research cited" list is given, you may include ONE short research-backed
  fact in the VALUE part, phrased carefully with its year and study type (e.g. "A
  2025 meta-analysis found chickpeas blunt the blood-sugar rise after a meal."),
  only if the article body states that finding. Never more than one, never
  overstated, never a cure claim. No citation numbers or brackets.
- Never say "we tried" or claim personal experience.
- Output format:
  Line 1: "TITLE: " followed by a video title of at most 55 characters that names
  the dish and gives a reason to watch (e.g. "Moong Dal Chilla: 20-Minute
  High-Protein Breakfast") -- no hashtags, no emoji, no clickbait.
  Line 2: "HOOK: " followed by 3-6 words of on-screen text shown over the first
  seconds, a benefit or promise, not the dish name alone (e.g. "20-min protein
  breakfast", "No oven, no maida"). No emoji.
  Then 5-7 scene lines, in order, each exactly:
  SCENE: <one or two short spoken sentences> | IMAGE: <what to show, a concrete,
  photographable food scene, e.g. "chickpea flour batter being whisked in a steel
  bowl", "golden chilla cooking on a black iron tawa", "finished chillas stacked
  with green chutney" -- no people, no faces, no text, no hands>
  The first scene is the hook sentence and shows the finished dish at its most
  appetising. The last scene is the CTA and shows the finished dish again.
  Nothing else -- no section labels, no stage directions."""

USER_PROMPT_TEMPLATE = """Source article:

Title: {title}
Description: {description}
{research}

Body:
{body}

Write the narration script now."""


class GroqAPIError(Exception):
    def __init__(self, status_code: int, body: str):
        self.status_code = status_code
        super().__init__(f"Groq API error {status_code}: {body}")


def _call_groq(title: str, description: str, body: str, model: str, research: str = "",
               reasoning_effort: str | None = None) -> str:
    api_key = os.environ["GROQ_API_KEY"]
    response = requests.post(
        GROQ_API_URL,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": USER_PROMPT_TEMPLATE.format(
                    title=title, description=description, body=body[:4000], research=research
                )},
            ],
            # gpt-oss is a reasoning model -- it can spend most or all of
            # max_tokens on internal reasoning before ever producing visible
            # output, leaving empty content. Hit this twice now: 400 produced
            # "" on the first live run, and even 1500 produced "" again once
            # the system prompt grew more detailed (richer instructions seem
            # to induce more reasoning, not just more output). Matching
            # content_writer.py's article-generation budget (3584) rather
            # than guessing another number that might still be too tight.
            "max_tokens": 3584,
            "temperature": 0.7,
            **({"reasoning_effort": reasoning_effort} if reasoning_effort else {}),
        },
        timeout=60,
    )
    if response.status_code != 200:
        raise GroqAPIError(response.status_code, response.text[:500])
    usage = response.json().get("usage", {})
    text = response.json()["choices"][0]["message"]["content"].strip()
    return text, {
        "model": model,
        "input_tokens": usage.get("prompt_tokens", 0),
        "output_tokens": usage.get("completion_tokens", 0),
    }


def generate_script(title: str, description: str, body: str, research: str = "") -> tuple[str, dict]:
    """Returns (narration_text, usage_info). Raises GroqAPIError /
    requests.RequestException on unrecoverable API errors -- caller is
    responsible for catching and skipping rather than blocking."""
    model = DEFAULT_MODEL
    try:
        text, usage = _call_groq(title, description, body, model, research)
    except GroqAPIError as e:
        if e.status_code != 429:
            raise
        model = FALLBACK_MODEL
        text, usage = _call_groq(title, description, body, model, research)
    if not text:
        # Reasoning used the whole budget (seen 6 Dec 2026, Short skipped).
        # One retry with low reasoning effort; usage of both calls is summed
        # so the daily guardrail still counts every token.
        print("[warn] empty narration script, retrying with reasoning_effort=low")
        text, u2 = _call_groq(title, description, body, model, research, reasoning_effort="low")
        usage = {"model": model,
                 "input_tokens": usage["input_tokens"] + u2["input_tokens"],
                 "output_tokens": usage["output_tokens"] + u2["output_tokens"]}
    return text, usage


def parse_scenes(text: str) -> list[tuple[str, str]]:
    """[(narration, image_prompt)] from SCENE lines; [] if the model
    didn't use the scene format."""
    scenes = []
    for line in text.splitlines():
        m = re.match(r"(?i)^\s*scene\s*\d*\s*:\s*(.+?)\s*\|\s*image\s*:\s*(.+)$", line)
        if m:
            narration = m.group(1).strip().strip('"')
            if narration:
                scenes.append((narration, m.group(2).strip().strip('"')))
    return scenes


def parse_script(text: str) -> tuple[str, str, str]:
    """Returns (video_title, hook_text, narration). Title or hook is ""
    if the model left that line out."""
    title, hook, lines = "", "", text.strip().splitlines()
    while lines and re.match(r"(?i)^\s*(title|hook)\s*:", lines[0]):
        key, _, value = lines.pop(0).partition(":")
        value = value.strip().strip('"')
        if key.strip().lower() == "title":
            title = value
        else:
            hook = " ".join(value.split()[:8])
    return title, hook, "\n".join(lines).strip()


def split_title(text: str) -> tuple[str, str]:
    """Returns (video_title, narration). The title is "" if the model
    didn't follow the format -- the caller falls back to the article's."""
    first, _, rest = text.strip().partition("\n")
    if first.upper().startswith("TITLE:") and rest.strip():
        return first.split(":", 1)[1].strip().strip('"'), rest.strip()
    return "", text.strip()


def quality_check(script: str) -> bool:
    """Cheap tripwire -- not a substitute for review."""
    word_count = len(script.split())
    return 40 <= word_count <= 160
