import json
import os
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from app.services import voice


def _cue(content, start_s, end_s):
    return SimpleNamespace(
        content=content,
        start=timedelta(seconds=start_s),
        end=timedelta(seconds=end_s),
    )


class TestAlignCuesToWords(unittest.TestCase):
    def test_clean_one_cue_per_word(self):
        cues = [
            ("Stop", 0.0, 0.3),
            ("marahin", 0.3, 0.8),
            ("mereka", 0.8, 1.2),
        ]
        result = voice._align_cues_to_words("Stop marahin mereka", cues)
        self.assertEqual(
            result,
            [
                {"w": "Stop", "start": 0.0, "end": 0.3},
                {"w": "marahin", "start": 0.3, "end": 0.8},
                {"w": "mereka", "start": 0.8, "end": 1.2},
            ],
        )

    def test_punctuation_in_phrase_is_ignored(self):
        cues = [("Stop", 0.0, 0.3), ("marahin", 0.3, 0.8), ("mereka", 0.8, 1.2)]
        result = voice._align_cues_to_words("Stop, marahin mereka!", cues)
        self.assertIsNotNone(result)
        self.assertEqual([w["w"] for w in result], ["Stop,", "marahin", "mereka!"])
        self.assertEqual(result[0]["start"], 0.0)
        self.assertEqual(result[2]["end"], 1.2)

    def test_word_split_across_multiple_cues(self):
        cues = [("ma", 0.0, 0.2), ("rahin", 0.2, 0.5), ("mereka", 0.5, 0.9)]
        result = voice._align_cues_to_words("marahin mereka", cues)
        self.assertEqual(
            result,
            [
                {"w": "marahin", "start": 0.0, "end": 0.5},
                {"w": "mereka", "start": 0.5, "end": 0.9},
            ],
        )

    def test_punctuation_only_cue_is_skipped(self):
        cues = [("Stop", 0.0, 0.3), (",", 0.3, 0.35), ("mereka", 0.4, 0.9)]
        result = voice._align_cues_to_words("Stop mereka", cues)
        self.assertEqual(
            result,
            [
                {"w": "Stop", "start": 0.0, "end": 0.3},
                {"w": "mereka", "start": 0.4, "end": 0.9},
            ],
        )

    def test_mismatch_returns_none(self):
        cues = [("totally", 0.0, 0.3), ("different", 0.3, 0.8)]
        self.assertIsNone(voice._align_cues_to_words("Stop marahin", cues))

    def test_cue_spanning_two_words_returns_none(self):
        # one cue covering two words can't be split -> alignment fails
        cues = [("Stop marahin", 0.0, 0.8), ("mereka", 0.8, 1.2)]
        self.assertIsNone(voice._align_cues_to_words("Stop marahin mereka", cues))

    def test_leftover_cues_returns_none(self):
        cues = [("Stop", 0.0, 0.3), ("marahin", 0.3, 0.8), ("extra", 0.8, 1.0)]
        self.assertIsNone(voice._align_cues_to_words("Stop marahin", cues))

    def test_empty_inputs(self):
        self.assertIsNone(voice._align_cues_to_words("", [("a", 0.0, 0.1)]))
        self.assertIsNone(voice._align_cues_to_words("Stop", []))

    def test_cue_overshooting_word_boundary_returns_none(self):
        cues = [("a", 0.0, 0.1), ("bc", 0.1, 0.3), ("d", 0.3, 0.4)]
        self.assertIsNone(voice._align_cues_to_words("ab cd", cues))

    def test_casefold_and_unicode(self):
        cues = [("STOP", 0.0, 0.3), ("café", 0.3, 0.8)]
        result = voice._align_cues_to_words("stop CAFÉ", cues)
        self.assertEqual([w["w"] for w in result], ["stop", "CAFÉ"])


class TestCreateSubtitleSidecar(unittest.TestCase):
    def test_sidecar_written_next_to_srt(self):
        sub_maker = SimpleNamespace(
            cues=[
                _cue("Stop", 0.1, 0.4),
                _cue("marahin", 0.4, 0.9),
                _cue("mereka", 0.9, 1.3),
                _cue("Mending", 1.5, 1.9),
                _cue("alihin", 1.9, 2.4),
            ]
        )
        text = "Stop marahin mereka. Mending alihin."
        with tempfile.TemporaryDirectory() as tmp:
            srt_file = os.path.join(tmp, "subtitle.srt")
            voice.create_subtitle(
                sub_maker=sub_maker, text=text, subtitle_file=srt_file
            )
            self.assertTrue(os.path.exists(srt_file))
            sidecar = os.path.join(tmp, "subtitle.words.json")
            self.assertTrue(os.path.exists(sidecar))
            with open(sidecar, "r", encoding="utf-8") as f:
                data = json.load(f)
        self.assertEqual(len(data), 2)
        self.assertEqual(data[0]["phrase_idx"], 1)
        self.assertEqual(len(data[0]["words"]), 3)
        self.assertEqual(data[0]["words"][0]["start"], 0.1)
        self.assertEqual(data[0]["words"][2]["end"], 1.3)
        self.assertEqual(data[1]["phrase_idx"], 2)
        self.assertEqual(len(data[1]["words"]), 2)

    def test_no_sidecar_for_legacy_submaker(self):
        sub_maker = SimpleNamespace(
            cues=[],
            subs=["Stop marahin mereka"],
            offset=[(0, 13000000)],
        )
        with tempfile.TemporaryDirectory() as tmp:
            srt_file = os.path.join(tmp, "subtitle.srt")
            voice.create_subtitle(
                sub_maker=sub_maker,
                text="Stop marahin mereka",
                subtitle_file=srt_file,
            )
            self.assertTrue(os.path.exists(srt_file))
            self.assertFalse(
                os.path.exists(os.path.join(tmp, "subtitle.words.json"))
            )


if __name__ == "__main__":
    unittest.main()
