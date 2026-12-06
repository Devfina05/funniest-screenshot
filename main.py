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

Usage:
    python3 main.py [--out PATH] [--verify]
    python3 main.py --out entry.png --verify

--verify regenerates the image and then checks it against the gate:
a whole PNG, at most 1 MiB (1,048,576 bytes) and 1024 x 1024 pixels.
It prints one PASS/FAIL line per check and exits non-zero on failure.
"""

import argparse
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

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

# ---------------------------------------------------------------- fonts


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
        "text": ImageFont.truetype(str(regular), 26),
        "text_bold": ImageFont.truetype(str(bold), 26),
        "small": ImageFont.truetype(str(regular), 20),
        "small_bold": ImageFont.truetype(str(bold), 20),
        "header_name": ImageFont.truetype(str(bold), 30),
        "header_sub": ImageFont.truetype(str(regular), 22),
        "avatar": ImageFont.truetype(str(bold), 38),
        "chip": ImageFont.truetype(str(regular), 22),
        "hint": ImageFont.truetype(str(regular), 26),
        "status": ImageFont.truetype(str(bold), 22),
    }


# ---------------------------------------------------------------- helpers


def wrap_text(draw, text, font, max_width):
    """Wrap one line of text to fit max_width, returning a list of lines."""
    words = text.split()
    lines = []
    current = ""
    for word in words:
        trial = (current + " " + word).strip()
        if draw.textlength(trial, font=font) <= max_width:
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
    draw.rounded_rectangle([WIDTH - 44, 12, WIDTH - 16, 27], radius=4,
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
    w = draw.textlength(label, font=fonts["avatar"])
    draw.text((cx - w / 2, cy - 27), label, font=fonts["avatar"],
              fill=AVATAR_INK)
    # Name and presence.
    draw.text((134, top + 16), "Bos (Kantor)", font=fonts["header_name"],
              fill="white")
    draw.text((134, top + 54), "online", font=fonts["header_sub"],
              fill=HEADER_SUB)
    # Video-camera icon (rounded rect + lens triangle) and ellipsis.
    draw.rounded_rectangle([WIDTH - 118, top + 33, WIDTH - 88, top + 59],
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
    w = draw.textlength(label, font=fonts["chip"])
    x0 = (WIDTH - w) / 2 - 18
    draw.rounded_rectangle([x0, y, x0 + w + 36, y + 36], radius=18,
                           fill=CHIP_BG)
    draw.text((x0 + 18, y + 6), label, font=fonts["chip"], fill=CHIP_INK)
    return y + 36


def draw_bubble(draw, fonts, who, text, time, y):
    """One chat bubble at vertical offset y; returns the y below it."""
    pad_x, pad_top, pad_bottom = 18, 12, 8
    line_h, time_h, gap = 32, 20, 4
    max_bubble = 520 if who == "me" else 500
    max_text = max_bubble - 2 * pad_x
    lines = wrap_text(draw, text, fonts["text"], max_text)
    text_w = max(draw.textlength(line, font=fonts["text"]) for line in lines)
    time_w = draw.textlength(time, font=fonts["small"])
    if who == "me":
        time_w += 22  # room for the double tick
    bubble_w = max(text_w, time_w) + 2 * pad_x
    bubble_h = pad_top + len(lines) * line_h + gap + time_h + pad_bottom
    if who == "me":
        x0 = WIDTH - 16 - bubble_w
    else:
        x0 = 16
    fill = BUBBLE_OUT if who == "me" else BUBBLE_IN
    draw.rounded_rectangle([x0, y, x0 + bubble_w, y + bubble_h], radius=14,
                           fill=fill)
    ty = y + pad_top
    for line in lines:
        draw.text((x0 + pad_x, ty), line, font=fonts["text"], fill=INK)
        ty += line_h
    # Timestamp row, right-aligned inside the bubble.
    tx = x0 + bubble_w - pad_x - time_w
    draw.text((tx, ty + gap), time, font=fonts["small"], fill=MUTED)
    if who == "me":
        draw_double_tick(draw, tx + draw.textlength(time, font=fonts["small"]) + 5,
                         ty + gap + 5)
    return y + bubble_h


def draw_input_bar(draw, fonts):
    """Bottom message composer with a hint, plus the gesture pill."""
    top = HEIGHT - 88
    draw.rounded_rectangle([16, top, WIDTH - 88, top + 64], radius=32,
                           fill=INPUT_BG)
    draw.text((40, top + 17), "Message", font=fonts["hint"], fill=INPUT_HINT)
    # Microphone: capsule, arc and stem, drawn from primitives.
    mx, my = WIDTH - 52, top + 32
    draw.rounded_rectangle([mx - 8, my - 16, mx + 8, my + 6], radius=8,
                           fill=MUTED)
    draw.arc([mx - 14, my - 8, mx + 14, my + 20], start=0, end=180,
             fill=MUTED, width=3)
    draw.line([(mx, my + 20), (mx, my + 26)], fill=MUTED, width=3)
    draw.line([(mx - 8, my + 26), (mx + 8, my + 26)], fill=MUTED, width=3)
    # Android gesture pill.
    draw.rounded_rectangle([WIDTH / 2 - 60, HEIGHT - 14, WIDTH / 2 + 60,
                            HEIGHT - 9], radius=3, fill=GESTURE)


def render():
    """Draw the whole screenshot and return the Pillow image."""
    fonts = load_fonts()
    image = Image.new("RGB", (WIDTH, HEIGHT), CHAT_BG)
    draw = ImageDraw.Draw(image)
    draw_status_bar(draw, fonts)
    draw_header(draw, fonts)
    draw_wallpaper(draw)
    y = draw_date_chip(draw, fonts, 148)
    y += 8
    for who, text, time in MESSAGES:
        y = draw_bubble(draw, fonts, who, text, time, y)
        y += 6
    input_top = HEIGHT - 88
    if y > input_top - 8:
        raise SystemExit(
            "error: chat content (%d px) overflows the input bar at %d px; "
            "shorten the messages" % (y, input_top))
    draw_input_bar(draw, fonts)
    return image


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
    with Image.open(path) as img:
        img.verify()
    with Image.open(path) as img:
        w, h = img.size
        mode = img.mode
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
    image = render()
    out = Path(args.out)
    if out.parent != Path("."):
        out.parent.mkdir(parents=True, exist_ok=True)
    image.save(out, format="PNG")
    print("wrote %s (%dx%d, %d bytes)"
          % (out, image.width, image.height, out.stat().st_size))
    if args.verify and not verify(out):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
