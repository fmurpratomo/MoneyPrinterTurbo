# Karaoke Word-Highlight Subtitles Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Subtitles render with a pink pill (#F9044D) that jumps from word to word in sync with the spoken audio, matching the user's reference video.

**Architecture:** edge-tts word cues are aligned to phrase words in `voice.create_subtitle` and persisted as a `subtitle.words.json` sidecar next to the SRT. `video.generate_video` loads the sidecar; for each SRT phrase it pre-renders one PIL image per word (pill on that word) and switches between them over time with a single moviepy `VideoClip(frame_function=...)` per phrase. Missing/mismatched sidecar data falls back to splitting the phrase duration proportionally to word length, so the effect works for every TTS provider.

**Tech Stack:** Python 3.11, moviepy 2.1.2 (`VideoClip(frame_function=..., is_mask=...)` self-derives size from frame 0 — verified), PIL, unittest (no pytest in this repo). Run tests from repo root with `.venv/bin/python -m unittest <module> -v`.

**Spec:** `docs/superpowers/specs/2026-06-12-karaoke-subtitle-highlight-design.md`

**Repo facts you need:**
- `app/services/voice.py` already imports `json`, `re`, `os`. SRT phrases are built in `_build_subtitle_items_from_edge_cues` (line ~1266) called by `create_subtitle` (line ~1368). Cues are edge-tts 7.x objects with `.content` (str) and `.start`/`.end` (`datetime.timedelta`).
- `app/services/video.py` imports moviepy names at line 14 (`VideoClip` NOT yet imported) and does NOT yet import `json`, `re`, or `bisect`. The static subtitle renderer is `_render_tiktok_subtitle_image` (line ~501). Phrase clips are built in the nested `create_text_clip` inside `generate_video` (line ~1072).
- Existing tests live in `test/services/`, use `unittest` with `sys.path.insert(0, str(Path(__file__).parent.parent.parent))` at the top.
- Font `resource/fonts/Anton-Regular.ttf` exists, so PIL rendering works in tests.

---

### Task 1: Cue→word alignment helper in voice.py

**Files:**
- Modify: `app/services/voice.py` (add `_align_cues_to_words` right after `_match_script_line`, ~line 1238)
- Test: `test/services/test_voice_word_timings.py` (new)

- [ ] **Step 1: Write the failing tests**

Create `test/services/test_voice_word_timings.py`:

```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m unittest test.services.test_voice_word_timings -v`
Expected: ERROR on every test with `AttributeError: module 'app.services.voice' has no attribute '_align_cues_to_words'`

- [ ] **Step 3: Implement `_align_cues_to_words`**

Add to `app/services/voice.py`, right after `_match_script_line` (after line ~1237):

```python
def _normalize_word_for_alignment(text: str) -> str:
    """字幕逐词高亮用的归一化：去掉标点/下划线并 casefold。
    与 `_match_script_line` 的归一化规则保持一致，保证 cue 文本
    和脚本断句里的同一个词能对得上。"""
    return re.sub(r"[_\W]+", "", text).casefold()


def _align_cues_to_words(phrase_text: str, cues: list) -> Union[list, None]:
    """
    把一条字幕短语消费掉的 TTS cues 对齐到短语的逐词时间轴。

    Args:
        phrase_text: SRT 里最终落盘的短语文本（按空格分词）
        cues: 该短语消费的 cue 列表，元素为 (text, start_seconds, end_seconds)

    Returns:
        [{"w": 原词, "start": 秒, "end": 秒}, ...]；对不齐时返回 None，
        调用方据此放弃该短语的逐词时间（渲染端会按词长估算兜底）。
    """
    words = [w for w in phrase_text.split() if w]
    if not words or not cues:
        return None
    word_norms = [_normalize_word_for_alignment(w) for w in words]
    # 纯标点的"词"无法与 cue 对齐
    if any(not wn for wn in word_norms):
        return None

    result = []
    ci = 0
    for word, word_norm in zip(words, word_norms):
        buf = ""
        start = None
        end = None
        while ci < len(cues) and len(buf) < len(word_norm):
            cue_text, cue_start, cue_end = cues[ci]
            ci += 1
            cue_norm = _normalize_word_for_alignment(cue_text)
            if not cue_norm:
                continue
            if start is None:
                start = cue_start
            buf += cue_norm
            end = cue_end
        if buf != word_norm or start is None:
            return None
        result.append({"w": word, "start": round(start, 3), "end": round(end, 3)})

    # 还剩带内容的 cue 没消费，说明短语与 cues 不一致
    while ci < len(cues):
        if _normalize_word_for_alignment(cues[ci][0]):
            return None
        ci += 1
    return result
```

