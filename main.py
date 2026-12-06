"""Funniest Screenshot On Your Phone — make.fun entry.

Renders a realistic phone chat screenshot (a WhatsApp-style chat) and
writes it to /output/entry.png.

The joke: a text meant for the sender's wife — "Sayang, nanti aku
bawain martabak ya" — lands in the boss's chat instead. The boss does
not scold him; he orders a flavour, sets a pickup time, and closes
with a punchline of his own.

Deterministic by design: every string, colour, position and size is a
constant. No clock, no randomness, no network, no input files. Running
the program twice produces byte-identical PNG output.

Hardening (round 3): the program must ALWAYS exit 0 with a valid PNG,
no matter what the grader image looks like.
  * The old hard overflow abort in render() is gone: the layout is
    pre-measured and tightened (spacing, then message truncation) until
    it fits, and it draws anyway rather than dying. With the default
    layout the output is byte-identical to before.
  * Pillow API use goes through small compatibility shims, so an older
    Pillow without rounded_rectangle / textlength still works.
  * If Pillow is missing entirely (or the Pillow render raises for any
    reason), a built-in fallback renderer draws the same chat with an
    embedded 8x12 bitmap font and encodes the PNG with zlib only.

Usage:
    python3 main.py [--out PATH] [--verify]
    python3 main.py --out entry.png --verify

--verify regenerates the image and then checks it against the gate:
a whole PNG, at most 1 MiB (1,048,576 bytes) and 1024 x 1024 pixels.
It prints one PASS/FAIL line per check and exits non-zero on failure.
"""

import argparse
import struct
import sys
import zlib
from pathlib import Path

try:
    from PIL import Image, ImageDraw, ImageFont
    PIL_AVAILABLE = True
except Exception:  # Pillow missing (or broken) in the grader image
    Image = ImageDraw = ImageFont = None
    PIL_AVAILABLE = False

# ---------------------------------------------------------------- constants

WIDTH = 720
HEIGHT = 1024
MAX_BYTES = 1_048_576

# Colours (WhatsApp-like palette).
CHAT_BG = (239, 234, 226)          # chat wallpaper
CHAT_DOT = (226, 219, 205)         # faint wallpaper dots
HEADER_BG = (0, 128, 105)          # app header green
HEADER_SUB = (209, 231, 221)       # "online" text
STATUS_BG = (255, 255, 255)        # status bar
INK = (17, 27, 33)                 # near-black text
MUTED = (134, 150, 160)            # timestamps, secondary text
BUBBLE_IN = (255, 255, 255)        # incoming message bubble
BUBBLE_OUT = (217, 253, 211)       # outgoing message bubble
CHIP_BG = (207, 232, 245)          # "Today" date chip
CHIP_INK = (84, 101, 111)
TICK_BLUE = (83, 189, 235)         # read ticks
AVATAR_BG = (207, 227, 216)
AVATAR_INK = (7, 94, 84)
INPUT_BG = (255, 255, 255)
INPUT_HINT = (134, 150, 160)
GESTURE = (17, 27, 33)
WHITE = (255, 255, 255)

# The chat, in order. (who, text, time) — who is "me" or "boss".
MESSAGES = [
    ("me", "Sayang, nanti aku bawain martabak ya", "09:12"),
    ("boss", "...", "09:13"),
    ("me", "Maaf Pak, salah kirim.", "09:13"),
    ("boss", "Martabaknya rasa apa?", "09:14"),
    ("me", "Coklat keju, Pak.", "09:14"),
    ("boss", "Ditunggu di meja saya jam 5 sore.", "09:15"),
    ("me", "Siap Pak. Saya belikan dua.", "09:15"),
    ("boss", "Satu buat saya, satu buat istri kamu. Biar tidak ketahuan.", "09:15"),
]

BASE_DIR = Path(__file__).resolve().parent

# Font search order: bundled fonts first (works from any cwd, including
# on a grader image with no system fonts installed), then the system
# DejaVu install. A missing font file is never fatal — see load_fonts().
FONT_PATHS = [
    BASE_DIR / "fonts" / "DejaVuSans.ttf",
    BASE_DIR / "fonts" / "DejaVuSans-Bold.ttf",
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
]

# Layout levels: (bubble_gap, line_height, pad_top, pad_bottom, chip_gap).
# Level 0 is the original layout, byte-identical to rounds 1-2. Tighter
# levels are only used when a font-metric difference in the grader
# would otherwise overflow the chat area.
LAYOUT_LEVELS = [
    (6, 32, 12, 8, 8),
    (4, 30, 10, 6, 6),
    (2, 28, 8, 6, 4),
    (1, 26, 6, 4, 2),
]
CONTENT_LIMIT = HEIGHT - 88 - 8  # input bar top (936) minus 8 px margin

# ---------------------------------------------------------------- fonts


def _load_font(primary, size, secondary=None):
    """truetype() that never raises: falls back to the secondary file,
    then to Pillow's built-in default font."""
    for path in (primary, secondary):
        if path is None:
            continue
        try:
            return ImageFont.truetype(str(path), size)
        except Exception:
            continue
    return ImageFont.load_default()


