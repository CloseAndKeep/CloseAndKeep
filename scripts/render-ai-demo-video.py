#!/usr/bin/env python3
"""Render the CloseAndKeep AI Assistant storyboard as a short product video.

Usage:
  python3 scripts/render-ai-demo-video.py

Writes:
  web/public/video/ai-assistant-demo.mp4
  web/public/video/ai-assistant-demo-poster.jpg
"""

from __future__ import annotations

import math
import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "web" / "public" / "video"
FRAME_DIR = Path("/tmp/cak-demo-frames")
MARK_PATH = ROOT / "web" / "public" / "brand" / "mark.png"

W, H = 1440, 900
FPS = 24
DURATION = 26.0

CREAM = (245, 240, 232)
CREAM_DEEP = (235, 228, 216)
WHITE = (255, 255, 255)
ESPRESSO = (28, 25, 23)
STONE = (87, 83, 78)
MUTED = (120, 113, 108)
WOOD = (124, 90, 58)
WOOD_DARK = (92, 64, 40)
CORAL = (214, 106, 74)
CORAL_DEEP = (184, 84, 56)
PEACH = (252, 236, 226)
BEIGE = (236, 230, 220)
GREEN = (46, 125, 90)
GREEN_SOFT = (226, 242, 232)
AMBER = (176, 112, 42)
AMBER_SOFT = (252, 240, 220)
LINE = (231, 224, 214)
INK = (28, 25, 23)

FONT_DIR = Path("/usr/share/fonts/truetype")


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_DIR / path), size)


SANS = "macos/Inter-Regular.ttf"
SANS_MED = "macos/Inter-Medium.ttf"
SANS_SEMI = "macos/Inter-SemiBold.ttf"
SANS_BOLD = "macos/Inter-Bold.ttf"
SERIF = "noto/NotoSerif-Regular.ttf"
SERIF_BOLD = "noto/NotoSerif-Bold.ttf"
ITALIC = "macos/Inter-Italic.ttf"

F_TITLE = font(SERIF_BOLD, 28)
F_SUB = font(SANS, 16)
F_PILL = font(SANS_MED, 15)
F_BODY = font(SANS, 20)
F_BODY_MED = font(SANS_MED, 20)
F_SMALL = font(SANS, 16)
F_SMALL_MED = font(SANS_MED, 16)
F_NAME = font(SANS_SEMI, 20)
F_REASON = font(SANS_MED, 15)
F_NOTE = font(ITALIC, 16)
F_BADGE = font(SANS_MED, 14)
F_COMPOSER = font(SANS, 20)
F_SUMMARY = font(SANS_MED, 18)
F_SUMMARY_BOLD = font(SANS_BOLD, 18)
F_CONFIRM = font(SERIF_BOLD, 24)
F_FOOT = font(SERIF_BOLD, 18)
F_FOOT_SUB = font(SANS, 13)
F_AVATAR = font(SANS_BOLD, 16)

QUESTION = "Which of my prospects or customers should get cookies from CloseAndKeep this week?"
PLACE_ORDER = "Place the order."
PLACEHOLDER = "How can I help you today?"

CHECKS = [
    "Recent closed deals",
    "Upcoming renewals",
    "Stalled prospects worth re-engaging",
    "Shipping addresses on file",
]

PEOPLE = [
    {
        "name": "Sarah Chen",
        "role": "VP Sales · Northwind Labs",
        "reason": "Closed deal this week",
        "note": "Congrats on the Series B, Sarah! Excited to grow with you.",
        "address": "file",
    },
    {
        "name": "Marcus Webb",
        "role": "Head of CS · Brightstack",
        "reason": "Renewal in 21 days",
        "note": "Thanks for three great years, Marcus. Here's to the next three.",
        "address": "needed",
    },
    {
        "name": "Priya Nair",
        "role": "RevOps Lead · Loopwire",
        "reason": "Stalled 34 days · just re-engaged",
        "note": "Priya, thought your team could use a sweet break.",
        "address": "file",
    },
    {
        "name": "Dan Okafor",
        "role": "Account Exec · Fieldstone",
        "reason": "New champion · first meeting booked",
        "note": "Dan, great meeting you. Cookies are on us.",
        "address": "file",
    },
]

