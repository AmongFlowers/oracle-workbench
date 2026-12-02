"""Build a TrueType font from reviewed glyph images."""

from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import shutil
import numpy as np
from fontTools.pens.basePen import BasePen
from fontTools.svgLib.path import parse_path
from oracle_vector import draw_vector, vector_path
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from PIL import Image
from PIL import ImageDraw


GLYPH_SCALE = 1.20


def trace(path, glyph_scale=GLYPH_SCALE):
    pen = TTGlyphPen(None)
    draw_vector(path, pen, glyph_scale)
    glyph = pen.glyph()
    if not glyph.numberOfContours:
        raise ValueError(f"{path.name} 没有可用轮廓")
    glyph.recalcBounds(None)
    return glyph


class RasterPen(BasePen):
    """Flatten vector curves only for raster output, never for SVG or TTF."""

    def __init__(self, scale, x0, y0):
        super().__init__(None)
        self.scale, self.x0, self.y0 = scale, x0, y0
        self.polygons = []
        self.points = []

    def _point(self, point):
        return ((point[0] - self.x0) * self.scale, (point[1] - self.y0) * self.scale)

    def _moveTo(self, point):
        self.points = [self._point(point)]

    def _lineTo(self, point):
        self.points.append(self._point(point))

    def _qCurveToOne(self, control, end):
        start = self._getCurrentPoint()
        # Sample at subpixel intervals for antialiased image output.
        length = sum(np.linalg.norm(np.asarray(b) - a) for a, b in ((start, control), (control, end)))
        steps = max(2, int(length * self.scale / 2) + 1)
        for t in np.linspace(0, 1, steps + 1)[1:]:
            point = tuple((1-t)**2 * a + 2*(1-t)*t*b + t*t*c for a,b,c in zip(start, control, end))
            self.points.append(self._point(point))

    def _closePath(self):
        self.polygons.append(self.points)

    def _endPath(self):
        self._closePath()


def export_image(path, destination, image_format="svg", pixels=1000, glyph_scale=GLYPH_SCALE):
    """Export the persisted vector master, or render it at the requested size."""
    svg, data, (x0, y0, x1, y1) = vector_path(path)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    image_format = image_format.lower()
    if image_format == "svg":
        if destination.resolve() != svg.resolve():
            shutil.copyfile(svg, destination)
        return
    if image_format not in {"png", "jpg", "jpeg"}:
        raise ValueError(f"不支持的图片格式：{image_format}")
    if not 128 <= pixels <= 4096:
        raise ValueError("图片像素请输入 128 到 4096。")
    width, height = x1-x0, y1-y0
    scale = (pixels - 1) / max(width, height)
    output_size = (max(1, round(width*scale)+1), max(1, round(height*scale)+1))
    supersample = 2
    pen = RasterPen(scale * supersample, x0, y0)
    parse_path(data, pen)
    mask = Image.new("L", tuple(side * supersample for side in output_size), 0)
    for polygon in pen.polygons:
        contour = Image.new("L", mask.size, 0)
        ImageDraw.Draw(contour).polygon(polygon, fill=255)
        mask = Image.fromarray(np.bitwise_xor(np.asarray(mask), np.asarray(contour)))
    mask = mask.resize(output_size, Image.Resampling.LANCZOS)
    image = Image.new("RGB", output_size, "white")
    image.paste("black", mask=mask)
    if image_format in {"jpg", "jpeg"}:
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
