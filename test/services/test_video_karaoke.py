import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from app.services import video


PILL_RGB = np.array([249, 4, 77])  # #F9044D


def _has_pill_color(arr):
    rgb = arr[:, :, :3].astype(int)
    opaque = arr[:, :, 3] > 200
    close = np.all(np.abs(rgb - PILL_RGB) < 10, axis=-1)
    return bool(np.any(close & opaque))


class TestRenderHighlight(unittest.TestCase):
    def test_no_highlight_has_no_pill(self):
        arr = video._render_tiktok_subtitle_image(
            "STOP MARAHIN MEREKA", video_width=720, font_size=48
        )
        self.assertIsNotNone(arr)
        self.assertFalse(_has_pill_color(arr))

    def test_highlight_draws_pill(self):
        arr = video._render_tiktok_subtitle_image(
            "STOP MARAHIN MEREKA", video_width=720, font_size=48, highlight_idx=1
        )
        self.assertTrue(_has_pill_color(arr))

    def test_variants_share_canvas_size_and_differ(self):
        base = video._render_tiktok_subtitle_image(
            "STOP MARAHIN MEREKA", video_width=720, font_size=48, highlight_idx=0
        )
        other = video._render_tiktok_subtitle_image(
            "STOP MARAHIN MEREKA", video_width=720, font_size=48, highlight_idx=2
        )
        self.assertEqual(base.shape, other.shape)
        self.assertFalse(np.array_equal(base, other))

    def test_out_of_range_highlight_is_ignored(self):
        arr = video._render_tiktok_subtitle_image(
            "STOP MARAHIN", video_width=720, font_size=48, highlight_idx=99
        )
        self.assertIsNotNone(arr)
        self.assertFalse(_has_pill_color(arr))


if __name__ == "__main__":
    unittest.main()