WIN_X, WIN_Y, WIN_W, WIN_H = 250, 28, 940, 844
HEADER_H = 84
COMPOSER_H = 86
CONTENT_TOP = WIN_Y + HEADER_H
CONTENT_BOTTOM = WIN_Y + WIN_H - COMPOSER_H
CONTENT_H = CONTENT_BOTTOM - CONTENT_TOP
CONTENT_X = WIN_X + 28
CONTENT_W = WIN_W - 56


def clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, v))


def ease(t: float) -> float:
    t = clamp(t)
    return 1 - (1 - t) ** 3


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def mix(c1, c2, t: float):
    t = clamp(t)
    return tuple(int(round(lerp(a, b, t))) for a, b in zip(c1, c2))


def rounded_rect(draw: ImageDraw.ImageDraw, box, radius: int, fill, outline=None, width: int = 1):
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def text_width(draw: ImageDraw.ImageDraw, text: str, fnt) -> float:
    return draw.textlength(text, font=fnt)


def wrap_text(draw: ImageDraw.ImageDraw, text: str, fnt, max_w: float) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        trial = word if not current else f"{current} {word}"
        if text_width(draw, trial, fnt) <= max_w:
            current = trial
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [""]


def draw_cookie(draw: ImageDraw.ImageDraw, cx: int, cy: int, r: int = 8):
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(196, 142, 78), outline=(150, 98, 48))
    for dx, dy in ((-3, -2), (2, -3), (3, 2), (-2, 3), (0, 0)):
        draw.ellipse((cx + dx - 1, cy + dy - 1, cx + dx + 1, cy + dy + 1), fill=(92, 58, 32))


def draw_check(draw: ImageDraw.ImageDraw, x: int, y: int, color, size: int = 12):
    draw.line((x, y + size * 0.55, x + size * 0.35, y + size), fill=color, width=2)
    draw.line((x + size * 0.35, y + size, x + size, y + size * 0.15), fill=color, width=2)


def fade_layer(base: Image.Image, overlay: Image.Image, alpha: float) -> None:
    if alpha <= 0:
        return
    if alpha >= 0.999:
        base.alpha_composite(overlay)
        return
    faded = overlay.copy()
    a = faded.split()[-1].point(lambda p: int(p * alpha))
    faded.putalpha(a)
    base.alpha_composite(faded)


MARK = Image.open(MARK_PATH).convert("RGBA")
MARK_SMALL = MARK.resize((22, 28), Image.Resampling.LANCZOS)


def background() -> Image.Image:
    img = Image.new("RGB", (W, H), CREAM)
    draw = ImageDraw.Draw(img)
    # Soft warm wash so the chat card sits on the same cream as the site.
    for i in range(H):
        t = i / H
        color = mix(CREAM, CREAM_DEEP, t * 0.55)
        draw.line((0, i, W, i), fill=color)
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.ellipse((-180, -220, 620, 420), fill=(124, 90, 58, 28))
    od.ellipse((980, 420, 1680, 1100), fill=(92, 64, 40, 22))
    img = Image.alpha_composite(img.convert("RGBA"), overlay)

    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle(
        (WIN_X + 8, WIN_Y + 16, WIN_X + WIN_W + 8, WIN_Y + WIN_H + 18),
        radius=32,
        fill=(60, 40, 24, 55),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(18))
    img = Image.alpha_composite(img, shadow)
    return img


BG = None