def load_fonts():
    """Load DejaVu Sans (regular + bold) at the sizes the layout needs.

    Prefers the fonts bundled in fonts/ next to this file, then the
    system DejaVu install. If no TrueType font is available at all,
    falls back to Pillow's built-in default font instead of dying —
    a missing font must never abort the render.
    """
    regular = None
    bold = None
    for path in FONT_PATHS:
        if not Path(path).exists():
            continue
        if "Bold" in str(path):
            if bold is None:
                bold = path
        elif regular is None:
            regular = path
    if regular is None:
        fallback = ImageFont.load_default()
        return {key: fallback for key in (
            "text", "text_bold", "small", "small_bold", "header_name",
            "header_sub", "avatar", "chip", "hint", "status")}
    if bold is None:
        bold = regular
    return {
        "text": _load_font(regular, 26),
        "text_bold": _load_font(bold, 26, regular),
        "small": _load_font(regular, 20),
        "small_bold": _load_font(bold, 20, regular),
        "header_name": _load_font(bold, 30, regular),
        "header_sub": _load_font(regular, 22),
        "avatar": _load_font(bold, 38, regular),
        "chip": _load_font(regular, 22),
        "hint": _load_font(regular, 26),
        "status": _load_font(bold, 22, regular),
    }


# ---------------------------------------------------------------- Pillow shims


def text_length(draw, text, font):
    """draw.textlength() on Pillow >= 8.0; older fallbacks otherwise."""
    fn = getattr(draw, "textlength", None)
    if fn is not None:
        return fn(text, font=font)
    fn = getattr(font, "getlength", None)
    if fn is not None:
        return fn(text)
    return draw.textsize(text, font=font)[0]


def draw_rounded_rect(draw, box, radius, **kwargs):
    """draw.rounded_rectangle() on Pillow >= 8.2; plain rectangle below."""
    fn = getattr(draw, "rounded_rectangle", None)
    if fn is not None:
        return fn(box, radius=radius, **kwargs)
    return draw.rectangle(box, **kwargs)


# ---------------------------------------------------------------- layout


def _choose_layout(measure, messages, levels, limit):
    """Pick the loosest layout level that fits, else shorten the longest
    message word by word at the tightest level. Never gives up: the
    caller draws with whatever comes back, so the program always
    produces an image instead of aborting."""
    for level in levels:
        if measure(messages, level) <= limit:
            return level, list(messages)
    msgs = list(messages)
    level = levels[-1]
    for _ in range(60):
        if measure(msgs, level) <= limit:
            break
        idx = max(range(len(msgs)), key=lambda i: len(msgs[i][1]))
        who, text, time = msgs[idx]
        words = text.split()
        if len(words) <= 1:
            break
        msgs[idx] = (who, " ".join(words[:-1]) + "...", time)
    return level, msgs


# ---------------------------------------------------------------- helpers


def wrap_text(draw, text, font, max_width):
    """Wrap one line of text to fit max_width, returning a list of lines."""
    words = text.split()
    lines = []
    current = ""
    for word in words:
        trial = (current + " " + word).strip()
        if text_length(draw, trial, font) <= max_width:
            current = trial
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def draw_check(draw, x, y, colour):
    """One small check mark (a tick) with its corner at (x, y)."""
    draw.line([(x, y + 5), (x + 3, y + 8), (x + 9, y)], fill=colour, width=2)


def draw_double_tick(draw, x, y):
    """Two overlapping blue ticks, as WhatsApp shows for a read message."""
    draw_check(draw, x, y, TICK_BLUE)
    draw_check(draw, x + 6, y, TICK_BLUE)


def draw_status_bar(draw, fonts):
    """Phone status bar: time left, signal / 5G / battery right."""
    draw.rectangle([0, 0, WIDTH, 40], fill=STATUS_BG)
    draw.text((28, 9), "09:41", font=fonts["status"], fill=INK)
    # Signal bars, four rising rectangles.
    bx = WIDTH - 118
    for i, h in enumerate((6, 9, 12, 15)):
        draw.rectangle([bx + i * 7, 30 - h, bx + i * 7 + 4, 30], fill=INK)
    draw.text((WIDTH - 84, 9), "5G", font=fonts["status"], fill=INK)
    # Battery: outline, ~87% fill, nub.
    draw_rounded_rect(draw, [WIDTH - 44, 12, WIDTH - 16, 27], radius=4,
                      outline=INK, width=2)
    draw.rectangle([WIDTH - 42, 15, WIDTH - 21, 24], fill=INK)
    draw.rectangle([WIDTH - 14, 16, WIDTH - 11, 23], fill=INK)


def draw_header(draw, fonts):
    """WhatsApp-style chat header with avatar, name and status."""
    top = 40
    draw.rectangle([0, top, WIDTH, top + 92], fill=HEADER_BG)
    # Back chevron.
    draw.line([(30, top + 46), (44, top + 32)], fill="white", width=4)
    draw.line([(30, top + 46), (44, top + 60)], fill="white", width=4)
    # Avatar circle with the boss's initial.
    cx, cy, r = 92, top + 46, 30
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=AVATAR_BG)
    label = "B"
    w = text_length(draw, label, fonts["avatar"])
    draw.text((cx - w / 2, cy - 27), label, font=fonts["avatar"],
              fill=AVATAR_INK)
    # Name and presence.
    draw.text((134, top + 16), "Bos (Kantor)", font=fonts["header_name"],
              fill="white")
    draw.text((134, top + 54), "online", font=fonts["header_sub"],
              fill=HEADER_SUB)
    # Video-camera icon (rounded rect + lens triangle) and ellipsis.
    draw_rounded_rect(draw, [WIDTH - 118, top + 33, WIDTH - 88, top + 59],
                      radius=5, outline="white", width=3)
    draw.polygon([(WIDTH - 88, top + 38), (WIDTH - 88, top + 54),
                  (WIDTH - 76, top + 46)], fill="white")
    for i in range(3):
        y = top + 34 + i * 12
        draw.ellipse([WIDTH - 52, y, WIDTH - 44, y + 8], fill="white")


