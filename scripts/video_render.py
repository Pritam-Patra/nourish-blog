"""
Renders a vertical Short frame by frame in Python, then has FFmpeg only
encode and mix audio. Replaces the old FFmpeg zoompan slideshow, whose
motion visibly shakes (long-standing FFmpeg bug, trac ticket #4298) and
whose images didn't follow the narration.

What it does:
  - one scene per narration beat, timed to the moment its first word is
    spoken (edge-tts word timings)
  - smooth sub-pixel Ken Burns motion (PIL affine transform, bicubic),
    alternating push-in / pull-out with a slight drift
  - 0.35 s crossfades between scenes
  - word-by-word captions: 1-3 words on screen, the word being spoken
    highlighted
  - hook banner for the opening seconds, small brand mark, end CTA strip
  - audio: music ducked under the voice (sidechain compression) and the
    mix normalised to -14 LUFS, YouTube's playback loudness reference
"""

import math
import re
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

import brand as brand_logo

W, H, FPS = 1080, 1920, 30
ROOT = Path(__file__).resolve().parent.parent
FONT_BOLD = str(ROOT / "products" / "meal-plan" / "fonts" / "Poppins-Bold.ttf")
FONT_SEMI = str(ROOT / "products" / "meal-plan" / "fonts" / "Poppins-SemiBold.ttf")
XFADE = 0.35
ZOOM = 0.09            # total zoom travel per scene
HOOK_SECONDS = 2.6
CTA_SECONDS = 5.0  # long enough to read and act on
HIGHLIGHT = (255, 196, 46)
SAFFRON = (232, 140, 40)
MUSIC_VOLUME = 0.22


_PLAIN = str.maketrans({"‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-",
                        "‘": "'", "’": "'", "“": '"', "”": '"', " ": " ",
                        " ": " ", "…": "..."})


def plain(text: str) -> str:
    """Fancy dashes/quotes/spaces -> plain ASCII the caption font has."""
    return (text or "").translate(_PLAIN)


# ---------------------------------------------------------------- scene art