Note: `Union` is already imported in voice.py (`from typing import Union`).

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m unittest test.services.test_voice_word_timings -v`
Expected: all 8 tests PASS

- [ ] **Step 5: Commit**

```bash
git add app/services/voice.py test/services/test_voice_word_timings.py
git commit -m "feat: add cue-to-word alignment helper for karaoke subtitles"
```

---

### Task 2: Emit word-timing sidecar from create_subtitle

**Files:**
- Modify: `app/services/voice.py` — `_build_subtitle_items_from_edge_cues` (~line 1266) and `create_subtitle` (~line 1368)
- Test: `test/services/test_voice_word_timings.py` (extend)

- [ ] **Step 1: Write the failing test**

Append to `test/services/test_voice_word_timings.py` (add `import json`, `import os`, `import tempfile`, `from datetime import timedelta`, `from types import SimpleNamespace` to the imports at the top):

```python
def _cue(content, start_s, end_s):
    return SimpleNamespace(
        content=content,
        start=timedelta(seconds=start_s),
        end=timedelta(seconds=end_s),
    )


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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m unittest test.services.test_voice_word_timings.TestCreateSubtitleSidecar -v`
Expected: `test_sidecar_written_next_to_srt` FAILS on `self.assertTrue(os.path.exists(sidecar))`; the legacy test should already PASS.

- [ ] **Step 3: Implement sidecar collection and write**

In `app/services/voice.py`, replace `_build_subtitle_items_from_edge_cues` (the whole function, ~lines 1266–1318) with:

```python
def _build_subtitle_items_from_edge_cues(
    sub_maker: SubMaker, script_lines: list[str]
) -> tuple[list[str], list[dict]]:
    """
    将 edge_tts 7.x 的细粒度 `cues` 聚合为按脚本断句的 SRT 片段。

    背景：
    edge_tts 7.x 的 `SubMaker.get_srt()` 更偏向逐词/逐短语的时间轴。
    对英文做逐词高亮尚可，但中文短视频字幕如果直接照搬，会出现
    “金钱 / 是 / 一种 / 社会 / 工具” 这种阅读体验很差的效果。

    实现策略：
    1. 逐个消费 cues 中的 `content`；
    2. 累积成一段候选文本；
    3. 当候选文本与脚本里当前目标断句匹配时，收敛为一个完整字幕段；
    4. 使用第一条 cue 的开始时间和最后一条 cue 的结束时间，保证时间轴连续。

    同时把每个短语消费掉的 cues 对齐成逐词时间轴（用于卡拉OK逐词
    高亮字幕），返回 (sub_items, word_meta)。对不齐的短语不会出现在
    word_meta 里，渲染端会按词长估算兜底。
    """
    formatter = _build_subtitle_formatter()
    sub_items = []
    word_meta = []
    sub_index = 0
    current_text = ""
    current_start_time = None
    current_cues = []

    for cue in sub_maker.cues:
        cue_text = unescape(cue.content)
        if current_start_time is None:
            current_start_time = int(cue.start.total_seconds() * 10000000)

        current_end_time = int(cue.end.total_seconds() * 10000000)
        current_text += cue_text
        current_cues.append(
            (cue_text, cue.start.total_seconds(), cue.end.total_seconds())
        )

        matched_text = _match_script_line(script_lines, current_text, sub_index)
        if not matched_text:
            continue

        sub_index += 1
        sub_items.append(
            formatter(
                idx=sub_index,
                start_time=current_start_time,
                end_time=current_end_time,
                sub_text=matched_text,
            )
        )
        words = _align_cues_to_words(matched_text, current_cues)
        if words:
            word_meta.append({"phrase_idx": sub_index, "words": words})
        current_text = ""
        current_start_time = None
        current_cues = []

    if current_text.strip():
        logger.warning(
            f"edge cues still have unmatched text after aggregation: {current_text}"
        )

    return sub_items, word_meta
