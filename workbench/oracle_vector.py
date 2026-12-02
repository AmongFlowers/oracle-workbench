"""Persistent, versioned quadratic glyph contours shared by SVG and TrueType."""

from hashlib import sha256
from pathlib import Path
from uuid import uuid4
import xml.etree.ElementTree as ET

import cv2
import numpy as np
from PIL import Image
from fontTools.svgLib.path import parse_path
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.transformPen import TransformPen


VECTOR_VERSION = "quadratic-native-1"


def ensure_vector(png):
    png = Path(png)
    svg = png.with_suffix(".svg")
    digest = sha256(png.read_bytes()).hexdigest()
    if svg.exists():
        try:
            root = ET.parse(svg).getroot()
            if root.get("data-source-sha256") == digest and root.get("data-tracer") == VECTOR_VERSION:
                return svg
        except (ET.ParseError, OSError):
            pass
    with Image.open(png) as image:
        mask = (np.asarray(image.convert("L")) < 128).astype(np.uint8)
    contours, _ = cv2.findContours(mask, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
    commands = []
    for contour in contours:
        if abs(cv2.contourArea(contour)) < 3:
            continue
        points = cv2.approxPolyDP(contour, 0.65, True).reshape(-1, 2).astype(float)
        if len(points) < 3:
            continue
        # Limit rounding to 1.5 source pixels so long segments keep their shape.
        entries, exits = [], []
        for index, point in enumerate(points):
            previous = points[index - 1] - point
            following = points[(index + 1) % len(points)] - point
            entries.append(point + previous * min(0.5, 1.5 / max(1, np.linalg.norm(previous))))
            exits.append(point + following * min(0.5, 1.5 / max(1, np.linalg.norm(following))))
        start = exits[-1]
        commands.append(f"M {start[0]:g} {start[1]:g}")
        for index, point in enumerate(points):
            entry, end = entries[index], exits[index]
            commands.append(f"L {entry[0]:g} {entry[1]:g}")
            commands.append(f"Q {point[0]:g} {point[1]:g} {end[0]:g} {end[1]:g}")
        commands.append("Z")
    if not commands:
        raise ValueError(f"{png.name} 没有可用轮廓")
    path_data = " ".join(commands)
    pen = BoundsPen(None)
    parse_path(path_data, pen)
    x0, y0, x1, y1 = pen.bounds
    width, height = x1 - x0, y1 - y0
    root = ET.Element("svg", {
        "xmlns": "http://www.w3.org/2000/svg", "width": f"{width:g}", "height": f"{height:g}",
        "viewBox": f"{x0:g} {y0:g} {width:g} {height:g}",
        "data-source-sha256": digest, "data-tracer": VECTOR_VERSION,
    })
    ET.SubElement(root, "path", {"d": path_data, "fill": "#000", "fill-rule": "nonzero"})
    temporary = svg.with_name(f".{svg.name}.{uuid4().hex}.tmp")
    try:
        ET.ElementTree(root).write(temporary, encoding="utf-8", xml_declaration=True)
        temporary.replace(svg)
    finally:
        temporary.unlink(missing_ok=True)
    return svg


def vector_path(source):
    source = Path(source)
    svg = source if source.suffix.lower() == ".svg" else ensure_vector(source)
    root = ET.parse(svg).getroot()
    paths = [node.get("d", "") for node in root.iter() if node.tag.split("}")[-1] == "path"]
    data = " ".join(paths)
    bounds = BoundsPen(None)
    parse_path(data, bounds)
    if bounds.bounds is None:
        raise ValueError(f"{svg.name} 没有可用轮廓")
    return svg, data, bounds.bounds


def draw_vector(source, pen, glyph_scale=1.2):
    _, data, (x0, y0, x1, y1) = vector_path(source)
    scale = 0.82 * glyph_scale * 1000 / max(x1 - x0, y1 - y0)
    transform = (scale, 0, 0, -scale, 500 - (x0 + x1) * scale / 2,
                 500 + (y0 + y1) * scale / 2)
    parse_path(data, TransformPen(pen, transform))
