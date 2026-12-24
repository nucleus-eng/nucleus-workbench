"""Draws the Nucleus Bench app icon and writes packaging/icon/.

The Nucleus ring (a circle of small marks) on the brand
green, in the rounded-square shape macOS app icons use. Run it with any
Python that has Pillow:

    python3 packaging/make_icon.py

It writes nucleus-bench-1024.png, favicon.png (in app/web/) and, on macOS,
nucleus-bench.icns (via iconutil).
"""
import math
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

HERE = Path(__file__).resolve().parent
OUT_DIR = HERE / "icon"
WEB_DIR = HERE.parent / "app" / "web"

GREEN_DARK = (0, 80, 43)      # --accent-hover
GREEN = (0, 104, 55)          # --accent, the brand green
GREEN_LIGHT = (18, 133, 74)
PAPER = (246, 245, 240)
RING = (214, 224, 214)

SIZE = 1024
SCALE = 4  # draw at 4x, then shrink, for smooth edges


def squircle_mask(size: int, margin: int, radius: int) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (margin, margin, size - margin, size - margin), radius=radius, fill=255
    )
    return mask


def draw_icon() -> Image.Image:
    s = SIZE * SCALE
    margin = 100 * SCALE            # macOS leaves room around the tile
    tile = s - 2 * margin
    radius = int(tile * 0.225)

    # Tile: vertical gradient of the brand green.
    gradient = Image.new("RGB", (1, s))
    for y in range(s):
        t = y / (s - 1)
        gradient.putpixel((0, y), tuple(round(GREEN_LIGHT[i] * (1 - t) + GREEN_DARK[i] * t) for i in range(3)))
    base = gradient.resize((s, s))
    canvas = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    mask = squircle_mask(s, margin, radius)

    # Soft drop shadow under the tile.
    shadow = Image.new("L", (s, s), 0)
    shadow.paste(mask.point(lambda v: v * 0.35), (0, 14 * SCALE))
    shadow = shadow.filter(ImageFilter.GaussianBlur(18 * SCALE))
    canvas.paste(Image.new("RGBA", (s, s), (0, 0, 0, 255)), (0, 0), shadow)
    canvas.paste(base, (0, 0), mask)

    d = ImageDraw.Draw(canvas)
    cx = cy = s // 2

    # The Nucleus mark: a ring of small marks, in the pale colour.
    r = int(tile * 0.31)
    count = 44
    dot = int(tile * 0.021)
    for i in range(count):
        angle = 2 * math.pi * i / count
        x, y = cx + r * math.cos(angle), cy + r * math.sin(angle)
        d.ellipse((x - dot, y - dot, x + dot, y + dot), fill=PAPER)

    return canvas.resize((SIZE, SIZE), Image.LANCZOS)


def main() -> None:
    OUT_DIR.mkdir(exist_ok=True)
    icon = draw_icon()
    icon.save(OUT_DIR / "nucleus-bench-1024.png")

    # A favicon needs to read at 32 px, so it is the tile without the shadow margin.
    bbox = icon.getbbox()
    icon.crop((100, 100, SIZE - 100, SIZE - 100)).resize((128, 128), Image.LANCZOS).save(WEB_DIR / "favicon.png")

    if sys.platform != "darwin":
        print("not macOS: skipped the .icns")
        return
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "nucleus-bench.iconset"
        iconset.mkdir()
        for base in (16, 32, 128, 256, 512):
            icon.resize((base, base), Image.LANCZOS).save(iconset / f"icon_{base}x{base}.png")
            icon.resize((base * 2, base * 2), Image.LANCZOS).save(iconset / f"icon_{base}x{base}@2x.png")
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(OUT_DIR / "nucleus-bench.icns")], check=True)
    print("wrote", OUT_DIR / "nucleus-bench.icns")


if __name__ == "__main__":
    main()