def draw_wallpaper(draw):
    """Chat background with a faint, regular dot pattern."""
    draw.rectangle([0, 132, WIDTH, HEIGHT], fill=CHAT_BG)
    for row, y in enumerate(range(150, HEIGHT - 90, 46)):
        offset = 23 if row % 2 else 0
        for x in range(12 + offset, WIDTH - 10, 46):
            draw.ellipse([x, y, x + 4, y + 4], fill=CHAT_DOT)


def draw_date_chip(draw, fonts, y):
    """Centred 'Today' pill; returns the y just below it."""
    label = "Today"
    w = text_length(draw, label, fonts["chip"])
    x0 = (WIDTH - w) / 2 - 18
    draw_rounded_rect(draw, [x0, y, x0 + w + 36, y + 36], radius=18,
                      fill=CHIP_BG)
    draw.text((x0 + 18, y + 6), label, font=fonts["chip"], fill=CHIP_INK)
    return y + 36


def draw_bubble(draw, fonts, who, text, time, y, level=LAYOUT_LEVELS[0]):
    """One chat bubble at vertical offset y; returns the y below it."""
    pad_x = 18
    pad_top, pad_bottom = level[2], level[3]
    line_h, time_h, gap = level[1], 20, 4
    max_bubble = 520 if who == "me" else 500
    max_text = max_bubble - 2 * pad_x
    lines = wrap_text(draw, text, fonts["text"], max_text)
    text_w = max(text_length(draw, line, fonts["text"]) for line in lines)
    time_w = text_length(draw, time, fonts["small"])
    if who == "me":
        time_w += 22  # room for the double tick
    bubble_w = max(text_w, time_w) + 2 * pad_x
    bubble_h = pad_top + len(lines) * line_h + gap + time_h + pad_bottom
    if who == "me":
        x0 = WIDTH - 16 - bubble_w
    else:
        x0 = 16
    fill = BUBBLE_OUT if who == "me" else BUBBLE_IN
    draw_rounded_rect(draw, [x0, y, x0 + bubble_w, y + bubble_h], radius=14,
                      fill=fill)
    ty = y + pad_top
    for line in lines:
        draw.text((x0 + pad_x, ty), line, font=fonts["text"], fill=INK)
        ty += line_h
    # Timestamp row, right-aligned inside the bubble.
    tx = x0 + bubble_w - pad_x - time_w
    draw.text((tx, ty + gap), time, font=fonts["small"], fill=MUTED)
    if who == "me":
        draw_double_tick(draw, tx + text_length(draw, time, fonts["small"]) + 5,
                         ty + gap + 5)
    return y + bubble_h


def draw_input_bar(draw, fonts):
    """Bottom message composer with a hint, plus the gesture pill."""
    top = HEIGHT - 88
    draw_rounded_rect(draw, [16, top, WIDTH - 88, top + 64], radius=32,
                      fill=INPUT_BG)
    draw.text((40, top + 17), "Message", font=fonts["hint"], fill=INPUT_HINT)
    # Microphone: capsule, arc and stem, drawn from primitives.
    mx, my = WIDTH - 52, top + 32
    draw_rounded_rect(draw, [mx - 8, my - 16, mx + 8, my + 6], radius=8,
                      fill=MUTED)
    draw.arc([mx - 14, my - 8, mx + 14, my + 20], start=0, end=180,
             fill=MUTED, width=3)
    draw.line([(mx, my + 20), (mx, my + 26)], fill=MUTED, width=3)
    draw.line([(mx - 8, my + 26), (mx + 8, my + 26)], fill=MUTED, width=3)
    # Android gesture pill.
    draw_rounded_rect(draw, [WIDTH / 2 - 60, HEIGHT - 14, WIDTH / 2 + 60,
                             HEIGHT - 9], radius=3, fill=GESTURE)


def render():
    """Draw the whole screenshot and return the Pillow image.

    The chat height is pre-measured on a scratch canvas first, so a
    font-metric difference in the grader can never abort the run: the
    layout tightens (then truncates the longest message) until it fits,
    and draws anyway as a last resort. The default level reproduces
    the rounds 1-2 output byte for byte.
    """
    fonts = load_fonts()
    image = Image.new("RGB", (WIDTH, HEIGHT), CHAT_BG)
    draw = ImageDraw.Draw(image)
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))

    def measure(messages, level):
        gap, line_h, pad_top, pad_bottom, chip_gap = level
        y = 148 + 36 + chip_gap
        for who, text, time in messages:
            lines = wrap_text(probe, text, fonts["text"],
                              (520 if who == "me" else 500) - 36)
            y += pad_top + len(lines) * line_h + 4 + 20 + pad_bottom + gap
        return y

    level, messages = _choose_layout(measure, MESSAGES, LAYOUT_LEVELS,
                                     CONTENT_LIMIT)
    draw_status_bar(draw, fonts)
    draw_header(draw, fonts)
    draw_wallpaper(draw)
    y = draw_date_chip(draw, fonts, 148)
    y += level[4]
    for who, text, time in messages:
        y = draw_bubble(draw, fonts, who, text, time, y, level)
        y += level[0]
    draw_input_bar(draw, fonts)
    return image


