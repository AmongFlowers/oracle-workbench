#!/usr/bin/env python3
"""Extract the large black oracle-bone glyph from photographed sheets.

This is intentionally conservative: it crops away the explanatory text and
seals first, then keeps only near-black pixels. The resulting PNGs are suitable
as a clean review set before font construction.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp"}


def brush_mask(width, height, strokes):
    """Rasterize the same normalized brush strokes for preview and extraction."""
    mask = np.zeros((height, width), dtype=np.uint8)
    for stroke in strokes:
        radius = max(1, round(stroke["radius"] * min(width, height)))
        points = [(round(x * (width - 1)), round(y * (height - 1))) for x, y in stroke["points"]]
        color = 0 if stroke.get("erase") else 255
        for start, end in zip(points, points[1:]):
            cv2.line(mask, start, end, color, 2 * radius)
        if points:
            cv2.circle(mask, points[0], radius, color, cv2.FILLED)
            cv2.circle(mask, points[-1], radius, color, cv2.FILLED)
    return mask


def ink_mask(roi, threshold):
    # Black brush ink has all channels low. This excludes most red seals and
    # the warm paper texture without relying on a fragile global threshold.
    red = roi[:, :, 0].astype(np.int16) - roi[:, :, 1]
    return ((roi.max(axis=2) < threshold) & (red < 25)).astype(np.uint8) * 255


def auto_mask(roi, threshold):
    mask = ink_mask(roi, threshold)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))

    # Remove tiny dust/noise components. Keep all substantial black components
    # because some glyphs contain intentionally separated strokes.
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    keep = np.zeros(n, dtype=np.uint8)
    for i in range(1, n):
        area = stats[i, cv2.CC_STAT_AREA]
        cx = stats[i, cv2.CC_STAT_LEFT] + stats[i, cv2.CC_STAT_WIDTH] / 2
        # The explanatory calligraphy is on the left; the large oracle glyph
        # occupies the middle/right of the ROI. Keep only substantial marks
        # there, while allowing separated strokes of a glyph.
        if area >= max(80, roi.shape[0] * roi.shape[1] * 0.00001) and cx >= roi.shape[1] * 0.34:
            keep[i] = 255

    # Anchor the extraction on the largest dark component. This removes small
    # dark remnants such as seal edges while retaining nearby detached strokes.
    ids = np.flatnonzero(keep)
    if len(ids):
        main = ids[np.argmax(stats[ids, cv2.CC_STAT_AREA])]
        mx, my, mw, mh = stats[main, :4]
        ex, ey = int(mw * 0.18), int(mh * 0.18)
        for i in ids:
            x, y, cw, ch, _ = stats[i]
            if not (x < mx + mw + ex and x + cw > mx - ex and y < my + mh + ey and y + ch > my - ey):
                keep[i] = 0
    return keep[labels]


def process(src: Path, dst: Path, size: int = 2048, *, strokes=None, threshold=115) -> None:
    with Image.open(src) as original:
        rgb = np.asarray(ImageOps.exif_transpose(original).convert("RGB"))
    h, w = rgb.shape[:2]
    if strokes is None:
        clean = auto_mask(rgb[int(h * 0.14):int(h * 0.82), int(w * 0.24):int(w * 0.84)], threshold)
    else:
        selection = brush_mask(w, h, strokes)
        x, y, width, height = cv2.boundingRect(selection)
        if not width or not height:
            raise ValueError("请先在原图上涂抹要提取的笔画。")
        roi = np.s_[y:y+height, x:x+width]
        clean = ink_mask(rgb[roi], threshold) & selection[roi]

    ys, xs = np.where(clean > 0)
    if len(xs) == 0:
        if strokes is not None:
            raise ValueError("涂抹区域内没有符合阈值的墨迹，请检查选区或调高阈值。")
        raise RuntimeError(f"{src.name} 未找到深色笔画")
    pad = max(30, int(max(xs.max() - xs.min(), ys.max() - ys.min()) * 0.08))
    xa, xb = max(0, xs.min() - pad), min(clean.shape[1], xs.max() + pad + 1)
    ya, yb = max(0, ys.min() - pad), min(clean.shape[0], ys.max() + pad + 1)
    glyph = clean[ya:yb, xa:xb]

    # Place the extracted glyph on a square white canvas for consistent font
    # review and later tracing/import into a font editor.
    gh, gw = glyph.shape
    scale = min((size * 0.82) / gw, (size * 0.82) / gh)
    resized = cv2.resize(glyph, (max(1, round(gw * scale)), max(1, round(gh * scale))), interpolation=cv2.INTER_AREA)
    canvas = np.full((size, size), 255, dtype=np.uint8)
    yy = (size - resized.shape[0]) // 2
    xx = (size - resized.shape[1]) // 2
    # OpenCV mask uses white as foreground; font-review PNGs use black ink on
    # white paper.
    canvas[yy:yy + resized.shape[0], xx:xx + resized.shape[1]] = 255 - resized

    dst.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(canvas, mode="L").save(dst)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("src", type=Path)
    ap.add_argument("dst", type=Path)
    ap.add_argument("--size", type=int, default=2048)
    args = ap.parse_args()
    files = sorted(p for p in args.src.rglob("*") if p.suffix.lower() in IMAGE_EXTS)
    for p in files:
        rel = p.relative_to(args.src).with_suffix(".png")
        process(p, args.dst / rel, args.size)
        print(args.dst / rel)


if __name__ == "__main__":
    main()