def draw_window_chrome(img: Image.Image) -> None:
    draw = ImageDraw.Draw(img)
    rounded_rect(
        draw,
        (WIN_X, WIN_Y, WIN_X + WIN_W, WIN_Y + WIN_H),
        28,
        WHITE,
        outline=(255, 255, 255),
        width=1,
    )
    # Header
    draw.rounded_rectangle(
        (WIN_X, WIN_Y, WIN_X + WIN_W, WIN_Y + HEADER_H + 18),
        radius=28,
        fill=WHITE,
    )
    draw.rectangle((WIN_X, WIN_Y + 40, WIN_X + WIN_W, WIN_Y + HEADER_H), fill=WHITE)
    draw.line(
        (WIN_X + 18, WIN_Y + HEADER_H, WIN_X + WIN_W - 18, WIN_Y + HEADER_H),
        fill=LINE,
        width=1,
    )
    # Avatar
    ax, ay = WIN_X + 28, WIN_Y + 22
    draw.ellipse((ax, ay, ax + 42, ay + 42), fill=CORAL)
    aw = text_width(draw, "AI", F_AVATAR)
    draw.text((ax + 21 - aw / 2, ay + 10), "AI", font=F_AVATAR, fill=WHITE)
    draw.text((ax + 54, ay - 1), "AI Assistant", font=F_TITLE, fill=ESPRESSO)
    draw.text((ax + 54, ay + 30), "Connected to your CRM", font=F_SUB, fill=MUTED)

    pill = "CloseAndKeep connected"
    pw = text_width(draw, pill, F_PILL)
    pill_w = int(pw + 46)
    pill_h = 30
    px = WIN_X + WIN_W - 28 - pill_w
    py = WIN_Y + 27
    rounded_rect(draw, (px, py, px + pill_w, py + pill_h), 15, PEACH)
    draw.ellipse((px + 12, py + 11, px + 20, py + 19), fill=(52, 168, 110))
    draw_cookie(draw, px + 30, py + 15, 7)
    draw.text((px + 42, py + 6), pill, font=F_PILL, fill=WOOD_DARK)


def draw_composer(img: Image.Image, text: str, typed: bool, caret: bool, send_hot: bool) -> None:
    draw = ImageDraw.Draw(img)
    y0 = WIN_Y + WIN_H - COMPOSER_H
    draw.rectangle((WIN_X + 1, y0, WIN_X + WIN_W - 1, WIN_Y + WIN_H - 28), fill=WHITE)
    # cover bottom corners with white then redraw rounded bottom
    draw.rounded_rectangle(
        (WIN_X, WIN_Y + WIN_H - 40, WIN_X + WIN_W, WIN_Y + WIN_H),
        radius=28,
        fill=WHITE,
    )
    draw.rectangle((WIN_X, y0, WIN_X + WIN_W, WIN_Y + WIN_H - 36), fill=WHITE)
    draw.line((WIN_X + 18, y0, WIN_X + WIN_W - 18, y0), fill=LINE, width=1)

    box = (WIN_X + 24, y0 + 16, WIN_X + WIN_W - 86, y0 + 66)
    rounded_rect(draw, box, 22, (250, 248, 245), outline=LINE, width=1)
    color = ESPRESSO if typed else (168, 162, 158)
    shown = text if typed else PLACEHOLDER
    # Clip long typed text to the composer field.
    max_w = box[2] - box[0] - 28
    display = shown
    while display and text_width(draw, display, F_COMPOSER) > max_w:
        display = display[1:]
    tx = box[0] + 16
    ty = box[1] + 13
    draw.text((tx, ty), display, font=F_COMPOSER, fill=color)
    if caret:
        cx = tx + (text_width(draw, display, F_COMPOSER) if typed or display else 0) + 2
        if not typed:
            cx = tx + 1
        draw.line((cx, ty + 2, cx, ty + 24), fill=WOOD, width=2)

    bx = WIN_X + WIN_W - 70
    by = y0 + 18
    draw.ellipse((bx, by, bx + 46, by + 46), fill=CORAL_DEEP if send_hot else CORAL)
    # Send arrow
    draw.polygon(
        [(bx + 16, by + 14), (bx + 16, by + 32), (bx + 34, by + 23)],
        fill=WHITE,
    )


def measure_bubble(draw, text: str) -> tuple[int, int, list[str]]:
    max_w = 520
    lines = wrap_text(draw, text, F_BODY, max_w)
    width = int(max(text_width(draw, line, F_BODY) for line in lines) + 36)
    height = 18 + len(lines) * 28
    return width, height, lines