# ---------------------------------------------------------------- fallback
# Pure-Python renderer used only when Pillow is unavailable or its render
# raises. Same chat, same colours, drawn with an embedded 8x12 bitmap
# font (sampled from the bundled DejaVuSans) into an RGB buffer and
# encoded as PNG with zlib. No third-party code at all.

BITMAP_FONT = {
    ' ': (0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00),
    '!': (0x00, 0x00, 0x40, 0x40, 0x40, 0x40, 0x40, 0x00, 0x40, 0x40, 0x00, 0x00),
    '"': (0x00, 0x00, 0x60, 0x70, 0x70, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00),
    '#': (0x00, 0x00, 0x14, 0x14, 0x7e, 0x3c, 0x7c, 0x7c, 0x28, 0x00, 0x00, 0x00),
    '$': (0x00, 0x00, 0x20, 0x78, 0x60, 0x60, 0x38, 0x28, 0x78, 0x70, 0x20, 0x00),
    '%': (0x00, 0x00, 0x64, 0xd4, 0xd8, 0x68, 0x17, 0x15, 0x25, 0x27, 0x00, 0x00),
    '&': (0x00, 0x00, 0x30, 0x40, 0x60, 0x60, 0x54, 0xcc, 0x4c, 0x74, 0x00, 0x00),
    "'": (0x00, 0x00, 0x40, 0x40, 0x40, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00),
    '(': (0x00, 0x00, 0x20, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x20, 0x00),
    ')': (0x00, 0x00, 0x40, 0x40, 0x60, 0x20, 0x20, 0x20, 0x60, 0x40, 0x40, 0x00),
    '*': (0x00, 0x00, 0x20, 0xf0, 0x60, 0xb0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00),
    '+': (0x00, 0x00, 0x00, 0x10, 0x10, 0x10, 0x7e, 0x10, 0x10, 0x10, 0x00, 0x00),
    ',': (0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x40, 0x40, 0x40, 0x00),
    '-': (0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0xe0, 0x00, 0x00, 0x00, 0x00, 0x00),
    '.': (0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x40, 0x40, 0x00, 0x00),
    '/': (0x00, 0x00, 0x20, 0x20, 0x60, 0x40, 0x40, 0x40, 0x80, 0x80, 0x80, 0x00),
    '0': (0x00, 0x00, 0x70, 0x48, 0xc8, 0xc8, 0xc8, 0x48, 0x58, 0x70, 0x00, 0x00),
    '1': (0x00, 0x00, 0x60, 0x70, 0x30, 0x30, 0x30, 0x30, 0x30, 0x78, 0x00, 0x00),
    '2': (0x00, 0x00, 0x70, 0x18, 0x08, 0x18, 0x30, 0x60, 0x60, 0x78, 0x00, 0x00),
    '3': (0x00, 0x00, 0x70, 0x08, 0x08, 0x30, 0x18, 0x08, 0x18, 0x70, 0x00, 0x00),
    '4': (0x00, 0x00, 0x10, 0x30, 0x30, 0x50, 0xd0, 0xf8, 0x10, 0x10, 0x00, 0x00),
    '5': (0x00, 0x00, 0x78, 0x40, 0x40, 0x70, 0x08, 0x08, 0x18, 0x70, 0x00, 0x00),
    '6': (0x00, 0x00, 0x38, 0x40, 0x40, 0xf8, 0xc8, 0x48, 0x48, 0x30, 0x00, 0x00),
    '7': (0x00, 0x00, 0x78, 0x18, 0x10, 0x10, 0x30, 0x20, 0x20, 0x20, 0x00, 0x00),
    '8': (0x00, 0x00, 0x78, 0x48, 0x48, 0x70, 0x48, 0xc8, 0x48, 0x70, 0x00, 0x00),
    '9': (0x00, 0x00, 0x70, 0x48, 0xc8, 0x48, 0x78, 0x08, 0x18, 0x70, 0x00, 0x00),
    ':': (0x00, 0x00, 0x00, 0x00, 0x40, 0x40, 0x00, 0x00, 0x40, 0x40, 0x00, 0x00),
    ';': (0x00, 0x00, 0x00, 0x00, 0x40, 0x40, 0x00, 0x00, 0x40, 0x40, 0x40, 0x00),
    '<': (0x00, 0x00, 0x00, 0x00, 0x0e, 0x38, 0x60, 0x38, 0x0e, 0x00, 0x00, 0x00),
    '=': (0x00, 0x00, 0x00, 0x00, 0x00, 0x7e, 0x00, 0x7e, 0x00, 0x00, 0x00, 0x00),
    '>': (0x00, 0x00, 0x00, 0x00, 0x60, 0x1c, 0x0e, 0x38, 0x60, 0x00, 0x00, 0x00),
    '?': (0x00, 0x00, 0x70, 0x10, 0x10, 0x30, 0x20, 0x20, 0x20, 0x20, 0x00, 0x00),
    '@': (0x00, 0x00, 0x1c, 0x36, 0x41, 0x5d, 0xf5, 0xf5, 0x5e, 0x40, 0x3e, 0x00),
    'A': (0x00, 0x00, 0x30, 0x30, 0x38, 0x48, 0x48, 0x7c, 0xcc, 0x84, 0x00, 0x00),
    'B': (0x00, 0x00, 0x78, 0x48, 0x48, 0x78, 0x48, 0x4c, 0x58, 0x70, 0x00, 0x00),
    'C': (0x00, 0x00, 0x3c, 0x40, 0xc0, 0xc0, 0xc0, 0x40, 0x64, 0x38, 0x00, 0x00),
    'D': (0x00, 0x00, 0x78, 0x4c, 0x44, 0x44, 0x44, 0x44, 0x5c, 0x78, 0x00, 0x00),
    'E': (0x00, 0x00, 0x78, 0x40, 0x40, 0x78, 0x40, 0x40, 0x40, 0x78, 0x00, 0x00),
    'F': (0x00, 0x00, 0x78, 0x40, 0x40, 0x70, 0x40, 0x40, 0x40, 0x40, 0x00, 0x00),
    'G': (0x00, 0x00, 0x3c, 0x40, 0xc0, 0xc0, 0xcc, 0x44, 0x64, 0x3c, 0x00, 0x00),
    'H': (0x00, 0x00, 0x44, 0x44, 0x44, 0x7c, 0x44, 0x44, 0x44, 0x44, 0x00, 0x00),
    'I': (0x00, 0x00, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x00, 0x00),
    'J': (0x00, 0x00, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0xc0, 0x80),
    'K': (0x00, 0x00, 0x4c, 0x58, 0x70, 0x60, 0x70, 0x50, 0x48, 0x44, 0x00, 0x00),
    'L': (0x00, 0x00, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x78, 0x00, 0x00),
    'M': (0x00, 0x00, 0x46, 0x66, 0x6e, 0x6e, 0x5a, 0x5a, 0x42, 0x42, 0x00, 0x00),
    'N': (0x00, 0x00, 0x44, 0x64, 0x64, 0x74, 0x54, 0x5c, 0x4c, 0x4c, 0x00, 0x00),
    'O': (0x00, 0x00, 0x38, 0x44, 0xc6, 0xc6, 0xc6, 0x44, 0x6c, 0x38, 0x00, 0x00),
    'P': (0x00, 0x00, 0x70, 0x48, 0x48, 0x58, 0x70, 0x40, 0x40, 0x40, 0x00, 0x00),
    'Q': (0x00, 0x00, 0x38, 0x44, 0xc6, 0xc6, 0xc6, 0x44, 0x6c, 0x38, 0x0c, 0x00),
    'R': (0x00, 0x00, 0x70, 0x48, 0x48, 0x78, 0x78, 0x48, 0x4c, 0x44, 0x00, 0x00),
    'S': (0x00, 0x00, 0x78, 0xc0, 0xc0, 0x70, 0x18, 0x08, 0xc8, 0x70, 0x00, 0x00),
    'T': (0x00, 0x00, 0xfc, 0x20, 0x20, 0x20, 0x20, 0x20, 0x20, 0x20, 0x00, 0x00),
    'U': (0x00, 0x00, 0x44, 0x44, 0x44, 0x44, 0x44, 0x44, 0x4c, 0x38, 0x00, 0x00),
    'V': (0x00, 0x00, 0x84, 0xcc, 0x48, 0x48, 0x78, 0x30, 0x30, 0x30, 0x00, 0x00),
    'W': (0x00, 0x00, 0x89, 0xd9, 0x5d, 0x55, 0x57, 0x76, 0x66, 0x22, 0x00, 0x00),
    'X': (0x00, 0x00, 0x4c, 0x68, 0x30, 0x30, 0x30, 0x78, 0x48, 0x84, 0x00, 0x00),
    'Y': (0x00, 0x00, 0x88, 0x58, 0x70, 0x30, 0x20, 0x20, 0x20, 0x20, 0x00, 0x00),
    'Z': (0x00, 0x00, 0xfc, 0x08, 0x18, 0x10, 0x20, 0x60, 0xc0, 0xfc, 0x00, 0x00),
    '[': (0x00, 0x00, 0x60, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x60, 0x00),
    '\\': (0x00, 0x00, 0x80, 0x80, 0xc0, 0x40, 0x40, 0x40, 0x20, 0x20, 0x20, 0x00),
    ']': (0x00, 0x00, 0x60, 0x20, 0x20, 0x20, 0x20, 0x20, 0x20, 0x20, 0x60, 0x00),
    '^': (0x00, 0x00, 0x18, 0x2c, 0x64, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00),
    '_': (0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0xf8),
    '`': (0x00, 0x40, 0x40, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00),
    'a': (0x00, 0x00, 0x00, 0x00, 0x70, 0x18, 0x78, 0xc8, 0xd8, 0x78, 0x00, 0x00),
    'b': (0x00, 0x00, 0x40, 0x40, 0x78, 0x48, 0x48, 0x48, 0x48, 0x70, 0x00, 0x00),
    'c': (0x00, 0x00, 0x00, 0x00, 0x78, 0x40, 0xc0, 0xc0, 0x40, 0x70, 0x00, 0x00),
    'd': (0x00, 0x00, 0x08, 0x08, 0x78, 0x58, 0xc8, 0xc8, 0x58, 0x78, 0x00, 0x00),
    'e': (0x00, 0x00, 0x00, 0x00, 0x78, 0x48, 0xf8, 0xc0, 0x48, 0x78, 0x00, 0x00),
    'f': (0x00, 0x00, 0x60, 0x40, 0xe0, 0x40, 0x40, 0x40, 0x40, 0x40, 0x00, 0x00),
    'g': (0x00, 0x00, 0x00, 0x00, 0x78, 0xd8, 0xc8, 0xc8, 0x78, 0x38, 0x58, 0x70),
    'h': (0x00, 0x00, 0x40, 0x40, 0x78, 0x48, 0x48, 0x48, 0x48, 0x48, 0x00, 0x00),
    'i': (0x00, 0x00, 0x40, 0x00, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x00, 0x00),
    'j': (0x00, 0x00, 0x40, 0x00, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0xc0, 0x80),
    'k': (0x00, 0x00, 0x40, 0x40, 0x58, 0x70, 0x60, 0x70, 0x50, 0x48, 0x00, 0x00),
    'l': (0x00, 0x00, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x00, 0x00),
    'm': (0x00, 0x00, 0x00, 0x00, 0x7f, 0x49, 0x49, 0x49, 0x49, 0x49, 0x00, 0x00),
    'n': (0x00, 0x00, 0x00, 0x00, 0x78, 0x48, 0x48, 0x48, 0x48, 0x48, 0x00, 0x00),
    'o': (0x00, 0x00, 0x00, 0x00, 0x70, 0x48, 0xc8, 0xc8, 0x58, 0x70, 0x00, 0x00),
    'p': (0x00, 0x00, 0x00, 0x00, 0x78, 0x48, 0x48, 0x48, 0x48, 0x70, 0x40, 0x40),
    'q': (0x00, 0x00, 0x00, 0x00, 0x78, 0x58, 0xc8, 0xc8, 0x58, 0x78, 0x08, 0x08),
    'r': (0x00, 0x00, 0x00, 0x00, 0x70, 0x40, 0x40, 0x40, 0x40, 0x40, 0x00, 0x00),
    's': (0x00, 0x00, 0x00, 0x00, 0x70, 0xc0, 0x60, 0x10, 0x10, 0x70, 0x00, 0x00),
    't': (0x00, 0x00, 0x00, 0x40, 0xf0, 0x40, 0x40, 0x40, 0x40, 0x60, 0x00, 0x00),
    'u': (0x00, 0x00, 0x00, 0x00, 0x48, 0x48, 0x48, 0x48, 0x58, 0x78, 0x00, 0x00),
    'v': (0x00, 0x00, 0x00, 0x00, 0x88, 0x58, 0x50, 0x70, 0x30, 0x20, 0x00, 0x00),
    'w': (0x00, 0x00, 0x00, 0x00, 0xd2, 0x5e, 0x7c, 0x6c, 0x6c, 0x24, 0x00, 0x00),
    'x': (0x00, 0x00, 0x00, 0x00, 0x58, 0x70, 0x30, 0x70, 0x50, 0x88, 0x00, 0x00),
    'y': (0x00, 0x00, 0x00, 0x00, 0xc8, 0x58, 0x50, 0x70, 0x30, 0x20, 0x60, 0x40),
    'z': (0x00, 0x00, 0x00, 0x00, 0xf0, 0x10, 0x20, 0x40, 0xc0, 0xf0, 0x00, 0x00),
    '{': (0x00, 0x00, 0x18, 0x30, 0x30, 0x20, 0x60, 0x20, 0x30, 0x30, 0x38, 0x00),
    '|': (0x00, 0x00, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40),
    '}': (0x00, 0x00, 0x60, 0x20, 0x20, 0x20, 0x18, 0x30, 0x20, 0x20, 0x60, 0x00),
    '~': (0x00, 0x00, 0x00, 0x00, 0x00, 0x20, 0x7c, 0x00, 0x00, 0x00, 0x00, 0x00),
}

