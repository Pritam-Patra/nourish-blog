"""
Local daily usage guardrail for the Groq free tier.

There is no dollar cost to cap here -- Groq's free tier is $0 -- but it
is rate-limited (requests/day and tokens/day, per model). This ledger is
a conservative local self-throttle so the orchestrator backs off well
before Groq's API would ever return a 429, rather than finding out the
hard way mid-run.

State is persisted to data/rate_ledger.json, committed back to the repo
by CI so usage tracking survives across stateless GitHub Actions runs.
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from groq_limits import DAILY_REQUEST_CAP, DAILY_TOKEN_CAP

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
LEDGER_PATH = DATA_DIR / "rate_ledger.json"

# The publish schedule fires at 18:30 UTC (00:00 IST) -- keying the
# ledger by plain UTC calendar day means that firing lands 18.5 hours
# into its UTC day, not at the start of one, so it competes for
# whatever's left of a quota window that's already mostly elapsed
# (e.g. consumed by earlier manual/test runs that same UTC day) instead
# of getting a fresh budget. Keying by IST calendar day instead makes
# the reset line up with when the scheduled run actually fires.
IST_OFFSET = timedelta(hours=5, minutes=30)


def _day_key(dt: datetime | None = None) -> str:
    dt = dt or datetime.now(timezone.utc)
    return (dt + IST_OFFSET).strftime("%Y-%m-%d")


def _load_ledger() -> dict:
    if not LEDGER_PATH.exists():
        return {}
    with open(LEDGER_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def _save_ledger(ledger: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(LEDGER_PATH, "w", encoding="utf-8") as f:
        json.dump(ledger, f, indent=2, sort_keys=True)


def _today(ledger: dict) -> dict:
    return ledger.get(_day_key(), {"requests": 0, "tokens": 0, "calls": []})


def requests_today() -> int:
    return _today(_load_ledger())["requests"]


def tokens_today() -> int:
    return _today(_load_ledger())["tokens"]


def can_make_request(estimated_tokens: int = 2500) -> bool:
    today = _today(_load_ledger())
    return (
        today["requests"] + 1 <= DAILY_REQUEST_CAP
        and today["tokens"] + estimated_tokens <= DAILY_TOKEN_CAP
    )


def record_usage(model: str, input_tokens: int, output_tokens: int, note: str = "") -> None:
    ledger = _load_ledger()
    day_key = _day_key()
    today = ledger.setdefault(day_key, {"requests": 0, "tokens": 0, "calls": []})
    today["requests"] += 1
    today["tokens"] += input_tokens + output_tokens
    today["calls"].append({
        "ts": datetime.now(timezone.utc).isoformat(),
        "model": model,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "note": note,
    })
    _save_ledger(ledger)


if __name__ == "__main__":
    print(f"Daily caps: {DAILY_REQUEST_CAP} requests, {DAILY_TOKEN_CAP} tokens")
    print(f"Used today ({_day_key()}): {requests_today()} requests, {tokens_today()} tokens")