def draw_user_bubble(layer: Image.Image, y: int, text: str, alpha: float = 1.0) -> int:
    draw = ImageDraw.Draw(layer)
    width, height, lines = measure_bubble(draw, text)
    x1 = CONTENT_X + CONTENT_W
    x0 = x1 - width
    bubble = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    bd = ImageDraw.Draw(bubble)
    rounded_rect(bd, (x0, y, x1, y + height), 18, (*BEIGE, 255))
    for i, line in enumerate(lines):
        bd.text((x0 + 18, y + 10 + i * 28), line, font=F_BODY, fill=(*ESPRESSO, 255))
    fade_layer(layer, bubble, alpha)
    return height


def draw_dots(layer: Image.Image, y: int, t: float, alpha: float) -> int:
    dots = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    dd = ImageDraw.Draw(dots)
    for i in range(3):
        phase = (math.sin(t * 8 + i * 0.9) + 1) / 2
        r = 5 + int(phase * 2)
        cx = CONTENT_X + 16 + i * 18
        cy = y + 12
        col = mix((214, 180, 168), CORAL, phase)
        dd.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(*col, 255))
    fade_layer(layer, dots, alpha)
    return 28


def analysis_height(visible_checks: int) -> int:
    return 52 + max(visible_checks, 0) * 28 + 16


def draw_analysis(layer: Image.Image, y: int, t: float, progress: float, alpha: float) -> int:
    """progress 0..1 reveals and checks the four CRM steps."""
    card = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    shown = 0
    checked = 0
    if progress > 0:
        shown = min(4, int(progress * 4.2) + (1 if progress > 0.05 else 0))
        shown = min(4, max(shown, 1 if progress > 0.02 else 0))
        checked = min(4, int(progress * 4.4))
        if progress >= 0.98:
            shown = 4
            checked = 4
    h = analysis_height(shown)
    rounded_rect(
        cd,
        (CONTENT_X, y, CONTENT_X + 560, y + h),
        16,
        (255, 252, 248, 255),
        outline=(*LINE, 255),
        width=1,
    )
    done = progress >= 0.98
    if not done:
        # spinner
        cx, cy, r = CONTENT_X + 28, y + 28, 9
        start = (t * 360) % 360
        cd.arc((cx - r, cy - r, cx + r, cy + r), start, start + 260, fill=(*CORAL, 255), width=3)
    else:
        cd.ellipse((CONTENT_X + 18, y + 18, CONTENT_X + 38, y + 38), fill=(*GREEN, 255))
        draw_check(cd, CONTENT_X + 23, y + 23, WHITE, 12)
    cd.text((CONTENT_X + 50, y + 16), "Analyzing your CRM…", font=F_BODY_MED, fill=(*ESPRESSO, 255))
    for i in range(shown):
        iy = y + 52 + i * 28
        label_alpha = 255
        if i >= checked:
            label_alpha = 170
        if i < checked:
            cd.ellipse((CONTENT_X + 22, iy + 3, CONTENT_X + 38, iy + 19), fill=(*GREEN_SOFT, 255))
            draw_check(cd, CONTENT_X + 25, iy + 4, GREEN, 11)
        else:
            cd.ellipse((CONTENT_X + 24, iy + 5, CONTENT_X + 36, iy + 17), outline=(*MUTED, 180), width=1)
        cd.text(
            (CONTENT_X + 48, iy),
            CHECKS[i],
            font=F_SMALL,
            fill=(*STONE, label_alpha),
        )
    fade_layer(layer, card, alpha)
    return h


def card_height() -> int:
    return 132


