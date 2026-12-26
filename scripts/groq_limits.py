"""
Groq free-tier model choices and conservative local rate caps.

Verified against Groq's live docs (console.groq.com/docs/models.md,
fetched 2026-11-03) after the originally-chosen Llama models turned out
to require a Developer/Enterprise plan (404 model_not_found on the free
tier). The current self-serve production chat models are the openai/
gpt-oss family. Groq's console is the source of truth for exact current
limits -- the free tier is rate-limited, not billed, as long as no
payment method is attached to the account; the per-token prices shown
on Groq's pricing page only apply after upgrading to the paid Developer
tier, which this system deliberately never does.
"""

# Primary model: higher quality, same published rate-limit tier as the
# fallback. Fallback: faster/cheaper-if-ever-paid, used when the primary
# is rate-limited or fails the quality gate.
DEFAULT_MODEL = "openai/gpt-oss-120b"
FALLBACK_MODEL = "openai/gpt-oss-20b"

# Conservative daily ceilings, local to this system -- deliberately well
# under Groq's free-tier limits (console.groq.com/docs/rate-limits,
# checked 2026-12-05: both gpt-oss models 30 RPM, 1K RPD, 8K TPM,
# 200K TPD; neither is on the deprecation list) so the orchestrator
# self-throttles long before Groq's API would ever return a 429. The
# tightest one is 8K TPM: a single article call (~6K) fits, and a 429
# falls back to FALLBACK_MODEL, which has its own quota. Real usage is
# ~6 requests / ~17K tokens a day (peak).
DAILY_REQUEST_CAP = 20
# Raised 2026-11-28 for research queries + fact-checking (~16K/day in
# practice); still far under Groq's free-tier daily limits.
DAILY_TOKEN_CAP = 45_000
