import json
import os
import sys
import tempfile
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

    def test_pill_does_not_cover_adjacent_words(self):
        base = video._render_tiktok_subtitle_image(
            "STOP MARAHIN MEREKA", video_width=720, font_size=48
        )
        lit = video._render_tiktok_subtitle_image(
            "STOP MARAHIN MEREKA", video_width=720, font_size=48, highlight_idx=1
        )
        rgb = lit[:, :, :3].astype(int)
        pill_cols = set(
            np.where(np.any(np.all(np.abs(rgb - PILL_RGB) < 10, axis=-1), axis=0))[0]
        )
        base_opaque_cols = np.where(np.any(base[:, :, 3] > 200, axis=0))[0]
        # split base columns into per-word clusters at gaps wider than 1px
        clusters = np.split(
            base_opaque_cols, np.where(np.diff(base_opaque_cols) > 1)[0] + 1
        )
        self.assertEqual(len(clusters), 3)  # three words, three clusters
        self.assertTrue(pill_cols.isdisjoint(clusters[0]))   # STOP untouched
        self.assertTrue(pill_cols.isdisjoint(clusters[-1]))  # MEREKA untouched


class TestComputeWordWindows(unittest.TestCase):
    def test_fallback_proportional_to_word_length(self):
        # "AB" (2 chars) + "CDEF" (4 chars) over 3.0s -> 1.0s / 2.0s
        windows = video._compute_word_windows("AB CDEF", 10.0, 13.0, None)
        self.assertEqual(len(windows), 2)
        self.assertAlmostEqual(windows[0][0], 0.0)
        self.assertAlmostEqual(windows[0][1], 1.0)
        self.assertAlmostEqual(windows[1][0], 1.0)
        self.assertAlmostEqual(windows[1][1], 3.0)

    def test_sidecar_words_make_contiguous_windows(self):
        sidecar = [
            {"w": "STOP", "start": 10.0, "end": 10.3},
            {"w": "MARAHIN", "start": 10.5, "end": 11.0},
            {"w": "MEREKA", "start": 11.2, "end": 11.8},
        ]
        windows = video._compute_word_windows(
            "STOP MARAHIN MEREKA", 10.0, 12.0, sidecar
        )
        # first window starts at 0; each window ends where the next starts
        # (pill holds through inter-word gaps); last window ends at duration
        self.assertAlmostEqual(windows[0][0], 0.0)
        self.assertAlmostEqual(windows[0][1], 0.5)
        self.assertAlmostEqual(windows[1][0], 0.5)
        self.assertAlmostEqual(windows[1][1], 1.2)
        self.assertAlmostEqual(windows[2][1], 2.0)

    def test_sidecar_word_mismatch_falls_back(self):
        sidecar = [
            {"w": "WRONG", "start": 10.0, "end": 10.5},
            {"w": "WORDS", "start": 10.5, "end": 11.0},
        ]
        windows = video._compute_word_windows("AB CDEF", 10.0, 13.0, sidecar)
        self.assertAlmostEqual(windows[0][1], 1.0)  # proportional fallback

    def test_sidecar_count_mismatch_falls_back(self):
        sidecar = [{"w": "AB", "start": 10.0, "end": 10.5}]
        windows = video._compute_word_windows("AB CDEF", 10.0, 13.0, sidecar)
        self.assertEqual(len(windows), 2)
        self.assertAlmostEqual(windows[0][1], 1.0)

    def test_empty_phrase(self):
        self.assertEqual(video._compute_word_windows("  ", 0.0, 1.0, None), [])

    def test_out_of_order_sidecar_starts_are_clamped_monotonic(self):
        sidecar = [
            {"w": "AB", "start": 10.0, "end": 10.4},
            {"w": "CD", "start": 11.5, "end": 11.9},
            {"w": "EF", "start": 10.8, "end": 11.2},  # out of order
        ]
        windows = video._compute_word_windows("AB CD EF", 10.0, 12.0, sidecar)
        starts = [w[0] for w in windows]
        self.assertEqual(starts, sorted(starts))
        for start, end in windows:
            self.assertGreaterEqual(end, start)

    def test_zero_or_negative_duration_is_clamped(self):
        windows = video._compute_word_windows("AB CD", 5.0, 5.0, None)
        self.assertEqual(len(windows), 2)
        for start, end in windows:
            self.assertGreaterEqual(end, start)
        self.assertAlmostEqual(windows[-1][1], 0.01)


class TestLoadWordTimings(unittest.TestCase):
    def test_loads_sidecar_keyed_by_phrase_idx(self):
        data = [
            {"phrase_idx": 1, "words": [{"w": "A", "start": 0.0, "end": 0.5}]},
            {"phrase_idx": 3, "words": [{"w": "B", "start": 2.0, "end": 2.5}]},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            srt = os.path.join(tmp, "subtitle.srt")
            with open(os.path.join(tmp, "subtitle.words.json"), "w") as f:
                json.dump(data, f)
            timings = video._load_word_timings(srt)
        self.assertIn(1, timings)
        self.assertIn(3, timings)
        self.assertNotIn(2, timings)

    def test_missing_sidecar_returns_empty(self):
        self.assertEqual(video._load_word_timings("/nonexistent/subtitle.srt"), {})

    def test_corrupt_sidecar_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            srt = os.path.join(tmp, "subtitle.srt")
            with open(os.path.join(tmp, "subtitle.words.json"), "w") as f:
                f.write("not json{{{")
            self.assertEqual(video._load_word_timings(srt), {})


class TestBuildKaraokeClip(unittest.TestCase):
    def test_clip_switches_highlight_over_time(self):
        item = ((0.0, 1.5), "STOP MARAHIN MEREKA")
        sidecar = [
            {"w": "STOP", "start": 0.0, "end": 0.4},
            {"w": "MARAHIN", "start": 0.4, "end": 1.0},
            {"w": "MEREKA", "start": 1.0, "end": 1.5},
        ]
        clip = video._build_karaoke_subtitle_clip(
            item, video_width=720, font_size=48, sidecar_words=sidecar
        )
        self.assertIsNotNone(clip)
        self.assertAlmostEqual(clip.duration, 1.5)
        f_word1 = clip.get_frame(0.1)
        f_word2 = clip.get_frame(0.6)
        f_word3 = clip.get_frame(1.2)
        self.assertFalse(np.array_equal(f_word1, f_word2))
        self.assertFalse(np.array_equal(f_word2, f_word3))
        # every frame contains the pill (RGB only; mask is separate)
        for frame in (f_word1, f_word2, f_word3):
            close = np.all(np.abs(frame.astype(int) - PILL_RGB) < 10, axis=-1)
            self.assertTrue(bool(np.any(close)))
        # mask exists and is non-trivial
        self.assertIsNotNone(clip.mask)
        m = clip.mask.get_frame(0.1)
        self.assertGreater(float(m.max()), 0.5)

    def test_clip_without_sidecar_uses_estimation(self):
        item = ((0.0, 2.0), "STOP MARAHIN MEREKA")
        clip = video._build_karaoke_subtitle_clip(
            item, video_width=720, font_size=48, sidecar_words=None
        )
        self.assertIsNotNone(clip)
        self.assertFalse(
            np.array_equal(clip.get_frame(0.05), clip.get_frame(1.9))
        )

    def test_empty_phrase_returns_none(self):
        self.assertIsNone(
            video._build_karaoke_subtitle_clip(
                ((0.0, 1.0), "   "), video_width=720, font_size=48
            )
        )


if __name__ == "__main__":
    unittest.main()
