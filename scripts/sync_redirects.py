"""
Keeps 301s from /posts/<slug>/ to the real dated URL /posts/<date>-<slug>/
for every article, in a managed block of site/static/_redirects.

Until 2026-11-29 Mastodon, Pinterest and IndexNow built links without the
date, and Cloudflare served the homepage for them. These redirects make
those already-shared links land on the article. Run before the Hugo build
(publish.yml does); safe to run any time.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
POSTS = ROOT / "site" / "content" / "posts"
REDIRECTS = ROOT / "site" / "static" / "_redirects"
START = "# --- slug -> dated post URL (managed by scripts/sync_redirects.py) ---"
END = "# --- end slug redirects ---"
DATED = re.compile(r"^(\d{4}-\d{2}-\d{2})-(.+)$")


def main() -> int:
    text = REDIRECTS.read_text(encoding="utf-8") if REDIRECTS.exists() else ""
    text = re.sub(rf"\n?{re.escape(START)}.*?{re.escape(END)}\n?", "\n", text, flags=re.S).rstrip("\n") + "\n"
    existing = {line.split()[0]: line.split()[1] for line in text.splitlines()
                if line.strip() and not line.startswith("#") and len(line.split()) >= 2}

    lines = []
    for path in sorted(POSTS.glob("*.md")):
        m = DATED.match(path.stem)
        if not m:
            continue
        slug, target = m.group(2), f"/posts/{path.stem}/"
        if target in existing:  # article taken down: follow its redirect (home or its rewrite)
            target = existing[target]
        for src in (f"/posts/{slug}/", f"/posts/{slug}"):
            if src not in existing:
                lines.append(f"{src} {target} 301")

    REDIRECTS.write_text(text + "\n" + START + "\n" + "\n".join(lines) + "\n" + END + "\n", encoding="utf-8")
    print(f"[sync_redirects] {len(lines)} slug redirects")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