```

Then in `create_subtitle` (~line 1368), replace the `try` block body so it unpacks the tuple and writes the sidecar:

```python
    text = _format_text(text)
    script_lines = utils.split_string_by_punctuations(text)
    try:
        word_meta = []
        if hasattr(sub_maker, "cues") and sub_maker.cues:
            sub_items, word_meta = _build_subtitle_items_from_edge_cues(
                sub_maker, script_lines
            )
        else:
            sub_items = _build_subtitle_items_from_legacy_submaker(
                sub_maker, script_lines
            )

        if len(sub_items) != len(script_lines):
            logger.warning(
                f"failed, sub_items len: {len(sub_items)}, script_lines len: {len(script_lines)}"
            )
            return

        if _write_subtitle_items(sub_items, subtitle_file) and word_meta:
            # 逐词时间轴 sidecar：供视频渲染端做卡拉OK式逐词高亮。
            # 写失败不影响主流程，渲染端会自动退回按词长估算。
            sidecar_file = os.path.splitext(subtitle_file)[0] + ".words.json"
            try:
                with open(sidecar_file, "w", encoding="utf-8") as f:
                    json.dump(word_meta, f, ensure_ascii=False)
                logger.info(f"word timings sidecar created: {sidecar_file}")
            except Exception as e:
                logger.warning(f"failed to write word timings sidecar: {e}")
    except Exception as e:
        logger.error(f"failed, error: {str(e)}")
```

- [ ] **Step 4: Run the new tests and the existing voice tests**

Run: `.venv/bin/python -m unittest test.services.test_voice_word_timings test.services.test_voice -v`
Expected: all PASS (existing test_voice tests guard the SRT aggregation you just touched)

- [ ] **Step 5: Commit**

```bash
git add app/services/voice.py test/services/test_voice_word_timings.py
git commit -m "feat: emit word-timing sidecar (subtitle.words.json) from edge cues"
```

---

### Task 3: Pink pill rendering in `_render_tiktok_subtitle_image`

**Files:**
- Modify: `app/services/video.py:501-553` (`_render_tiktok_subtitle_image`)
- Test: `test/services/test_video_karaoke.py` (new)

- [ ] **Step 1: Write the failing test**

Create `test/services/test_video_karaoke.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m unittest test.services.test_video_karaoke -v`
Expected: `test_highlight_draws_pill`, `test_variants_share_canvas_size_and_differ`, `test_out_of_range_highlight_is_ignored` ERROR with `TypeError: ... unexpected keyword argument 'highlight_idx'`; `test_no_highlight_has_no_pill` PASSES.

- [ ] **Step 3: Implement the pill**

In `app/services/video.py`, modify `_render_tiktok_subtitle_image`. Add module-level constant right above the function (~line 500):

```python
# Karaoke highlight pill color, sampled from the user's reference video.
KARAOKE_PILL_COLOR = "#F9044D"
```

Change the signature (line 501-506) to:

```python
def _render_tiktok_subtitle_image(
    phrase: str,
    video_width: int,
    font_size: int,
    text_color: str = "#FFFFFF",
    highlight_idx: int = None,
):
```

Update the docstring to mention the pill, and change the drawing loop (lines 541-551) to:

```python
    y = pad
    for line in lines:
        total_w = sum(font.getlength(w) for _, w in line) + space_w * (len(line) - 1)
        x = (video_width - total_w) / 2
        for idx, w in line:
            if idx == highlight_idx:
                bbox = draw.textbbox((x, y), w, font=font, stroke_width=stroke_w)
                p = int(font_size * 0.18)
                draw.rounded_rectangle(
                    [bbox[0] - p, bbox[1] - p, bbox[2] + p, bbox[3] + p],
                    radius=int(font_size * 0.25),
                    fill=KARAOKE_PILL_COLOR,
                )
            draw.text(
                (x, y), w, font=font, fill=text_color,
                stroke_width=stroke_w, stroke_fill="#000000",
            )
            x += font.getlength(w) + space_w
        y += line_step
```

(`idx` is the global word index across lines — already tracked by the existing wrap code. Layout math is untouched, so every variant has identical geometry.)

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m unittest test.services.test_video_karaoke -v`
Expected: all 4 PASS

- [ ] **Step 5: Commit**

```bash
git add app/services/video.py test/services/test_video_karaoke.py
git commit -m "feat: render karaoke highlight pill behind active subtitle word"
```

---

### Task 4: Word-window computation + sidecar loading in video.py

**Files:**
- Modify: `app/services/video.py` (new helpers `_load_word_timings` and `_compute_word_windows`, add right after `_render_tiktok_subtitle_image`; add `import json`, `import re`, `import bisect` to the imports at the top)
- Test: `test/services/test_video_karaoke.py` (extend)

- [ ] **Step 1: Write the failing tests**

