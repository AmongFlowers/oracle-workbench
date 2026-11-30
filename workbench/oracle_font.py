"""Build a TrueType font from reviewed glyph images."""

from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from PIL import Image
from PIL import ImageDraw


GLYPH_SCALE = 1.20


def outline_polygons(path, glyph_scale=GLYPH_SCALE):
    with Image.open(path) as image:
        mask = (np.asarray(image.convert("L").resize((1000, 1000))) < 128).astype(np.uint8)
    contours, _ = cv2.findContours(mask, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
    polygons = []
    for contour in contours:
        if abs(cv2.contourArea(contour)) < 3:
            continue
        polygon = cv2.approxPolyDP(contour, 0.7, True).reshape(-1, 2)
        if len(polygon) < 3:
            continue
        points = [
            (round(500 + (x - 500) * glyph_scale), round((849 - y) * glyph_scale))
            for x, y in polygon
        ]
        polygons.append(points)
    if not polygons:
        raise ValueError(f"{path.name} 没有可用轮廓")
    all_points = [point for polygon in polygons for point in polygon]
    min_x = min(point[0] for point in all_points)
    max_x = max(point[0] for point in all_points)
    min_y = min(point[1] for point in all_points)
    max_y = max(point[1] for point in all_points)
    x_shift = 500 - (min_x + max_x) / 2
    y_shift = 500 - (min_y + max_y) / 2
    return [[(round(x + x_shift), round(y + y_shift)) for x, y in polygon] for polygon in polygons]


def trace(path, glyph_scale=GLYPH_SCALE):
    polygons = outline_polygons(path, glyph_scale)
    pen = TTGlyphPen(None)
    for points in polygons:
        pen.moveTo(points[0])
        for point in points[1:]:
            pen.lineTo(point)
        pen.closePath()
    glyph = pen.glyph()
    if not glyph.numberOfContours:
        raise ValueError(f"{path.name} 没有可用轮廓")
    glyph.recalcBounds(None)
    return glyph


def export_image(path, destination, image_format="svg", pixels=1000, glyph_scale=GLYPH_SCALE):
    """Export one reviewed glyph as SVG, PNG, or JPG."""
    polygons = outline_polygons(path, glyph_scale)
    all_points = [point for polygon in polygons for point in polygon]
    min_x = min(x for x, _ in all_points)
    max_x = max(x for x, _ in all_points)
    min_y = min(1000 - y for _, y in all_points)
    max_y = max(1000 - y for _, y in all_points)
    width = max(1, max_x - min_x)
    height = max(1, max_y - min_y)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    image_format = image_format.lower()
    if image_format == "svg":
        path_data = []
        for polygon in polygons:
            x, y = polygon[0]
            commands = [f"M {x - min_x} {1000 - y - min_y}"]
            commands.extend(f"L {x - min_x} {1000 - y - min_y}" for x, y in polygon[1:])
            commands.append("Z")
            path_data.append(" ".join(commands))
        svg = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}">\n'
            f'<path d="{" ".join(path_data)}" fill="#000" fill-rule="evenodd"/>\n'
            '</svg>\n'
        )
        destination.write_text(svg, encoding="utf-8")
        return
    if image_format not in {"png", "jpg", "jpeg"}:
        raise ValueError(f"不支持的图片格式：{image_format}")
    if not 128 <= pixels <= 4096:
        raise ValueError("图片像素请输入 128 到 4096。")
    scale = (pixels - 1) / max(width, height)
    output_width = max(1, round(width * scale) + 1)
    output_height = max(1, round(height * scale) + 1)
    mask = Image.new("L", (output_width, output_height), 0)
    points = [[(round((x - min_x) * scale), round((1000 - y - min_y) * scale)) for x, y in polygon]
              for polygon in polygons]
    for polygon in points:
        contour = Image.new("L", (output_width, output_height), 0)
        ImageDraw.Draw(contour).polygon(polygon, fill=255)
        mask = Image.fromarray(np.bitwise_xor(np.asarray(mask), np.asarray(contour)))
    image = Image.new("RGB", (output_width, output_height), "white")
    image.paste("black", mask=mask)
    if image_format == "jpeg":
        image_format = "jpg"
    if image_format == "jpg":
        image.save(destination, format="JPEG", quality=95)
    else:
        image.save(destination, format="PNG")