def draw_person(layer: Image.Image, y: int, person: dict, alpha: float) -> int:
    card = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    h = card_height()
    x0 = CONTENT_X
    x1 = CONTENT_X + CONTENT_W
    rounded_rect(card and cd, (x0, y, x1, y + h), 16, (255, 255, 255, 255), outline=(*LINE, 255), width=1)
    cd.text((x0 + 18, y + 12), person["name"], font=F_NAME, fill=(*ESPRESSO, 255))
    cd.text((x0 + 18, y + 38), person["role"], font=F_SMALL, fill=(*MUTED, 255))
    cd.text((x0 + 18, y + 62), person["reason"], font=F_REASON, fill=(*CORAL_DEEP, 255))
    note = f"“{person['note']}”"
    cd.text((x0 + 18, y + 88), note, font=F_NOTE, fill=(*STONE, 255))

    badge = "4 cookies · $64"
    bw = int(text_width(cd, badge, F_BADGE) + 36)
    bx1 = x1 - 16
    bx0 = bx1 - bw
    rounded_rect(cd, (bx0, y + 14, bx1, y + 38), 12, (*PEACH, 255))
    draw_cookie(cd, bx0 + 14, y + 26, 6)
    cd.text((bx0 + 26, y + 18), badge, font=F_BADGE, fill=(*WOOD_DARK, 255))

    if person["address"] == "file":
        label = "Address on file"
        lw = int(text_width(cd, label, F_BADGE) + 28)
        lx1 = x1 - 16
        lx0 = lx1 - lw
        rounded_rect(cd, (lx0, y + 46, lx1, y + 70), 12, (*GREEN_SOFT, 255))
        draw_check(cd, lx0 + 8, y + 52, GREEN, 10)
        cd.text((lx0 + 22, y + 50), label, font=F_BADGE, fill=(*GREEN, 255))
    else:
        label = "Address needed"
        lw = int(text_width(cd, label, F_BADGE) + 28)
        lx1 = x1 - 16
        lx0 = lx1 - lw
        rounded_rect(cd, (lx0, y + 46, lx1, y + 70), 12, (*AMBER_SOFT, 255))
        cd.text((lx0 + 10, y + 50), "!  " + label, font=F_BADGE, fill=(*AMBER, 255))
    fade_layer(layer, card, alpha)
    return h


def draw_summary(layer: Image.Image, y: int, alpha: float) -> int:
    bar = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    bd = ImageDraw.Draw(bar)
    h = 52
    x0 = CONTENT_X
    x1 = CONTENT_X + CONTENT_W
    rounded_rect(bd, (x0, y, x1, y + h), 16, (28, 25, 23, 255))
    bd.text((x0 + 20, y + 15), "4 gifts · notes included", font=F_SUMMARY, fill=(245, 240, 232, 255))
    total = "Total $256"
    tw = text_width(bd, total, F_SUMMARY_BOLD)
    bd.text((x1 - 20 - tw, y + 15), total, font=F_SUMMARY_BOLD, fill=(255, 255, 255, 255))
    fade_layer(layer, bar, alpha)
    return h


def draw_confirmation(layer: Image.Image, y: int, alpha: float) -> int:
    card = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    x0 = CONTENT_X
    x1 = CONTENT_X + CONTENT_W
    h = 292
    rounded_rect(cd, (x0, y, x1, y + h), 18, (255, 255, 255, 255), outline=(*LINE, 255), width=1)
    cd.ellipse((x0 + 18, y + 18, x0 + 46, y + 46), fill=(*GREEN, 255))
    draw_check(cd, x0 + 25, y + 24, WHITE, 14)
    cd.text((x0 + 56, y + 16), "Orders placed", font=F_CONFIRM, fill=(*ESPRESSO, 255))

    rows = [
        "Sarah Chen — 4 cookies, shipping tomorrow",
        "Priya Nair — 4 cookies, shipping tomorrow",
        "Dan Okafor — 4 cookies, shipping tomorrow",
    ]
    for i, row in enumerate(rows):
        ry = y + 62 + i * 30
        draw_cookie(cd, x0 + 32, ry + 10, 7)
        # bold name, rest regular
        name, rest = row.split(" — ", 1)
        cd.text((x0 + 48, ry), name, font=F_SMALL_MED, fill=(*ESPRESSO, 255))
        nw = text_width(cd, name, F_SMALL_MED)
        cd.text((x0 + 48 + nw, ry), " — " + rest, font=F_SMALL, fill=(*STONE, 255))

    cy = y + 158
    rounded_rect(cd, (x0 + 16, cy, x1 - 16, cy + 78), 14, (253, 244, 230, 255))
    callout = (
        "Marcus is missing a shipping address. CloseAndKeep will gather it "
        "and ship his cookies as soon as it's confirmed. No follow-up needed from you."
    )
    lines = wrap_text(cd, callout, F_SMALL, x1 - x0 - 64)
    for i, line in enumerate(lines):
        cd.text((x0 + 32, cy + 12 + i * 20), line, font=F_SMALL, fill=(*WOOD_DARK, 255))

    card.alpha_composite(MARK_SMALL, (x0 + 18, y + 250))
    cd.text((x0 + 46, y + 252), "CloseAndKeep", font=F_FOOT, fill=(*ESPRESSO, 255))
    cd.text((x0 + 186, y + 258), "gifting follow-up for customer teams", font=F_FOOT_SUB, fill=(*MUTED, 255))
    fade_layer(layer, card, alpha)
    return h