def prepare_canvas(path: Path) -> Image.Image:
    """A 9:16 canvas, 12% larger than the frame so the camera can move.
    Non-vertical images sit on a blurred, darkened copy of themselves
    instead of being cropped hard or upscaled heavily."""
    cw, ch = int(W * 1.12), int(H * 1.12)
    img = Image.open(path).convert("RGB")
    if img.width / img.height > 0.7:
        bg = _cover(img, cw, ch).filter(ImageFilter.GaussianBlur(45))
        bg = Image.blend(bg, Image.new("RGB", bg.size, (0, 0, 0)), 0.38)
        fg_w = cw
        fg = img.resize((fg_w, round(img.height * fg_w / img.width)), Image.LANCZOS)
        bg.paste(fg, (0, (ch - fg.height) // 2 - int(ch * 0.04)))
        return bg
    return _cover(img, cw, ch)


def _cover(img, w, h):
    s = max(w / img.width, h / img.height)
    img = img.resize((math.ceil(img.width * s), math.ceil(img.height * s)), Image.LANCZOS)
    left, top = (img.width - w) // 2, (img.height - h) // 2
    return img.crop((left, top, left + w, top + h))


def _ease(t):
    return t * t * (3 - 2 * t)


def camera_frame(canvas: Image.Image, t: float, index: int) -> Image.Image:
    """t in [0,1] across the scene. Sub-pixel affine crop of the canvas."""
    e = _ease(min(max(t, 0.0), 1.0))
    push_in = index % 2 == 0
    z = 1 + (ZOOM * e if push_in else ZOOM * (1 - e))        # zoom factor
    cw, ch = canvas.size
    view_w, view_h = cw / (1.12 * z), ch / (1.12 * z)        # source region size
    drift = (e - 0.5) * 0.04 * (1 if index % 3 else -1)
    cx = cw / 2 + drift * cw
    cy = ch / 2 - (e - 0.5) * 0.02 * ch
    x0, y0 = cx - view_w / 2, cy - view_h / 2
    sx, sy = view_w / W, view_h / H
    return canvas.transform((W, H), Image.AFFINE, (sx, 0, x0, 0, sy, y0), resample=Image.BILINEAR)


# ---------------------------------------------------------------- captions

def caption_groups(words, script: str):
    """[(start, end, [(word, w_start, w_end), ...])]: 1-3 words each,
    breaking at punctuation found in the script."""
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
        if len(cur) >= 3 or brk:
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    out = []
    for i, g in enumerate(groups):
        end = groups[i + 1][0][0] if i + 1 < len(groups) else g[-1][1] + 0.4
        out.append((g[0][0], end, [(w[2], w[0], w[1]) for w in g]))
    return out


class CaptionPainter:
    def __init__(self):
        self.font = ImageFont.truetype(FONT_BOLD, 86)

    def draw(self, frame: Image.Image, group, t: float):
        _, _, words = group
        d = ImageDraw.Draw(frame)
        words = [(plain(w), ws, we) for w, ws, we in words]
        text = " ".join(w for w, _, _ in words).upper()
        size = 86
        font = self.font
        while d.textlength(text, font=font) > W - 120 and size > 52:
            size -= 6
            font = ImageFont.truetype(FONT_BOLD, size)
        space = d.textlength(" ", font=font)
        widths = [d.textlength(w.upper(), font=font) for w, _, _ in words]
        x = (W - (sum(widths) + space * (len(words) - 1))) / 2
        y = int(H * 0.66)
        for (w, ws, we), width in zip(words, widths):
            active = ws <= t < max(we, ws + 0.12)
            fill = HIGHLIGHT if active else (255, 255, 255)
            d.text((x, y), w.upper(), font=font, fill=fill, stroke_width=9, stroke_fill=(0, 0, 0), anchor="la")
            x += width + space


# ---------------------------------------------------------------- overlays

def _banner(text: str, font_size: int, y: int, max_lines=3):
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    size = font_size
    while True:
        font = ImageFont.truetype(FONT_BOLD, size)
        words, lines, line = text.split(), [], ""
        for word in words:
            trial = (line + " " + word).strip()
            if d.textlength(trial, font=font) <= W - 170:
                line = trial
            else:
                lines.append(line)
                line = word
        lines.append(line)
        if len(lines) <= max_lines or size <= 54:
            break
        size -= 6
    lh = int(size * 1.2)
    box_h = lh * len(lines) + 60
    d.rounded_rectangle([60, y, W - 60, y + box_h], radius=34, fill=(18, 22, 20, 222))
    d.rectangle([60, y + box_h - 12, W - 60, y + box_h], fill=SAFFRON + (255,))
    yy = y + 28
    for ln in lines:
        d.text((W // 2, yy + lh // 2), ln, font=font, fill="white", anchor="mm")
        yy += lh
    return layer


def _brand():
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    lg = brand_logo.logo(44, white=False)
    if lg is None:  # logo file missing: plain text badge
        f = ImageFont.truetype(FONT_SEMI, 34)
        tw = d.textlength("NOURISH", font=f)
        d.rounded_rectangle([44, 70, 44 + tw + 44, 126], radius=28, fill=(255, 255, 255, 215))
        d.text((66, 98), "NOURISH", font=f, fill=(28, 25, 23), anchor="lm")
        return layer
    d.rounded_rectangle([44, 70, 44 + 12 + lg.width + 22, 126], radius=28, fill=(255, 255, 255, 225))
    layer.alpha_composite(lg, (56, 76))
    return layer


class Overlay:
    """A full-frame RGBA layer cut down to its visible box, pasted onto an
    RGB frame with an (optionally faded) mask -- far cheaper per frame
    than compositing whole 1080x1920 RGBA images."""

    def __init__(self, layer: Image.Image):
        self.box = layer.getbbox() or (0, 0, 1, 1)
        region = layer.crop(self.box)
        self.rgb = region.convert("RGB")
        self.alpha = region.getchannel("A")
        self._cache = {}

    def paste(self, frame: Image.Image, alpha: float = 1.0):
        a = round(min(max(alpha, 0.0), 1.0) * 20) / 20     # 21 cached fade steps
        if a <= 0:
            return
        if a not in self._cache:
            self._cache[a] = self.alpha if a >= 1 else self.alpha.point(lambda v: int(v * a))
        frame.paste(self.rgb, self.box[:2], self._cache[a])


# ---------------------------------------------------------------- render

def render(scenes, words, script: str, narration: Path, out_path: Path, duration: float,
           hook_text: str = "", cta_text: str = "Full recipe: tap our channel name, then the link", music: Path | None = None):
    """scenes: [(image_path, start_seconds)], ordered, first at 0."""
    canvases = [prepare_canvas(p) for p, _ in scenes]
    starts = [s for _, s in scenes] + [duration]
    groups = caption_groups(words, script) if words else []
    painter = CaptionPainter()
    hook = Overlay(_banner(plain(hook_text).upper(), 96, 300)) if hook_text else None
    # Above the Shorts UI (title, channel name and buttons cover the bottom ~20%).
    cta = Overlay(_banner(cta_text, 64, int(H * 0.60), max_lines=2)) if cta_text else None
    brand = Overlay(_brand())

    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-i", str(narration)]
    if music:
        cmd += ["-stream_loop", "-1", "-i", str(music)]
        audio = (f"[1:a]aresample=48000,asplit=2[v1][v2];"
                 f"[2:a]aresample=48000,volume={MUSIC_VOLUME}[m];"
                 f"[m][v1]sidechaincompress=threshold=0.04:ratio=10:attack=15:release=350[duck];"
                 f"[v2][duck]amix=inputs=2:duration=first:normalize=0,"
                 f"loudnorm=I=-14:TP=-1.5:LRA=11[a]")
    else:
        audio = "[1:a]aresample=48000,loudnorm=I=-14:TP=-1.5:LRA=11[a]"
    cmd += ["-filter_complex", audio, "-map", "0:v", "-map", "[a]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart",
            "-t", f"{duration:.3f}", str(out_path)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)

    n_frames = int(math.ceil(duration * FPS))
    gi = 0
    for f in range(n_frames):
        t = f / FPS
        k = max(i for i in range(len(scenes)) if starts[i] <= t)
        seg = max(starts[k + 1] - starts[k], 0.1)
        frame = camera_frame(canvases[k], (t - starts[k]) / seg, k)
        # Crossfade into the next scene.
        if k + 1 < len(scenes) and starts[k + 1] - t < XFADE:
            nxt = camera_frame(canvases[k + 1], 0.0, k + 1)
            frame = Image.blend(frame, nxt, 1 - (starts[k + 1] - t) / XFADE)
        brand.paste(frame)
        if hook is not None and t < HOOK_SECONDS:
            hook.paste(frame, min(1, (HOOK_SECONDS - t) / 0.3, (t + 0.05) / 0.2))
        if cta is not None and t > duration - CTA_SECONDS:
            cta.paste(frame, (t - (duration - CTA_SECONDS)) / 0.3)
        while gi + 1 < len(groups) and groups[gi + 1][0] <= t:
            gi += 1
        if groups and groups[gi][0] <= t < groups[gi][1]:
            painter.draw(frame, groups[gi], t)
        proc.stdin.write(frame.tobytes())
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg encoding failed")


def scene_starts(scene_texts: list[str], words, duration: float) -> list[float]:
    """Start time of each scene = when its first word is spoken (word
    counts mapped proportionally onto the TTS word timings)."""
    if not words:
        total = sum(len(s.split()) for s in scene_texts) or 1
        out, acc = [], 0
        for s in scene_texts:
            out.append(duration * acc / total)
            acc += len(s.split())
        return out
    counts = [len(s.split()) for s in scene_texts]
    total = sum(counts) or 1
    out, acc = [], 0
    for c in counts:
        idx = min(int(round(acc / total * len(words))), len(words) - 1)
        out.append(0.0 if acc == 0 else max(words[idx][0] - 0.15, 0))
        acc += c
    return out
