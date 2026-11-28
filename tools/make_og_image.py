"""Draw the Open Graph card for the DataPilot-MCP site.

Social platforms do not render SVG previews, so the og:image has to be a
raster. This redraws the logo mark from site/logo.svg at 4x and downsamples,
which gives clean edges without needing an SVG rasteriser.
"""
import math
import os
from PIL import Image, ImageDraw, ImageFont

W, H = 1200, 630
SS = 4  # supersample factor

BLUE_HI = (27, 110, 243)
BLUE_LO = (10, 79, 191)
WHITE = (255, 255, 255)
GOLD = (255, 211, 61)

OUT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "site", "og.png"
)


def gradient(w, h):
    """Diagonal brand gradient, built small and scaled up for smoothness."""
    small = Image.new("RGB", (64, 64))
    px = small.load()
    for y in range(64):
        for x in range(64):
            t = (x / 63 + y / 63) / 2
            px[x, y] = tuple(
                round(BLUE_HI[i] + (BLUE_LO[i] - BLUE_HI[i]) * t) for i in range(3)
            )
    return small.resize((w, h), Image.BICUBIC)


def font(size, bold=False):
    names = (
        ["segoeuib.ttf", "seguisb.ttf", "arialbd.ttf"]
        if bold
        else ["segoeui.ttf", "arial.ttf"]
    )
    for n in names:
        p = os.path.join(r"C:\Windows\Fonts", n)
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


def draw_mark(d, ox, oy, scale):
    """Redraw logo.svg's cylinder + compass needle. Logo space is 64x64."""

    def P(x, y):
        return (ox + x * scale, oy + y * scale)

    def box(x0, y0, x1, y1):
        return [P(x0, y0), P(x1, y1)]

    lw = max(1, round(3.2 * scale))

    # Cylinder: filled top cap, two sides, and two bottom-half arcs.
    d.ellipse(box(17, 14.4, 47, 25.6), fill=WHITE)
    d.line([P(17, 20), P(17, 44)], fill=WHITE, width=lw)
    d.line([P(47, 20), P(47, 44)], fill=WHITE, width=lw)
    d.arc(box(17, 38.4, 47, 49.6), 0, 180, fill=WHITE, width=lw)
    d.arc(box(17, 26.4, 47, 37.6), 0, 180, fill=WHITE, width=lw)

    # Compass needle, rotated 34 degrees clockwise about the centre.
    th = math.radians(34)
    cx = cy = 32

    def rot(x, y):
        dx, dy = x - cx, y - cy
        return P(
            cx + dx * math.cos(th) - dy * math.sin(th),
            cy + dx * math.sin(th) + dy * math.cos(th),
        )

    d.polygon([rot(32, 20.5), rot(36, 32), rot(32, 43.5)], fill=GOLD)
    d.polygon([rot(32, 20.5), rot(28, 32), rot(32, 43.5)], fill=WHITE)
    r = 2.6 * scale
    hub = P(32, 32)
    d.ellipse(
        [hub[0] - r, hub[1] - r, hub[0] + r, hub[1] + r],
        fill=BLUE_LO,
        outline=WHITE,
        width=max(1, round(1.4 * scale)),
    )


def main():
    img = gradient(W * SS, H * SS)
    d = ImageDraw.Draw(img)

    # Logo mark on the left.
    mark_px = 232 * SS
    draw_mark(d, 96 * SS, (H // 2) * SS - mark_px // 2, mark_px / 64)

    img = img.resize((W, H), Image.LANCZOS)
    d = ImageDraw.Draw(img)

    x = 392
    f_title = font(78, bold=True)
    f_tag = font(33)
    f_foot = font(25)

    d.text((x, 212), "DataPilot-MCP", font=f_title, fill=WHITE)
    d.text(
        (x, 318),
        "Point an AI agent at a database",
        font=f_tag,
        fill=(226, 238, 255),
    )
    d.text((x, 360), "without giving it the keys.", font=f_tag, fill=(226, 238, 255))

    foot = "Read-only SQL  ·  SQLite + PostgreSQL  ·  MCP Registry verified"
    d.text((x, 428), foot, font=f_foot, fill=(186, 212, 252))

    img.save(OUT, "PNG", optimize=True)
    print(OUT, os.path.getsize(OUT), "bytes")


if __name__ == "__main__":
    main()