def scene_at(t: float) -> dict:
    """Return animation state for time t."""
    state = {
        "composer": "",
        "typed": False,
        "caret": int(t * 2) % 2 == 0,
        "send_hot": False,
        "bubble": 0.0,
        "dots": 0.0,
        "analysis": 0.0,
        "analysis_alpha": 0.0,
        "intro": 0.0,
        "cards": [0.0, 0.0, 0.0, 0.0],
        "summary": 0.0,
        "order_bubble": 0.0,
        "confirm": 0.0,
        "scroll": 0.0,
    }

    if t < 1.3:
        return state

    # Type the question.
    type_start, type_end = 1.3, 5.15
    if t < type_end:
        p = clamp((t - type_start) / (type_end - type_start))
        n = int(round(p * len(QUESTION)))
        state["composer"] = QUESTION[:n]
        state["typed"] = n > 0
        state["send_hot"] = n == len(QUESTION) and t > type_end - 0.25
        return state

    state["bubble"] = ease((t - type_end) / 0.35)
    state["typed"] = False
    state["send_hot"] = 5.15 <= t < 5.35

    if t < 6.55:
        if t > 5.55:
            state["dots"] = ease((t - 5.55) / 0.25)
        return state

    state["dots"] = 0.0
    state["analysis_alpha"] = ease((t - 6.55) / 0.35)
    state["analysis"] = clamp((t - 6.7) / 2.5)

    if t < 9.5:
        return state

    state["analysis"] = 1.0
    state["intro"] = ease((t - 9.5) / 0.35)

    # Cards appear one by one, then the chat scrolls to follow them.
    starts = [10.15, 10.85, 11.55, 12.25]
    for i, start in enumerate(starts):
        state["cards"][i] = ease((t - start) / 0.4)

    if t >= 13.15:
        state["summary"] = ease((t - 13.15) / 0.4)

    # Scroll so later cards and the summary stay in view.
    if t >= 11.3:
        state["scroll"] = ease((t - 11.3) / 1.6) * 250
    if t >= 13.0:
        state["scroll"] = 250 + ease((t - 13.0) / 0.8) * 70

    if t < 15.0:
        return state

    # Type "Place the order."
    if t < 16.55:
        p = clamp((t - 15.15) / 1.15)
        n = int(round(p * len(PLACE_ORDER)))
        state["composer"] = PLACE_ORDER[:n]
        state["typed"] = n > 0
        state["send_hot"] = n == len(PLACE_ORDER)
        return state

    state["order_bubble"] = ease((t - 16.55) / 0.3)
    # Keep the sent reply above the composer while the confirmation arrives.
    state["scroll"] = 320 + ease((t - 16.7) / 0.55) * 90
    state["send_hot"] = 16.55 <= t < 16.75
    state["typed"] = False
    state["composer"] = ""

    if t >= 17.15:
        state["confirm"] = ease((t - 17.15) / 0.7)

    if t >= 17.3:
        # Scroll far enough that the confirmation card, including its footer, sits above the composer.
        state["scroll"] = 410 + ease((t - 17.3) / 1.0) * 390

    return state


