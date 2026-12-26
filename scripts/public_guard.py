"""
Keeps private files and credentials out of this public repository.

    python scripts/public_guard.py repo     before every commit/push: fails if
                                            a tracked or staged file is private
                                            or looks like it holds a credential
    python scripts/public_guard.py overlay  private files arrived
    python scripts/public_guard.py deploy   before every deploy: fails if the
                                            built site lacks the paid downloads

Messages never show the private folder name or a matched value.
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIN_PDFS = 100

PRIVATE = re.compile(
    r"^(products|assets|functions|logs|\.private)/"
    r"|^site/static/(files|books|dl-[^/]*)/|^site/static/_headers$|^site/content/books/"
    r"|(^|/)\.env|(^|/)id_(rsa|ed25519|ecdsa)|\.(pdf|epub|pem|key|p12|pfx|docx)$", re.I)
SECRET = re.compile(
    rb"-----BEGIN [A-Z ]*PRIVATE KEY-----|gsk_[A-Za-z0-9]{20}|gh[pousr]_[A-Za-z0-9]{30}|github_pat_[A-Za-z0-9_]{30}"
    rb"|AIza[0-9A-Za-z_-]{35}|GOCSPX-[A-Za-z0-9_-]{20}|\b1//0[A-Za-z0-9_-]{30}|ya29\.[A-Za-z0-9_-]{20}"
    rb"|\bsk-[A-Za-z0-9_-]{24}|\bsk_[A-Za-z0-9]{20}|AKIA[0-9A-Z]{16}|\bdl-(?=[a-z]*[0-9])[a-z0-9]{14,}"
    rb"|(?i:(?:api_?key|token|secret|password)[\"']?\s*[:=]\s*[\"'][A-Za-z0-9_\-/+.]{20,}[\"'])")
# Cloudflare Web Analytics tag: public by design, it is in every page's HTML.
ANALYTICS = re.compile(rb"data-cf-beacon='[^']*'")
BINARY = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".ico", ".mp3", ".mp4", ".ttf", ".woff", ".woff2"}


def repo() -> list[str]:
    names = subprocess.run(["git", "ls-files", "-z", "--cached"], cwd=ROOT, capture_output=True, check=True).stdout
    bad = []
    for name in filter(None, names.decode("utf-8").split("\0")):
        if PRIVATE.search(name):
            bad.append("a private file is tracked (" + name.split("/")[0] + "/...)")
            continue
        p = ROOT / name
        if p.suffix.lower() not in BINARY and p.is_file() and SECRET.search(ANALYTICS.sub(b"", p.read_bytes())):
            bad.append(f"possible credential or private link in {name}")
    return bad


def _files(base: Path) -> list[str]:
    bad = []
    if len(list((base / "files").glob("*.pdf"))) < MIN_PDFS:
        bad.append("paid e-book files are missing")
    if not list(base.glob("dl-*/*.pdf")):
        bad.append("the meal-plan download is missing")
    if not (base / "_headers").is_file():
        bad.append("_headers is missing")
    if not (ROOT / "functions" / "files" / "[[path]].js").is_file():
        bad.append("checkout functions are missing (paid files would be unprotected)")
    return bad


def overlay() -> list[str]:
    bad = _files(ROOT / "site" / "static")
    if not (ROOT / "products" / "books" / "images.py").is_file():
        bad.append("photo library is missing")
    return bad


def deploy() -> list[str]:
    public = ROOT / "site" / "public"
    bad = _files(public)
    if not (public / "books" / "index.json").is_file():
        bad.append("e-book catalogue is missing")
    return bad


if __name__ == "__main__":
    mode = sys.argv[1]
    problems = {"repo": repo, "overlay": overlay, "deploy": deploy}[mode]()
    for p in problems:
        print(f"::error::[guard] {p}")
    print(f"[guard] {mode}: {'FAILED' if problems else 'ok'}")
    sys.exit(1 if problems else 0)