Append to `test/services/test_video_karaoke.py` (add `import json`, `import os`, `import tempfile` to its imports):

```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m unittest test.services.test_video_karaoke -v`
Expected: new tests ERROR with `AttributeError: module 'app.services.video' has no attribute '_compute_word_windows'` (and `_load_word_timings`); Task 3 tests still PASS.

- [ ] **Step 3: Implement the helpers**

In `app/services/video.py`, add `import bisect`, `import json`, `import re` to the stdlib imports at the top (lines 1-9, alphabetical: `bisect` after `import glob`... actually place them as: `import bisect` before `import glob`, `import json` after `import itertools`, `import re` after `import random`). Then add after `_render_tiktok_subtitle_image`:

```python
def _load_word_timings(subtitle_path: str) -> dict:
    """Load the word-timing sidecar written by voice.create_subtitle
    (subtitle.words.json next to the SRT). Returns {phrase_idx: words}
    or {} when missing/corrupt — caller falls back to estimation."""
    sidecar = os.path.splitext(subtitle_path)[0] + ".words.json"
    if not os.path.exists(sidecar):
        return {}
    try:
        with open(sidecar, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {item["phrase_idx"]: item["words"] for item in data}
    except Exception as e:
        logger.warning(f"failed to load word timings sidecar {sidecar}: {e}")
        return {}


def _normalize_word_for_matching(text: str) -> str:
    return re.sub(r"[_\W]+", "", text).casefold()


def _compute_word_windows(
    phrase: str, srt_start: float, srt_end: float, sidecar_words=None
) -> list:
    """Per displayed word, a (start, end) window in seconds relative to the
    phrase start. Windows are contiguous: each ends where the next begins,
    so the pill holds through inter-word TTS gaps. Sidecar timings are used
    when they align with the phrase's whitespace tokens; otherwise the
    phrase duration is split proportionally to word length."""
    words = [w for w in phrase.strip().split() if w]
    if not words:
        return []
    duration = max(srt_end - srt_start, 0.01)

    if (
        sidecar_words
        and len(sidecar_words) == len(words)
        and all(
            _normalize_word_for_matching(sw["w"]) == _normalize_word_for_matching(w)
            for sw, w in zip(sidecar_words, words)
        )
    ):
        starts = [
            min(max(sw["start"] - srt_start, 0.0), duration) for sw in sidecar_words
        ]
        starts[0] = 0.0
        windows = []
        for i in range(len(words)):
            end = starts[i + 1] if i + 1 < len(words) else duration
            windows.append((starts[i], max(end, starts[i])))
        return windows

    total_chars = sum(len(w) for w in words)
    windows = []
    cursor = 0.0
    for i, w in enumerate(words):
        if i == len(words) - 1:
            end = duration
        else:
            end = cursor + duration * len(w) / total_chars
        windows.append((cursor, end))
        cursor = end
    return windows
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m unittest test.services.test_video_karaoke -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add app/services/video.py test/services/test_video_karaoke.py
git commit -m "feat: add word-window computation and sidecar loading for karaoke subtitles"
```

---

### Task 5: Karaoke clip builder wired into generate_video

**Files:**
- Modify: `app/services/video.py` — add `VideoClip` to the moviepy import (line 14-24), add `_build_karaoke_subtitle_clip` after `_compute_word_windows`, rework `create_text_clip` (~line 1072) and the subtitle loop (~line 1118-1127)
- Test: `test/services/test_video_karaoke.py` (extend)

- [ ] **Step 1: Write the failing test**

Append to `test/services/test_video_karaoke.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m unittest test.services.test_video_karaoke.TestBuildKaraokeClip -v`
Expected: ERROR with `AttributeError: ... no attribute '_build_karaoke_subtitle_clip'`

- [ ] **Step 3: Implement the clip builder and wire it in**

3a. Add `VideoClip` to the moviepy import block (line 14-24) — after `TextClip,`:

```python
from moviepy import (
    AudioFileClip,
    ColorClip,
    CompositeAudioClip,
    CompositeVideoClip,
    ImageClip,
    TextClip,
    VideoClip,
    VideoFileClip,
    afx,
    vfx,
)
```

3b. Add after `_compute_word_windows`:

```python
def _build_karaoke_subtitle_clip(
    subtitle_item,
    video_width: int,
    font_size: int,
    sidecar_words=None,
):
    """Build one karaoke subtitle clip for an SRT phrase: pre-render one
    image variant per word (pill on that word) and switch variants over
    time with a frame_function — one moviepy clip per phrase, same as the
    previous static implementation. Returns an unpositioned clip (duration
    set, start/end NOT set) or None for empty phrases."""
    (start_t, end_t), phrase = subtitle_item
    words = [w for w in phrase.strip().split() if w]
    if not words:
        return None

    variants = [
        _render_tiktok_subtitle_image(
            phrase,
            video_width=video_width,
            font_size=font_size,
            highlight_idx=i,
        )
        for i in range(len(words))
    ]
    if any(v is None for v in variants):
        return None

    windows = _compute_word_windows(phrase, start_t, end_t, sidecar_words)
    starts = [w_start for (w_start, _) in windows]
    duration = max(end_t - start_t, 0.01)
    rgb_frames = [v[:, :, :3] for v in variants]
    mask_frames = [v[:, :, 3] / 255.0 for v in variants]

    def pick(t):
        i = bisect.bisect_right(starts, t) - 1
        return max(0, min(i, len(variants) - 1))

    clip = VideoClip(frame_function=lambda t: rgb_frames[pick(t)], duration=duration)
    mask = VideoClip(
        frame_function=lambda t: mask_frames[pick(t)],
        is_mask=True,
        duration=duration,
    )
    return clip.with_mask(mask)
```

3c. In `generate_video`, replace `create_text_clip` (the nested function at ~line 1072, from `def create_text_clip` through the image/clip construction lines, KEEPING the positioning code unchanged) with:

```python
    def create_text_clip(subtitle_item, sidecar_words=None):
        # TikTok karaoke subtitles (per user's reference video): bold
        # uppercase white text with black outline; the spoken word gets a
        # pink pill that follows the voice. Word timings come from the
        # subtitle.words.json sidecar when available, otherwise estimated
        # from word lengths. UI subtitle color/background settings no
        # longer apply (font size still does).
        _clip = _build_karaoke_subtitle_clip(
            subtitle_item,
            video_width=video_width,
            font_size=int(params.font_size),
            sidecar_words=sidecar_words,
        )
        if _clip is None:
            return None
        _clip = _clip.with_start(subtitle_item[0][0])
        _clip = _clip.with_end(subtitle_item[0][1])
        if params.subtitle_position == "bottom":
            _clip = _clip.with_position(("center", video_height * 0.95 - _clip.h))
        elif params.subtitle_position == "top":
            _clip = _clip.with_position(("center", video_height * 0.05))
        elif params.subtitle_position == "custom":
            # Ensure the subtitle is fully within the screen bounds
            margin = 10  # Additional margin, in pixels
            max_y = video_height - _clip.h - margin
            min_y = margin
            custom_y = (video_height - _clip.h) * (params.custom_position / 100)
            custom_y = max(
                min_y, min(custom_y, max_y)
            )  # Constrain the y value within the valid range
            _clip = _clip.with_position(("center", custom_y))
        else:  # center
            _clip = _clip.with_position(("center", "center"))
        return _clip
```

(Note: the old `duration`/`with_duration` line is gone — duration is set inside `_build_karaoke_subtitle_clip`, and `with_start`/`with_end` define the composite window exactly as before.)

3d. Replace the subtitle loop (~lines 1118-1127) with:

```python
    if subtitle_path and os.path.exists(subtitle_path):
        sub = SubtitlesClip(
            subtitles=subtitle_path, encoding="utf-8", make_textclip=make_textclip
        )
        word_timings = _load_word_timings(subtitle_path)
        text_clips = []
        for phrase_idx, item in enumerate(sub.subtitles, start=1):
            clip = create_text_clip(
                subtitle_item=item, sidecar_words=word_timings.get(phrase_idx)
            )
            if clip is not None:
                text_clips.append(clip)
        video_clip = CompositeVideoClip([video_clip, *text_clips])
```

- [ ] **Step 4: Run all karaoke + video tests**

Run: `.venv/bin/python -m unittest test.services.test_video_karaoke test.services.test_video test.services.test_subtitle_background_settings -v`
Expected: all PASS. If existing test_video tests exercised the old `create_text_clip` behavior, read the failures — positioning and the one-clip-per-phrase contract are preserved, so failures indicate a real regression.

- [ ] **Step 5: Commit**

```bash
git add app/services/video.py test/services/test_video_karaoke.py
git commit -m "feat: karaoke word-highlight subtitle clips in generate_video"
```

---

### Task 6: End-to-end verification

**Files:**
- Create: `/tmp/karaoke_e2e.py` (throwaway, not committed)

