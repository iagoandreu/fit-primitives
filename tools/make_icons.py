"""Generate the two toolbar icon sets.

Each icon is the primitive being fitted, with an orange painted patch across it -
the same orange the brush uses in the viewport, so the button and the tool read as
the same thing. Rendered at 8x and downsampled so it survives 16 px.

    py -3.10 tools/make_icons.py
"""
import math
import os

from PIL import Image, ImageDraw

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   'resources', 'FitPrimitives')

BODY_FILL = (206, 213, 221, 255)
BODY_EDGE = (92, 104, 118, 255)
PAINT = (255, 138, 0, 255)
PAINT_EDGE = (198, 100, 0, 255)
AXIS = (44, 122, 168, 255)


def _ellipse(d, cx, cy, rx, ry, fill, outline, w):
    d.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=fill, outline=outline, width=w)


def cylinder(size):
    S = size * 8
    img = Image.new('RGBA', (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    w = max(1, int(S * 0.022))
    cx = S * 0.5
    rx, ry = S * 0.27, S * 0.10
    top, bot = S * 0.22, S * 0.80

    d.polygon([(cx - rx, top), (cx + rx, top), (cx + rx, bot), (cx - rx, bot)],
              fill=BODY_FILL)
    _ellipse(d, cx, bot, rx, ry, BODY_FILL, BODY_EDGE, w)
    d.line([(cx - rx, top), (cx - rx, bot)], fill=BODY_EDGE, width=w)
    d.line([(cx + rx, top), (cx + rx, bot)], fill=BODY_EDGE, width=w)

    # painted band across the front
    band_t, band_b = S * 0.40, S * 0.60
    d.polygon([(cx - rx, band_t), (cx + rx, band_t), (cx + rx, band_b), (cx - rx, band_b)],
              fill=PAINT)
    d.line([(cx - rx, band_t), (cx + rx, band_t)], fill=PAINT_EDGE, width=max(1, w // 2))
    d.line([(cx - rx, band_b), (cx + rx, band_b)], fill=PAINT_EDGE, width=max(1, w // 2))

    _ellipse(d, cx, top, rx, ry, BODY_FILL, BODY_EDGE, w)
    d.line([(cx, S * 0.06), (cx, S * 0.94)], fill=AXIS, width=w)
    return img


def plane(size):
    S = size * 8
    img = Image.new('RGBA', (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    w = max(1, int(S * 0.022))
    quad = [(S * 0.10, S * 0.58), (S * 0.52, S * 0.30),
            (S * 0.92, S * 0.46), (S * 0.50, S * 0.78)]
    d.polygon(quad, fill=BODY_FILL, outline=BODY_EDGE)
    for i in range(4):
        d.line([quad[i], quad[(i + 1) % 4]], fill=BODY_EDGE, width=w)

    # a painted swathe lying in the plane
    d.polygon([(S * 0.26, S * 0.56), (S * 0.55, S * 0.38),
               (S * 0.76, S * 0.47), (S * 0.47, S * 0.66)], fill=PAINT)

    nx, ny = S * 0.51, S * 0.53
    d.line([(nx, ny), (nx + S * 0.12, ny - S * 0.36)], fill=AXIS, width=w)
    d.polygon([(nx + S * 0.12, ny - S * 0.42), (nx + S * 0.06, ny - S * 0.30),
               (nx + S * 0.19, ny - S * 0.31)], fill=AXIS)
    return img


def main():
    for name, fn in (('cylinder', cylinder), ('plane', plane)):
        folder = os.path.join(OUT, name)
        os.makedirs(folder, exist_ok=True)
        for size in (16, 32, 64):
            img = fn(size).resize((size, size), Image.LANCZOS)
            path = os.path.join(folder, '%dx%d.png' % (size, size))
            img.save(path)
            print('wrote %s' % path)
    # A default set beside them, so a button still gets an icon if a folder is lost.
    os.makedirs(OUT, exist_ok=True)
    for size in (16, 32, 64):
        cylinder(size).resize((size, size), Image.LANCZOS).save(
            os.path.join(OUT, '%dx%d.png' % (size, size)))


if __name__ == '__main__':
    main()
