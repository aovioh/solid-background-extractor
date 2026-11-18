"""Small observable matting checks; no downloaded model or local artwork needed."""
import sys
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from bootstrap import activate_paths
activate_paths()
from fur_matte import matte
from layers import local_matte, compose_patch


def scene(white=False):
    size, factor = 320, 4
    layer = Image.new("L", (size * factor, size * factor))
    draw = ImageDraw.Draw(layer)
    center, radius = 160, 83
    draw.ellipse(tuple(v * factor for v in (center-radius, center-radius, center+radius, center+radius)), fill=255)
    rng = np.random.default_rng(42)
    for angle in np.linspace(0, 2*np.pi, 430, endpoint=False):
        start = radius - rng.uniform(2, 10)
        end = radius + rng.uniform(12, 35)
        bend = rng.uniform(-.1, .1)
        points = [(int((center+r*np.cos(a))*factor), int((center+r*np.sin(a))*factor))
                  for r, a in ((start, angle), (end, angle+bend))]
        draw.line(points, fill=int(rng.choice([150, 210, 255])), width=int(rng.choice([3, 4, 5])))
    alpha = np.asarray(layer.resize((size, size), Image.Resampling.LANCZOS), np.float32) / 255
    yy, xx = np.mgrid[:size, :size]
    gradient = 1 + .08 * (xx-center) / radius
    pigment = np.array([170, 103, 47] if not white else [45, 100, 180], np.float32)
    foreground = np.clip(gradient[..., None] * pigment, 0, 255)
    dark = (xx-155)**2 + (yy-158)**2 < 17**2
    foreground[dark] = [2, 2, 1] if not white else [253, 253, 254]
    bg = np.array([255]*3 if white else [0]*3)
    rgb = np.rint(alpha[..., None]*foreground+(1-alpha[..., None])*bg).astype(np.uint8)
    prior = (xx-center)**2 + (yy-center)**2 <= 91**2
    return rgb, alpha, prior, bg


class FurMattingTest(unittest.TestCase):
    def test_fibers_on_black_and_white(self):
        for white in (False, True):
            with self.subTest(white=white):
                rgb, truth, mask, bg = scene(white)
                old_alpha = np.full(mask.shape, 255, np.uint8)
                result, core, support, report = matte(rgb, old_alpha, mask, bg,
                    {"inner_width": 28, "outer_width": 40, "solve_long_side": 320})
                baseline, _, _ = local_matte(rgb, old_alpha, mask, bg, 12, 16)
                edge = ~core & support
                new_error = np.mean(abs(result[..., 3][edge] / 255 - truth[edge]))
                old_error = np.mean(abs(baseline[..., 3][edge] / 255 - truth[edge]))
                self.assertLess(new_error, .12)
                self.assertLess(new_error, old_error * .85, (new_error, old_error))
                self.assertTrue(np.array_equal(result[core, :3], rgb[core]))
                self.assertTrue(np.all(result[core, 3] == 255))
                self.assertFalse(np.any(result[~support, 3]))
                self.assertTrue(np.all(result[result[..., 3] == 0, :3] == 0))
                self.assertLess(report['boundary_reconstruction_p99'], 3)
                print('synthetic', 'white' if white else 'black',
                      'edge alpha MAE', round(float(new_error), 5), 'baseline', round(float(old_error), 5))

    def test_fur_ownership_can_clear_an_old_opaque_gap(self):
        rgb = np.full((4, 4, 3), 80, np.uint8)
        result = np.full((4, 4, 4), 255, np.uint8)
        patch = np.zeros_like(result)
        support = np.ones((4, 4), bool)
        core = np.zeros((4, 4), bool)
        compose_patch(result, patch, support, core, rgb, np.full((4, 4), 255, np.uint8), replace=True)
        self.assertFalse(result.any())

    def test_existing_transparency_is_not_increased(self):
        rgb, _, mask, bg = scene()
        old_alpha = np.full(mask.shape, 110, np.uint8)
        result, *_ = matte(rgb, old_alpha, mask, bg, {'solve_long_side': 256, 'max_iterations': 60})
        self.assertTrue(np.all(result[..., 3] <= old_alpha))

    def test_separate_lettering_does_not_poison_background_calibration(self):
        rgb, _, mask, bg = scene()
        rgb[5:20, 5:80] = 255
        result, _, support, report = matte(rgb, np.full(mask.shape, 255, np.uint8), mask, bg,
                                           {'solve_long_side': 256, 'max_iterations': 60})
        self.assertLess(report['background_noise'], 3)
        self.assertFalse(np.any(result[~support, 3]))

    def test_hidden_rgb_has_no_effect_and_partial_core_recomposes(self):
        rgb, truth, mask, bg = scene()
        old_alpha = np.rint(truth * 255).astype(np.uint8)
        # Supply straight RGB for a known transparent foreground, including
        # arbitrary hidden values in invisible pixels.
        pigment = np.zeros_like(rgb)
        use = truth > 0
        pigment[use] = np.rint(np.clip(rgb[use] / np.maximum(truth[use, None], 1e-6), 0, 255)).astype(np.uint8)
        variant = pigment.copy()
        variant[old_alpha == 0] = [255, 90, 220]
        old_alpha[145:170, 145:170] = 100
        settings = {'solve_long_side': 256, 'max_iterations': 60}
        first, core, _, _ = matte(pigment, old_alpha, mask, bg, settings)
        second, *_ = matte(variant, old_alpha, mask, bg, settings)
        self.assertTrue(np.array_equal(first, second))
        self.assertTrue(np.array_equal(first[core, :3], pigment[core]))
        self.assertTrue(np.array_equal(first[core, 3], old_alpha[core]))


if __name__ == '__main__':
    unittest.main()
