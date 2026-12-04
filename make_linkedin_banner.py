"""Generate a 1584x396 LinkedIn banner for Chandra Mohan K.

Run with the backend venv (Pillow installed):
  backend\venv\Scripts\python.exe make_linkedin_banner.py
"""

from __future__ import annotations

import math
import random

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1584, 396
OUT = "linkedin-banner.png"

# Palette
NAVY_TOP_LEFT = (11, 18, 32)
NAVY_TOP_RIGHT = (14, 24, 48)
NAVY_BOTTOM_LEFT = (16, 27, 47)
NAVY_BOTTOM_RIGHT = (22, 36, 61)
WHITE = (245, 247, 250)
MUTED = (169, 183, 198)
SOFT = (215, 225, 234)
GREEN = (37, 211, 102)
LINE = (56, 96, 138)

FONT_BOLD = r"C:\Windows\Fonts\segoeuib.ttf"
FONT_REGULAR = r"C:\Windows\Fonts\segoeui.ttf"
FONT_SEMIBOLD = r"C:\Windows\Fonts\seguisb.ttf"


def gradient() -> Image.Image:
    """Smooth four-corner gradient, upscaled from a 2x2 image."""
    small = Image.new("RGB", (2, 2))
    small.putpixel((0, 0), NAVY_TOP_LEFT)
    small.putpixel((1, 0), NAVY_TOP_RIGHT)
    small.putpixel((0, 1), NAVY_BOTTOM_LEFT)
    small.putpixel((1, 1), NAVY_BOTTOM_RIGHT)
    return small.resize((W, H), Image.Resampling.BICUBIC)


def add_glow(base: Image.Image) -> None:
    """Soft green/blue glows on the right side."""
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((1120, 80, 1540, 400), fill=(37, 211, 102, 18))
    gd.ellipse((1230, 120, 1470, 340), fill=(37, 211, 102, 14))
    gd.ellipse((900, -160, 1400, 220), fill=(56, 132, 255, 14))
    glow = glow.filter(ImageFilter.GaussianBlur(45))
    base.alpha_composite(glow)


def add_flow_lines(base: Image.Image) -> None:
    """Thin pipeline/flow curves with nodes."""
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    random.seed(7)

    for i in range(7):
        y0 = 70 + i * 44 + random.randint(-8, 8)
        y1 = y0 + random.randint(-36, 36)
        y2 = y1 + random.randint(-28, 28)
        points = []
        for x in range(240, 1561, 20):
            t = (x - 240) / (1561 - 240)
            y = (1 - t) ** 2 * y0 + 2 * (1 - t) * t * y1 + t**2 * y2
            points.append((x, y))
        alpha = 20 + i * 4
        d.line(points, fill=(*LINE, alpha), width=1)

        # Nodes at the end of some lines
        if i in (2, 4, 6):
            nx, ny = points[-1]
            color = (*GREEN, 160) if i == 4 else (*LINE, 90)
            r = 3 if i != 4 else 4
            d.ellipse((nx - r, ny - r, nx + r, ny + r), fill=color)

    base.alpha_composite(overlay)


def add_pipeline_graphic(base: Image.Image) -> None:
    """Abstract chat/pipeline motif on the right."""
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)

    # Concentric ring
    cx, cy = 1340, 198
    for radius, alpha, width in ((112, 40, 2), (86, 60, 1), (62, 80, 1)):
        d.ellipse(
            (cx - radius, cy - radius, cx + radius, cy + radius),
            outline=(*GREEN, alpha),
            width=width,
        )

    # Chat bubble outline
    d.rounded_rectangle(
        (cx - 118, cy - 58, cx + 118, cy + 58),
        radius=30,
        outline=(*GREEN, 150),
        width=2,
    )
    d.polygon(
        [(cx - 60, cy + 58), (cx - 30, cy + 58), (cx - 62, cy + 92)],
        fill=(*GREEN, 150),
    )

    # Message lines inside the bubble
    d.rounded_rectangle((cx - 84, cy - 30, cx + 20, cy - 27), radius=2, fill=(*WHITE, 130))
    d.rounded_rectangle((cx - 84, cy - 12, cx + 58, cy - 9), radius=2, fill=(*WHITE, 90))
    d.rounded_rectangle((cx - 84, cy + 6, cx + 34, cy + 9), radius=2, fill=(*WHITE, 70))

    # Satellite nodes + connectors
    nodes = [
        (1168, 100, 6, 90),
        (1478, 104, 5, 80),
        (1500, 286, 6, 100),
        (1178, 306, 5, 80),
        (1108, 202, 4, 70),
    ]
    for nx, ny, r, alpha in nodes:
        d.line([(cx, cy), (nx, ny)], fill=(*LINE, 55), width=1)
        d.ellipse((nx - r, ny - r, nx + r, ny + r), fill=(*GREEN, alpha))

    # Small floating dots
    random.seed(11)
    for _ in range(26):
        x = random.randint(1080, 1560)
        y = random.randint(30, 366)
        r = random.choice((1, 1, 1, 2))
        d.ellipse((x - r, y - r, x + r, y + r), fill=(*WHITE, random.randint(20, 60)))

    base.alpha_composite(overlay)


def draw_text(base: Image.Image) -> None:
    d = ImageDraw.Draw(base)
    f_title = ImageFont.truetype(FONT_BOLD, 46)
    f_stack = ImageFont.truetype(FONT_REGULAR, 26)
    f_tag = ImageFont.truetype(FONT_REGULAR, 21)
    f_small = ImageFont.truetype(FONT_SEMIBOLD, 14)

    x = 300
    y = 82

    d.text((x, y), "FULL-STACK DEVELOPER", font=f_title, fill=WHITE)

    # Thin green rule
    d.rounded_rectangle((x + 2, y + 72, x + 92, y + 76), radius=2, fill=GREEN)

    d.text((x, y + 94), "React.js   ·   Python   ·   FastAPI", font=f_stack, fill=MUTED)

    d.text(
        (x, y + 142),
        "Building WhatsApp-first CRM & business automation",
        font=f_tag,
        fill=SOFT,
    )

    d.text((x, y + 196), "CHENNAI, INDIA", font=f_small, fill=(125, 143, 163))


def main() -> None:
    base = gradient().convert("RGBA")
    add_glow(base)
    add_flow_lines(base)
    add_pipeline_graphic(base)
    draw_text(base)

    # Very subtle vignette on the right so the graphic does not fight the text
    vignette = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    vd = ImageDraw.Draw(vignette)
    vd.rectangle((0, 0, 1080, H), fill=(0, 0, 0, 0))
    vd.rectangle((1080, 0, W, H), fill=(5, 10, 20, 26))
    vignette = vignette.filter(ImageFilter.GaussianBlur(50))
    base.alpha_composite(vignette)

    base.convert("RGB").save(OUT, "PNG", optimize=True)
    print(f"Saved {OUT} ({W}x{H})")


if __name__ == "__main__":
    main()