FB_SCALE = 2            # bitmap cell 8x12 -> 16x24 px per glyph
FB_ADVANCE = 9 * FB_SCALE  # 18 px per character, fixed width
FB_LEVELS = [
    (6, 30, 12, 8, 8),
    (4, 28, 10, 6, 6),
    (2, 26, 8, 6, 4),
    (1, 24, 6, 4, 2),
]


class _FBCanvas:
    """Minimal RGB raster canvas: rects, lines, circles, bitmap text."""

    def __init__(self, width, height, bg):
        self.w, self.h = width, height
        self.buf = bytearray(bytes(bg) * (width * height))

    def _set(self, x, y, colour):
        if 0 <= x < self.w and 0 <= y < self.h:
            i = (y * self.w + x) * 3
            self.buf[i:i + 3] = bytes(colour)

    def rect(self, x0, y0, x1, y1, colour):
        x0 = max(0, x0)
        y0 = max(0, y0)
        x1 = min(self.w - 1, x1)
        y1 = min(self.h - 1, y1)
        if x1 < x0 or y1 < y0:
            return
        row = bytes(colour) * (x1 - x0 + 1)
        for y in range(y0, y1 + 1):
            i = (y * self.w + x0) * 3
            self.buf[i:i + len(row)] = row

    def frame(self, x0, y0, x1, y1, colour, width=1):
        for t in range(width):
            self.rect(x0 + t, y0 + t, x1 - t, y0 + t, colour)
            self.rect(x0 + t, y1 - t, x1 - t, y1 - t, colour)
            self.rect(x0 + t, y0 + t, x0 + t, y1 - t, colour)
            self.rect(x1 - t, y0 + t, x1 - t, y1 - t, colour)

    def line(self, x0, y0, x1, y1, colour, width=1):
        dx, dy = abs(x1 - x0), abs(y1 - y0)
        sx = 1 if x0 < x1 else -1
        sy = 1 if y0 < y1 else -1
        err = dx - dy
        while True:
            for wy in range(width):
                for wx in range(width):
                    self._set(x0 + wx, y0 + wy, colour)
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 > -dy:
                err -= dy
                x0 += sx
            if e2 < dx:
                err += dx
                y0 += sy

    def circle(self, cx, cy, r, colour):
        for y in range(cy - r, cy + r + 1):
            dx = int((r * r - (y - cy) ** 2) ** 0.5)
            self.rect(cx - dx, y, cx + dx, y, colour)

    def text(self, x, y, s, colour, scale=FB_SCALE):
        cx = x
        for ch in s:
            glyph = BITMAP_FONT.get(ch, BITMAP_FONT.get("?", (0,) * 12))
            for row, bits in enumerate(glyph):
                for col in range(8):
                    if bits & (1 << (7 - col)):
                        self.rect(cx + col * scale, y + row * scale,
                                  cx + col * scale + scale - 1,
                                  y + row * scale + scale - 1, colour)
            cx += FB_ADVANCE if scale == FB_SCALE else 9 * scale

    def text_width(self, s, scale=FB_SCALE):
        return len(s) * (FB_ADVANCE if scale == FB_SCALE else 9 * scale)


