"""
Assembles a vertical (9:16) short-form video from a still cover image,
a narration audio track, and the narration script text (burned in as
timed captions) -- via FFmpeg. No GPU needed; runs fine on a plain
CPU-only CI runner.

Captions are rendered via a generated SRT file + FFmpeg's "subtitles"
filter, not hand-built chained "drawtext" filters -- drawtext's text
values need multiple layers of manual escaping (: ' \ % and even ,
despite being inside quotes, confirmed by a real "No such filter:
'33.10'" parse error caused by an unescaped comma inside a caption).
SRT is plain text with no such minefield, so arbitrary LLM-generated
prose is safe to drop in directly.

Caption timing is approximate: the script is split into short chunks,
and each chunk is allotted screen time proportional to its share of
the total word count over the narration's actual duration (no forced
word-alignment/ASR -- that's unnecessary complexity for a fixed,
known-in-advance script read by a single consistent TTS voice).
"""

import hashlib
import json
import re
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT = 1080, 1920
MAX_CHUNK_WORDS = 3
ZOOM_IN = "min(1+0.0012*on,1.15)"
ZOOM_OUT = "max(1.15-0.0012*on,1.0)"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MUSIC_DIR = PROJECT_ROOT / "assets" / "music"
HOOK_FONT = PROJECT_ROOT / "products" / "meal-plan" / "fonts" / "Poppins-Bold.ttf"
HOOK_SECONDS = 3.0
ATTRIBUTIONS_PATH = MUSIC_DIR / "attributions.json"

# Narration must stay clearly intelligible -- this is a quiet bed, not
# a mix partner. 0.12 is a starting point; revisit once there's a real
# track to actually listen against.
MUSIC_VOLUME = 0.12


def pick_music(slug: str) -> Path | None:
    """Deterministic pick (same slug always gets the same track, like
    cover_image.py's palette selection) from assets/music/ -- empty or
    missing directory just means no music yet, not an error. A human
    drops tracks there once (see README); nothing else here depends on
    that having happened."""
    if not MUSIC_DIR.is_dir():
        return None
    tracks = sorted(MUSIC_DIR.glob("*.mp3"))
    if not tracks:
        return None
    index = int(hashlib.sha256(slug.encode("utf-8")).hexdigest(), 16) % len(tracks)
    return tracks[index]


def music_attribution(music_path: Path) -> str | None:
    """Looks up the required credit line for a track, if any (e.g. CC
    BY 4.0 tracks require attribution; YouTube Audio Library's
    "Attribution not required" tracks don't -- simply not being listed
    here means no attribution needed, not an oversight)."""
    if not ATTRIBUTIONS_PATH.exists():
        return None
    with open(ATTRIBUTIONS_PATH, "r", encoding="utf-8") as f:
        attributions = json.load(f)
    return attributions.get(music_path.name)


def _probe_duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "quiet", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    )
    return float(out.stdout.strip())


def _chunk_script(script: str) -> list[str]:
    words = script.split()
    chunks = []
    for i in range(0, len(words), MAX_CHUNK_WORDS):
        chunks.append(" ".join(words[i:i + MAX_CHUNK_WORDS]))
    return chunks


