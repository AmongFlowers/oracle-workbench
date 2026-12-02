"""Regression coverage for the persisted PNG -> SVG -> font workflow."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from PIL import Image, ImageDraw
from fontTools.ttLib import TTFont

from oracle_font import build_font, export_image
from oracle_vector import ensure_vector, vector_path


class VectorWorkflowTest(unittest.TestCase):
    def test_shared_master_and_revision(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            png = root / "glyph.png"
            image = Image.new("L", (512, 512), 255)
            draw = ImageDraw.Draw(image)
            draw.ellipse((60, 60, 452, 452), fill=0)
            draw.ellipse((160, 160, 352, 352), fill=255)
            image.save(png)
            svg = ensure_vector(png)
            original = svg.read_bytes()
            stamp = svg.stat().st_mtime_ns
            self.assertIn("Q", vector_path(svg)[1])
            self.assertEqual(ensure_vector(png).stat().st_mtime_ns, stamp)
            export_image(svg, root / "export.svg")
            self.assertEqual(original, (root / "export.svg").read_bytes())
            export_image(svg, root / "export.png", "png", 512)
            with Image.open(root / "export.png") as raster:
                self.assertEqual(max(raster.size), 512)
                self.assertGreater(raster.getpixel((256, 256))[0], 240)
                self.assertLess(raster.getpixel((256, 60))[0], 20)
            # Font generation must work independently of the raster source.
            png.unlink()
            build_font([("日", svg)], "Vector test", root / "test.ttf")
            with TTFont(root / "test.ttf") as font:
                glyph = font["glyf"][font.getBestCmap()[ord("日")]]
                self.assertEqual(glyph.numberOfContours, 2)
                self.assertTrue(any(not flag & 1 for flag in glyph.flags))
                self.assertGreaterEqual(glyph.yMin, 0)
                self.assertLessEqual(glyph.yMax, 1000)
            draw.rectangle((240, 230, 270, 280), fill=0)
            image.save(png)
            self.assertNotEqual(original, ensure_vector(png).read_bytes())
            self.assertFalse(any(root.glob("*.tmp")))


if __name__ == "__main__":
    unittest.main()