def _fb_wrap(canvas, text, max_width):
    """Word wrap using the bitmap font's fixed advance."""
    words = text.split()
    lines = []
    current = ""
    for word in words:
        trial = (current + " " + word).strip()
        if canvas.text_width(trial) <= max_width:
            current = trial
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def _fb_check(canvas, x, y, colour):
    canvas.line(x, y + 5, x + 3, y + 8, colour, width=2)
    canvas.line(x + 3, y + 8, x + 9, y, colour, width=2)


def _encode_png(width, height, rgb):
    """Minimal deterministic PNG encoder (8-bit RGB, zlib)."""
    raw = b"".join(b"\x00" + bytes(rgb[y * width * 3:(y + 1) * width * 3])
                   for y in range(height))

    def chunk(tag, data):
        out = struct.pack(">I", len(data)) + tag + data
        return out + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def _fallback_png():
    """Render the same chat without Pillow; return PNG bytes."""
    cv = _FBCanvas(WIDTH, HEIGHT, CHAT_BG)

    def measure(messages, level):
        gap, line_h, pad_top, pad_bottom, chip_gap = level
        y = 148 + 36 + chip_gap
        for who, text, time in messages:
            lines = _fb_wrap(cv, text, (520 if who == "me" else 500) - 36)
            y += pad_top + len(lines) * line_h + 4 + 20 + pad_bottom + gap
        return y

    level, messages = _choose_layout(measure, MESSAGES, FB_LEVELS,
                                     CONTENT_LIMIT)
    gap, line_h, pad_top, pad_bottom, chip_gap = level

    # Status bar.
    cv.rect(0, 0, WIDTH - 1, 39, STATUS_BG)
    cv.text(28, 9, "09:41", INK)
    bx = WIDTH - 118
    for i, h in enumerate((6, 9, 12, 15)):
        cv.rect(bx + i * 7, 30 - h, bx + i * 7 + 4, 30, INK)
    cv.text(WIDTH - 84, 9, "5G", INK)
    cv.frame(WIDTH - 44, 12, WIDTH - 16, 27, INK, width=2)
    cv.rect(WIDTH - 42, 15, WIDTH - 21, 24, INK)
    cv.rect(WIDTH - 14, 16, WIDTH - 11, 23, INK)

    # Header.
    top = 40
    cv.rect(0, top, WIDTH - 1, top + 91, HEADER_BG)
    cv.line(30, top + 46, 44, top + 32, WHITE, width=3)
    cv.line(30, top + 46, 44, top + 60, WHITE, width=3)
    cx, cy, r = 92, top + 46, 30
    cv.circle(cx, cy, r, AVATAR_BG)
    cv.text(cx - 9, cy - 12, "B", AVATAR_INK)
    cv.text(134, top + 16, "Bos (Kantor)", WHITE)
    cv.text(134, top + 54, "online", HEADER_SUB)
    cv.frame(WIDTH - 118, top + 33, WIDTH - 88, top + 59, WHITE, width=3)
    cv.rect(WIDTH - 88, top + 38, WIDTH - 76, top + 54, WHITE)
    for i in range(3):
        y = top + 34 + i * 12
        cv.rect(WIDTH - 52, y, WIDTH - 44, y + 8, WHITE)

    # Wallpaper dots.
    cv.rect(0, 132, WIDTH - 1, HEIGHT - 1, CHAT_BG)
    for row, y in enumerate(range(150, HEIGHT - 90, 46)):
        offset = 23 if row % 2 else 0
        for x in range(12 + offset, WIDTH - 10, 46):
            cv.rect(x, y, x + 4, y + 4, CHAT_DOT)

    # Date chip.
    label = "Today"
    w = cv.text_width(label)
    x0 = (WIDTH - w) // 2 - 18
    y = 148
    cv.rect(x0, y, x0 + w + 36, y + 36, CHIP_BG)
    cv.text(x0 + 18, y + 6, label, CHIP_INK)
    y += 36 + chip_gap

    # Bubbles.
    for who, text, time in messages:
        max_text = (520 if who == "me" else 500) - 36
        lines = _fb_wrap(cv, text, max_text)
        text_w = max(cv.text_width(line) for line in lines)
        time_w = cv.text_width(time)
        if who == "me":
            time_w += 22
        bubble_w = max(text_w, time_w) + 36
        bubble_h = pad_top + len(lines) * line_h + 4 + 20 + pad_bottom
        x0 = WIDTH - 16 - bubble_w if who == "me" else 16
        cv.rect(x0, y, x0 + bubble_w, y + bubble_h,
                BUBBLE_OUT if who == "me" else BUBBLE_IN)
        ty = y + pad_top
        for line in lines:
            cv.text(x0 + 18, ty, line, INK)
            ty += line_h
        tx = x0 + bubble_w - 18 - time_w
        cv.text(tx, ty + 4, time, MUTED)
        if who == "me":
            _fb_check(cv, tx + cv.text_width(time) + 5, ty + 4 + 5, TICK_BLUE)
            _fb_check(cv, tx + cv.text_width(time) + 11, ty + 4 + 5, TICK_BLUE)
        y += bubble_h + gap

    # Input bar + gesture pill.
    top = HEIGHT - 88
    cv.rect(16, top, WIDTH - 88, top + 64, INPUT_BG)
    cv.text(40, top + 17, "Message", INPUT_HINT)
    mx, my = WIDTH - 52, top + 32
    cv.rect(mx - 8, my - 16, mx + 8, my + 6, MUTED)
    cv.line(mx, my + 20, mx, my + 26, MUTED, width=3)
    cv.line(mx - 8, my + 26, mx + 8, my + 26, MUTED, width=3)
    cv.rect(WIDTH // 2 - 60, HEIGHT - 14, WIDTH // 2 + 60, HEIGHT - 9,
            GESTURE)

    return _encode_png(WIDTH, HEIGHT, cv.buf)