- [ ] **Step 1: Write the E2E script**

Create `/tmp/karaoke_e2e.py`:

```python
import os
import sys
import json
import subprocess

sys.path.insert(0, "/Users/fmpratomo/MoneyPrinterTurbo")

from moviepy import ColorClip
from app.models.schema import VideoParams
from app.services import video

tmp = "/tmp/karaoke_e2e"
os.makedirs(tmp, exist_ok=True)

# 4s gray background video
ColorClip(size=(720, 1280), color=(128, 128, 140), duration=4).write_videofile(
    os.path.join(tmp, "bg.mp4"), fps=30, logger=None
)
# 4s silent audio
subprocess.run(
    ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
     "anullsrc=r=44100:cl=mono", "-t", "4", os.path.join(tmp, "audio.mp3")],
    check=True,
)
# SRT with two phrases
with open(os.path.join(tmp, "subtitle.srt"), "w", encoding="utf-8") as f:
    f.write(
        "1\n00:00:00,200 --> 00:00:01,800\nStop marahin mereka\n\n"
        "2\n00:00:02,000 --> 00:00:03,800\nMending alihin pakai mainan\n\n"
    )
# word-timing sidecar
with open(os.path.join(tmp, "subtitle.words.json"), "w", encoding="utf-8") as f:
    json.dump(
        [
            {"phrase_idx": 1, "words": [
                {"w": "Stop", "start": 0.2, "end": 0.7},
                {"w": "marahin", "start": 0.7, "end": 1.3},
                {"w": "mereka", "start": 1.3, "end": 1.8},
            ]},
            {"phrase_idx": 2, "words": [
                {"w": "Mending", "start": 2.0, "end": 2.5},
                {"w": "alihin", "start": 2.5, "end": 3.0},
                {"w": "pakai", "start": 3.0, "end": 3.4},
                {"w": "mainan", "start": 3.4, "end": 3.8},
            ]},
        ],
        f,
    )

params = VideoParams(
    video_subject="karaoke e2e test",
    subtitle_enabled=True,
    subtitle_position="top",
    font_size=42,
    bgm_type="",
)
video.generate_video(
    video_path=os.path.join(tmp, "bg.mp4"),
    audio_path=os.path.join(tmp, "audio.mp3"),
    subtitle_path=os.path.join(tmp, "subtitle.srt"),
    output_file=os.path.join(tmp, "out.mp4"),
    params=params,
)
print("OK:", os.path.exists(os.path.join(tmp, "out.mp4")))
```

- [ ] **Step 2: Run it**

Run: `cd /Users/fmpratomo/MoneyPrinterTurbo && .venv/bin/python /tmp/karaoke_e2e.py`
Expected: `OK: True`. If `VideoParams` rejects a field (e.g. `bgm_type`), check `app/models/schema.py` for the field name and adjust the script — the params model, not the feature, is at fault.

- [ ] **Step 3: Extract frames at word boundaries and inspect visually**

```bash
ffmpeg -y -v error -ss 0.4 -i /tmp/karaoke_e2e/out.mp4 -frames:v 1 /tmp/karaoke_e2e/f1.png
ffmpeg -y -v error -ss 1.0 -i /tmp/karaoke_e2e/out.mp4 -frames:v 1 /tmp/karaoke_e2e/f2.png
ffmpeg -y -v error -ss 1.5 -i /tmp/karaoke_e2e/out.mp4 -frames:v 1 /tmp/karaoke_e2e/f3.png
ffmpeg -y -v error -ss 2.7 -i /tmp/karaoke_e2e/out.mp4 -frames:v 1 /tmp/karaoke_e2e/f4.png
```

Read all four PNGs (image Read tool). Expected: f1 = pill on STOP, f2 = pill on MARAHIN, f3 = pill on MEREKA, f4 = pill on ALIHIN — white uppercase text, pink pill, top-centered. If the pill doesn't move, debug `_compute_word_windows` / `pick` before proceeding.

- [ ] **Step 4: Run the full services test suite**

Run: `.venv/bin/python -m unittest discover -s test/services -v 2>&1 | tail -20`
Expected: no failures beyond any that pre-exist on main (verify by `git stash && rerun && git stash pop` if anything non-karaoke fails).

- [ ] **Step 5: Final commit**

```bash
git add -A
git commit -m "feat: karaoke word-highlight subtitles (reference-matched pill effect)"
```

(If everything was already committed per-task and `git status` is clean, skip this commit.)