def render_frame(t: float) -> Image.Image:
    global BG
    if BG is None:
        BG = background()
    img = BG.copy()
    draw_window_chrome(img)
    state = scene_at(t)

    content = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    probe = ImageDraw.Draw(content)
    y = CONTENT_TOP + 18 - state["scroll"]

    if state["bubble"] > 0:
        h = draw_user_bubble(content, int(y), QUESTION, state["bubble"])
        y += h + 16

    if state["dots"] > 0:
        y += draw_dots(content, int(y), t, state["dots"]) + 8

    if state["analysis_alpha"] > 0:
        h = draw_analysis(content, int(y), t, state["analysis"], state["analysis_alpha"])
        y += h + 16

    if state["intro"] > 0:
        intro = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        idraw = ImageDraw.Draw(intro)
        prefix = "Here are "
        mid = "4 people"
        suffix = " worth sending cookies this week:"
        idraw.text((CONTENT_X, int(y)), prefix, font=F_BODY, fill=(*ESPRESSO, 255))
        x = CONTENT_X + text_width(probe, prefix, F_BODY)
        idraw.text((x, int(y)), mid, font=font(SANS_BOLD, 20), fill=(*ESPRESSO, 255))
        x += text_width(probe, mid, font(SANS_BOLD, 20))
        idraw.text((x, int(y)), suffix, font=F_BODY, fill=(*ESPRESSO, 255))
        fade_layer(content, intro, state["intro"])
        y += 40

    for i, person in enumerate(PEOPLE):
        if state["cards"][i] > 0:
            h = draw_person(content, int(y), person, state["cards"][i])
            y += h + 12

    if state["summary"] > 0:
        h = draw_summary(content, int(y), state["summary"])
        y += h + 16

    if state["order_bubble"] > 0:
        h = draw_user_bubble(content, int(y), PLACE_ORDER, state["order_bubble"])
        y += h + 16

    if state["confirm"] > 0:
        draw_confirmation(content, int(y), state["confirm"])

    # Clip chat content to the window body.
    mask = Image.new("L", (W, H), 0)
    md = ImageDraw.Draw(mask)
    md.rectangle((WIN_X + 2, CONTENT_TOP + 1, WIN_X + WIN_W - 2, CONTENT_BOTTOM - 1), fill=255)
    clipped = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    clipped.paste(content, (0, 0), mask)
    img = Image.alpha_composite(img, clipped)

    # Soften chat lines that scroll under the header.
    fade = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    fd = ImageDraw.Draw(fade)
    for i in range(18):
        alpha = int(210 * (1 - i / 18))
        fd.line(
            (WIN_X + 2, CONTENT_TOP + 1 + i, WIN_X + WIN_W - 2, CONTENT_TOP + 1 + i),
            fill=(255, 255, 255, alpha),
        )
    img = Image.alpha_composite(img, fade)

    draw_composer(
        img,
        state["composer"],
        state["typed"],
        state["caret"],
        state["send_hot"],
    )
    return img.convert("RGB")


def main() -> None:
    if FRAME_DIR.exists():
        shutil.rmtree(FRAME_DIR)
    FRAME_DIR.mkdir(parents=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    total = int(DURATION * FPS)
    # Mid-demo frame: the question and the first suggested people are both visible.
    poster_at = int(11.2 * FPS)
    for i in range(total):
        t = i / FPS
        frame = render_frame(t)
        frame.save(FRAME_DIR / f"f{i:04d}.png")
        if i == poster_at:
            frame.save(OUT_DIR / "ai-assistant-demo-poster.jpg", quality=86, optimize=True)
        if i % 48 == 0:
            print(f"frame {i}/{total}", flush=True)

    mp4 = OUT_DIR / "ai-assistant-demo.mp4"
    subprocess.check_call(
        [
            "ffmpeg",
            "-y",
            "-framerate",
            str(FPS),
            "-i",
            str(FRAME_DIR / "f%04d.png"),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-crf",
            "20",
            "-preset",
            "medium",
            "-movflags",
            "+faststart",
            "-an",
            str(mp4),
        ]
    )
    print("wrote", mp4, mp4.stat().st_size)


if __name__ == "__main__":
    main()