def build_font(rows, family, destination, glyph_scale=GLYPH_SCALE):
    """Map the chosen modern characters to traced oracle glyphs."""
    outlines = {}
    for char, path in rows:
        if len(char) != 1 or not char.isprintable() or char.isspace():
            raise ValueError(f"{path.name} 的输入字须为一个字符")
        code = ord(char)
        if code in outlines:
            raise ValueError(f"输入字「{char}」重复，请调整映射或只确认其中一个字形")
        glyph = trace(path, glyph_scale)
        outlines[code] = glyph, (1000, glyph.xMin)
    write_font(outlines, family, destination)


def merge_fonts(series_fonts, family, destination):
    originals = []
    for series, path in series_fonts:
        with TTFont(path) as font:
            if "glyf" not in font or font["head"].unitsPerEm != 1000:
                raise ValueError(f"{path.name} 不是工作台导出的兼容字体")
            for code, name in sorted(font.getBestCmap().items()):
                if code == 32:
                    continue
                glyph = font["glyf"][name]
                if glyph.isComposite():
                    raise ValueError(f"{path.name} 包含不支持的复合字形")
                originals.append((series, code, glyph, font["hmtx"][name]))
    used_codes = {code for _, code, _, _ in originals}
    private_codes = (code for code in range(0xE000, 0xF900) if code not in used_codes)
    outlines, mapping = {}, []
    for series, code, glyph, metrics in originals:
        output_code = code if code not in outlines else next(private_codes, None)
        if output_code is None:
            raise ValueError("重复字形过多，私用区已满。")
        outlines[output_code] = glyph, metrics
        mapping.append({
            "系列": series, "原输入字": chr(code), "总字体输入字": chr(output_code),
            "Unicode": f"U+{output_code:04X}",
        })
    write_font(outlines, family, destination)
    return mapping


def write_font(outlines, family, destination):
    family_id = sha256(family.encode("utf-8")).hexdigest()[:12]
    ps_name = f"OracleWorkbench-{family_id}"
    glyphs = {name: TTGlyphPen(None).glyph() for name in (".notdef", "space")}
    metrics = {".notdef": (1000, 0), "space": (500, 0)}
    cmap = {32: "space"}
    for code, (glyph, spacing) in outlines.items():
        name = f"uni{code:04X}"
        glyphs[name] = glyph
        metrics[name] = spacing
        cmap[code] = name
    builder = FontBuilder(1000, isTTF=True)
    builder.setupGlyphOrder(list(glyphs))
    builder.setupCharacterMap(cmap)
    builder.setupGlyf(glyphs)
    builder.setupHorizontalMetrics(metrics)
    builder.setupHorizontalHeader(ascent=1000, descent=0)
    builder.setupNameTable({
        "familyName": family, "styleName": "Regular", "fullName": family,
        "uniqueFontIdentifier": f"{ps_name};Version 1.1",
        "psName": ps_name, "version": "Version 1.1",
    })
    # These fonts cover a curated set of Chinese characters. Advertise their
    # Simplified Chinese repertoire to applications filtering East Asian fonts.
    has_chinese = any(0x3400 <= code <= 0x9FFF for code in outlines)
    builder.setupOS2(
        sTypoAscender=1000, sTypoDescender=0, usWinAscent=1000, usWinDescent=0,
        usWeightClass=400, usWidthClass=5, fsSelection=0x40,
        ulCodePageRange1=(1 << 18) if has_chinese else 0,
    )
    builder.font["head"].fontRevision = 1.1
    builder.setupPost()
    # Office applications on Windows and macOS use different preferred name
    # records. Keep Chinese names for Chinese locales and an ASCII fallback
    # for systems that cannot display or resolve a Chinese family name.
    english_family = f"Oracle Bone Font {family_id}"
    name_table = builder.font["name"]
    for name_id, chinese, english in (
        (1, family, english_family),
        (4, family, english_family),
        (16, family, english_family),
    ):
        name_table.setName(chinese, name_id, 3, 1, 0x804)
        name_table.setName(english, name_id, 3, 1, 0x409)
    for name_id in (2, 17):
        name_table.setName("常规体", name_id, 3, 1, 0x804)
        name_table.setName("Regular", name_id, 3, 1, 0x409)
    name_table.setName(ps_name, 6, 3, 1, 0x409)
    destination = Path(destination)
    temporary = destination.with_name(f".{destination.name}.{uuid4().hex}.tmp")
    try:
        builder.save(temporary)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
