"""
Upgrades older articles (written before research-backed writing), up to
PER_RUN per run (default 2, env REFRESH_PER_RUN): finds peer-reviewed studies for the article, writes a short
"## What the research says" section that cites them, fact-checks it
against the abstracts, and stores the references in the front matter.

Best effort and quota-aware: if anything fails, the article is simply
left as it was and tried again on a later run (up to 3 attempts).
"""

import json
import os
import re
import time
from datetime import datetime, timezone

import yaml

import content_writer
import rate_guardrail
import research
from orchestrator import POSTS_DIR

TOKEN_ESTIMATE = 9000
PER_RUN = int(os.environ.get("REFRESH_PER_RUN", "2"))
PAUSE_SECONDS = 65  # lets Groq's per-minute token window (8K TPM) reset between articles
SECTION_SYSTEM = content_writer.SYSTEM_PROMPT

SECTION_USER = """Article title: "{title}"

Here is the article (for context only, do not rewrite it):
{body}

{rules}

Write ONLY a new section for this article, in Markdown, starting with the line
"## What the research says", then 2-4 short bullet points or 1-2 short
paragraphs summarising relevant findings, each with its citation number. If
none of the papers are relevant to this article, reply with exactly: NONE"""


def _split(text: str):
    _, fm_text, body = text.split("---", 2)
    return fm_text, body


def _candidates():
    for path in sorted(POSTS_DIR.glob("*.md")):
        fm_text, body = _split(path.read_text(encoding="utf-8"))
        fm = yaml.safe_load(fm_text) or {}
        if fm.get("draft") or fm.get("references") or (fm.get("research_attempts") or 0) >= 3:
            continue
        yield path, fm_text, body, fm


def _set_fm(fm_text: str, key: str, value) -> str:
    line = f"{key}: {json.dumps(value, ensure_ascii=False)}"
    pat = re.compile(rf"^{key}:.*$", re.M)
    if pat.search(fm_text):
        return pat.sub(lambda _: line, fm_text, count=1)
    return fm_text.rstrip("\n") + "\n" + line + "\n"


def _insert_section(body: str, section: str) -> str:
    """Before the affiliate block / last section if present, else at the end."""
    for marker in ("\n## Shop", "\n---\n*As an Amazon", "\n## Final", "\n## Conclusion", "\n## Bottom line"):
        i = body.find(marker)
        if i > 0:
            return body[:i].rstrip() + "\n\n" + section.strip() + "\n\n" + body[i:].lstrip("\n")
    return body.rstrip() + "\n\n" + section.strip() + "\n"


def refresh_one() -> bool:
    """Upgrades the next candidate. Returns False when there is nothing
    (more) to do or the daily quota is reached."""
    for path, fm_text, body, fm in _candidates():
        if not rate_guardrail.can_make_request(TOKEN_ESTIMATE):
            print("[refresh] daily quota reached")
            return False
        title = str(fm.get("title") or "")
        attempts = int(fm.get("research_attempts") or 0) + 1
        fm_text = _set_fm(fm_text, "research_attempts", attempts)
        try:
            queries, foods, usage = content_writer.research_queries(title)
            rate_guardrail.record_usage(**usage, note=f"refresh queries: {title}")
            papers = research.find_papers(queries, must=foods) if queries else []
            section = ""
            if papers:
                context = research.research_context(papers)
                text, usage = content_writer._chat(
                    SECTION_SYSTEM,
                    SECTION_USER.format(title=title, body=body[:3500],
                                        rules=content_writer.RESEARCH_RULES.format(context=context)),
                    content_writer.DEFAULT_MODEL, max_tokens=2000, temperature=0.4)
                rate_guardrail.record_usage(**usage, note=f"refresh section: {title}")
                if text.strip().upper() != "NONE" and "## What the research says" in text:
                    section = text[text.index("## What the research says"):]
                    section, removed, usage = content_writer.fact_check(section, context)
                    if usage:
                        rate_guardrail.record_usage(**usage, note=f"refresh fact-check: {title}")
                    section, cited = research.finalize_citations(section, papers)
                    if cited and re.search(r"\[\[\d+\]\]", section):
                        body = _insert_section(body, section)
                        fm_text = _set_fm(fm_text, "references", cited)
                        # Fresh lastmod: sitemap tells Google, and index_changes.py
                        # re-pings IndexNow for the updated page after deploy.
                        fm_text = _set_fm(fm_text, "lastmod", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
                        print(f"[refresh] {path.name}: added research section, {len(cited)} references")
                    else:
                        print(f"[refresh] {path.name}: nothing survived fact-checking")
                else:
                    print(f"[refresh] {path.name}: no relevant research")
            else:
                print(f"[refresh] {path.name}: no papers found")
        except Exception as e:
            print(f"[refresh] {path.name}: failed ({e})")
        path.write_text("---" + fm_text + "---" + body, encoding="utf-8")
        return True
    print("[refresh] all articles already have research")
    return False


if __name__ == "__main__":
    for i in range(PER_RUN):
        if i:
            time.sleep(PAUSE_SECONDS)
        if not refresh_one():
            break
