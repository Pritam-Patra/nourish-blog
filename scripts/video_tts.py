"""
Text-to-speech via edge-tts -- free, no API key, no account (an
open-source wrapper around Microsoft Edge's built-in TTS voices).
Produces narration audio for the video pipeline, plus per-word timings
so captions can follow the voice exactly.
"""

import asyncio
import inspect
import time
from pathlib import Path

import edge_tts

VOICE = "en-US-AvaMultilingualNeural"
# Indian dishes get an Indian English voice: names like "moong dal
# chilla" sound right, and it suits most of the channel's audience.
VOICE_INDIAN = "en-IN-NeerjaExpressiveNeural"
RATE = "+4%"


async def _synthesize(text: str, out_path: Path, voice: str) -> list[tuple[float, float, str]]:
    kwargs = {"rate": RATE}
    # edge-tts 7+ only reports word timings when asked; older versions
    # always did and don't take the argument.
    if "boundary" in inspect.signature(edge_tts.Communicate.__init__).parameters:
        kwargs["boundary"] = "WordBoundary"
    communicate = edge_tts.Communicate(text, voice, **kwargs)
    words = []
    with open(out_path, "wb") as f:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start = chunk["offset"] / 10_000_000
                words.append((start, start + chunk["duration"] / 10_000_000, chunk["text"]))
    return words


def generate_narration(text: str, out_path: Path, voice: str = VOICE) -> list[tuple[float, float, str]]:
    """Writes an mp3 narration file to out_path and returns word timings
    as (start_s, end_s, word); the list may be empty if the service sent
    none. Raises on failure -- caller decides whether to skip the video."""
    # The speech service drops connections now and then; a short retry
    # saves the day's Short instead of skipping it.
    for attempt in range(3):
        try:
            return asyncio.run(_synthesize(text, out_path, voice))
        except Exception as e:
            if attempt == 2:
                raise
            print(f"[tts] attempt {attempt + 1} failed ({type(e).__name__}), retrying")
            time.sleep(5 * (attempt + 1))