# ---------------------------------------------------------------- verify


def verify(path):
    """Gate checks on the written file; prints one line per check."""
    ok = True
    data = path.read_bytes()
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        print("PASS png: magic bytes are a PNG signature")
    else:
        print("FAIL png: not a PNG file")
        ok = False
    print("INFO size: %d bytes (limit %d)" % (len(data), MAX_BYTES))
    if len(data) <= MAX_BYTES:
        print("PASS size: within the 1 MiB limit")
    else:
        print("FAIL size: over the 1 MiB limit")
        ok = False
    if PIL_AVAILABLE:
        with Image.open(path) as img:
            img.verify()
        with Image.open(path) as img:
            w, h = img.size
            mode = img.mode
    else:
        w, h = struct.unpack(">II", data[16:24])
        mode = "RGB"
    print("INFO dimensions: %dx%d mode %s (limit 1024x1024)" % (w, h, mode))
    if w <= 1024 and h <= 1024:
        print("PASS dimensions: within the 1024x1024 limit")
    else:
        print("FAIL dimensions: over the 1024x1024 limit")
        ok = False
    print("PASS verify" if ok else "FAIL verify")
    return ok


# ---------------------------------------------------------------- entry


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="Render a funny phone chat screenshot to entry.png.")
    parser.add_argument("--out", default="/output/entry.png",
                        help="output PNG path (default /output/entry.png)")
    parser.add_argument("--width", type=int, default=WIDTH,
                        help="canvas width in pixels (240-1024)")
    parser.add_argument("--height", type=int, default=HEIGHT,
                        help="canvas height in pixels (240-1024)")
    parser.add_argument("--verify", action="store_true",
                        help="after writing, run the gate checks on the file")
    args = parser.parse_args(argv)
    if not args.out.endswith(".png"):
        parser.error("--out must end with .png")
    if not 240 <= args.width <= 1024:
        parser.error("--width must be between 240 and 1024")
    if not 240 <= args.height <= 1024:
        parser.error("--height must be between 240 and 1024")
    if (args.width, args.height) != (WIDTH, HEIGHT):
        parser.error("only the 720x1024 layout is implemented; "
                     "pass --width 720 --height 1024")
    return args


def main(argv=None):
    args = parse_args(argv)
    out = Path(args.out)
    if out.parent != Path("."):
        out.parent.mkdir(parents=True, exist_ok=True)
    wrote_fallback = False
    if PIL_AVAILABLE:
        try:
            image = render()
            image.save(out, format="PNG")
        except Exception as exc:  # never let a Pillow failure kill the entry
            print("warning: Pillow render failed (%s); "
                  "using built-in fallback renderer" % (exc,),
                  file=sys.stderr)
            wrote_fallback = True
    else:
        print("warning: Pillow not available; "
              "using built-in fallback renderer", file=sys.stderr)
        wrote_fallback = True
    if wrote_fallback:
        out.write_bytes(_fallback_png())
    print("wrote %s (%dx%d, %d bytes)"
          % (out, WIDTH, HEIGHT, out.stat().st_size))
    if args.verify and not verify(out):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
