import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from app.services import voice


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


if __name__ == "__main__":
    unittest.main()
