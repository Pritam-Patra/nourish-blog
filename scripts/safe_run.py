"""
Runs a script with its output cleaned for public logs:

    python safe_run.py orchestrator.py [args]

GitHub masks exact secret values already. This also removes their
URL-encoded forms, keys in URLs, bearer tokens and Groq organisation ids,
including from error messages and tracebacks. Exit code is passed on.
"""

import os
import re
import subprocess
import sys
from urllib.parse import quote, quote_plus

SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CLIENT_ID|ACCOUNT_ID")
PATTERNS = [
    (re.compile(r"(?i)([?&](?:key|api_key|token|access_token|refresh_token|client_secret|upload_id|sig)=)[^&\s'\")]+"), r"\1***"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-/+=]{8,}"), r"\1***"),
    (re.compile(r"\borg_[A-Za-z0-9]{10,}"), "org_***"),
    (re.compile(r"\bdl-[a-z0-9]{14,}"), "dl-***"),
]


def cleaner(env):
    values = set()
    for name, v in env.items():
        if SECRET_NAME.search(name) and len(v) >= 8:
            values |= {v, quote(v, safe=""), quote_plus(v)}
    ordered = sorted(values, key=len, reverse=True)

    def clean(line):
        for v in ordered:
            line = line.replace(v, "***")
        for rx, sub in PATTERNS:
            line = rx.sub(sub, line)
        return line

    return clean


def main():
    clean = cleaner(os.environ)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    p = subprocess.Popen([sys.executable, "-u", *sys.argv[1:]], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace")
    for line in p.stdout:
        sys.stdout.write(clean(line))
        sys.stdout.flush()
    return p.wait()


if __name__ == "__main__":
    sys.exit(main())