def _srt_timestamp(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int(round((seconds - int(seconds)) * 1000))
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _write_srt(script: str, duration: float, out_path: Path) -> None:
    chunks = _chunk_script(script)
    total_words = sum(len(c.split()) for c in chunks)
    lines = []
    t = 0.0
    for i, chunk in enumerate(chunks, start=1):
        share = len(chunk.split()) / total_words
        chunk_duration = duration * share
        start, end = t, t + chunk_duration
        lines.append(str(i))
        lines.append(f"{_srt_timestamp(start)} --> {_srt_timestamp(end)}")
        lines.append(chunk)
        lines.append("")
        t = end
    out_path.write_text("\n".join(lines), encoding="utf-8")


def _write_srt_from_words(words: list[tuple[float, float, str]], script: str, duration: float, out_path: Path) -> None:
    """Captions that follow the voice: 1-3 words per caption, cut early
    at punctuation, each shown from its first word's start until the
    next caption begins."""
    # The voice service drops punctuation from word timings, so find
    # each word in the script to see whether a pause mark follows it.
    breaks, pos = [], 0
    for w in words:
        i = script.find(w[2], pos)
        if i < 0:
            breaks.append(False)
            continue
        pos = i + len(w[2])
        breaks.append(bool(re.match(r"['\"]?[.,!?;:]", script[pos:pos + 2])))
    groups, cur = [], []
    for w, brk in zip(words, breaks):
        cur.append(w)
        if len(cur) >= MAX_CHUNK_WORDS or brk:
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    lines = []
    for i, g in enumerate(groups):
        start = g[0][0]
        end = groups[i + 1][0][0] if i + 1 < len(groups) else max(g[-1][1], duration)
        lines += [str(i + 1), f"{_srt_timestamp(start)} --> {_srt_timestamp(end)}", " ".join(w[2] for w in g), ""]
    out_path.write_text("\n".join(lines), encoding="utf-8")


def make_hook_overlay(text: str, out_path: Path) -> Path:
    """Transparent 9:16 PNG with the hook in a bold banner, shown over
    the first seconds. Rendered with PIL so no FFmpeg text escaping."""
    img = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    size = 104
    while True:
        font = ImageFont.truetype(str(HOOK_FONT), size)
        words, lines, line = text.upper().split(), [], ""
        for word in words:
            trial = (line + " " + word).strip()
            if d.textlength(trial, font=font) <= WIDTH - 160:
                line = trial
            else:
                lines.append(line)
                line = word
        lines.append(line)
        if len(lines) <= 3 or size <= 60:
            break
        size -= 8
    line_h = int(size * 1.18)
    box_h = line_h * len(lines) + 70
    top = 330
    d.rounded_rectangle([50, top, WIDTH - 50, top + box_h], radius=36, fill=(20, 24, 22, 215))
    d.rectangle([50, top + box_h - 14, WIDTH - 50, top + box_h], fill=(232, 140, 40, 255))
    y = top + 30
    for line in lines:
        d.text((WIDTH // 2, y + line_h // 2), line, font=font, fill="white", anchor="mm")
        y += line_h
    img.save(out_path)
    return out_path


def assemble_video(image_paths: list[Path], narration_path: Path, script: str, out_path: Path,
                   music_path: Path | None = None, words: list | None = None, hook_text: str = "") -> None:
    """image_paths are shown in sequence as hard cuts, one slideshow
    segment each, for even shares of the total duration -- faceless
    short-form genre convention is a new visual every ~5-8s, not one
    static image for the whole clip (confirmed via industry research,
    not guessed).

    Raises subprocess.CalledProcessError on FFmpeg failure -- caller
    decides whether to skip this run's video rather than publish a
    broken one."""
    duration = _probe_duration(narration_path)
    n = len(image_paths)
    seg_duration = duration / n
    seg_frames = int(seg_duration * 25)  # 25fps zoompan frame count

    srt_path = out_path.with_suffix(".srt")
    if words:
        _write_srt_from_words(words, script, duration, srt_path)
    else:
        _write_srt(script, duration, srt_path)

    style = "FontName=DejaVu Sans,FontSize=16,Bold=1,PrimaryColour=&H0000FFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=3,Shadow=0,Alignment=2,MarginV=75"

    inputs = []
    segment_filters = []
    for i, image_path in enumerate(image_paths):
        # One frame per image, deliberately not looped: zoompan emits d
        # frames for EVERY input frame, so a looped input made the first
        # image alone outlast the whole video and no later image ever
        # appeared.
        inputs += ["-i", str(image_path.resolve())]
        segment_filters.append(
            f"[{i}:v]scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={WIDTH}:{HEIGHT},"
            # Alternate slow zoom-in and zoom-out so cuts feel varied.
            f"zoompan=z='{ZOOM_IN if i % 2 == 0 else ZOOM_OUT}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":d={seg_frames}:s={WIDTH}x{HEIGHT}:fps=25,"
            f"setsar=1[v{i}]"
        )
    concat_inputs = "".join(f"[v{i}]" for i in range(n))
    # subtitles= takes its filename as a plain filter-option value -- a
    # Windows path's drive-letter colon (C:/...) would hit the same
    # escaping problem drawtext's text values did, so run with cwd set
    # to the srt's own directory and pass just the bare filename.
    filter_complex = (
        ";".join(segment_filters)
        + f";{concat_inputs}concat=n={n}:v=1:a=0[slideshow]"
        + f";[slideshow]subtitles={srt_path.name}:force_style='{style}'[captioned]"
    )
    narration_idx = n
    if hook_text:
        hook_png = make_hook_overlay(hook_text, out_path.with_name(out_path.stem + "-hook.png"))
        inputs += ["-i", str(hook_png.resolve())]
        filter_complex += f";[captioned][{n}:v]overlay=0:0:enable='lt(t,{HOOK_SECONDS})'[outv]"
        narration_idx = n + 1
    else:
        filter_complex += ";[captioned]null[outv]"
    inputs += ["-i", str(narration_path.resolve())]
    audio_map = ["-map", f"{narration_idx}:a"]
    if music_path:
        # -stream_loop -1 loops the track indefinitely at the demuxer
        # level (simpler than an aloop filter) -- the global -t below
        # truncates it to the narration's actual length regardless of
        # how long the loop runs.
        music_idx = narration_idx + 1
        inputs += ["-stream_loop", "-1", "-i", str(music_path.resolve())]
        filter_complex += (
            f";[{music_idx}:a]volume={MUSIC_VOLUME}[music]"
            f";[{narration_idx}:a][music]amix=inputs=2:duration=first:dropout_transition=0[outa]"
        )
        audio_map = ["-map", "[outa]"]

    cmd = [
        "ffmpeg", "-y",
        *inputs,
        "-filter_complex", filter_complex,
        "-map", "[outv]", *audio_map,
        "-t", f"{duration:.2f}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest",
        out_path.resolve().name,
    ]
    subprocess.run(cmd, capture_output=True, text=True, check=True, cwd=srt_path.parent)
