# Karaoke Word-Highlight Subtitles — Design

**Date:** 2026-06-12
**Status:** Approved

## Goal

Recreate the subtitle effect from the user's reference video (`Subtiitle effect.mov`):
bold uppercase white text with black outline (already implemented in this fork), plus a
**rounded pink-red pill background that jumps from word to word in sync with the
spoken audio** (CapCut/karaoke style).

Reference analysis:

- Vertical 1080×1920 video; subtitles top-positioned, centered, max ~2 wrapped lines.
- Active word gets an opaque rounded-rectangle pill; sampled pill color **#F9044D**;
  text stays white on the pill.
- Highlight jumps instantly between words (no tween/scale animation observed at 10fps
  sampling).

## Decisions (confirmed with user)

1. **Timing source:** true word boundaries from TTS (edge-tts word cues), not
   estimation — with estimation as automatic fallback where boundaries are
   unavailable.
2. **Style:** fixed, matching the reference exactly (pill #F9044D, white text).
   Not configurable in UI for now.
3. **Enablement:** always on whenever subtitles are enabled — consistent with how
   this fork already hard-codes the TikTok text style.

## Current pipeline (context)

1. `voice.tts` → returns a `SubMaker`; for edge-tts 7.x this carries word-level
   `cues` (content + start/end `timedelta`). Other providers (Gemini, SiliconFlow,
   custom audio) fake sentence-level `subs`/`offset` data.
2. `voice.create_subtitle` (app/services/voice.py:1368) aggregates word cues into
   phrase-level SRT entries matched against punctuation-split script lines
   (`_build_subtitle_items_from_edge_cues`). **Word timings are discarded here.**
3. `video.generate_video` (app/services/video.py:1033) parses the SRT and renders one
   static PIL image per phrase via `_render_tiktok_subtitle_image`, composited as a
   moviepy `ImageClip` with the phrase's SRT window.
4. Whisper fallback (`subtitle.create`) also has word timestamps available
   (`word_timestamps=True`) but is **out of scope**; estimation covers it.

## Design

### 1. Word-timing sidecar — `app/services/voice.py`

- In `_build_subtitle_items_from_edge_cues`, accumulate per-phrase the list of raw
  cues consumed (text, start seconds, end seconds).
- After a phrase matches, align cue texts to the phrase's whitespace-split words:
  - Normalize both sides (strip punctuation, casefold).
  - Greedy consumption: for each phrase word, consume cues until their concatenated
    normalized text covers the word; word start = first consumed cue's start, word
    end = last consumed cue's end.
  - If alignment for a phrase fails (mismatch, leftover text), omit that phrase from
    the sidecar — the renderer estimates for that phrase only.
- After `_write_subtitle_items` succeeds, write `subtitle.words.json` next to the SRT
  (same basename + `.words.json`), format:

  ```json
  [
    {"phrase_idx": 1, "words": [{"w": "STOP", "start": 0.12, "end": 0.41}, ...]},
    ...
  ]
  ```

  `phrase_idx` is the 1-based SRT index; times are seconds relative to audio start.
- Legacy submaker path and Whisper path do not emit a sidecar.

### 2. Karaoke rendering — `app/services/video.py`

- Extend `_render_tiktok_subtitle_image(phrase, video_width, font_size, text_color,
  highlight_idx=None)`:
  - When `highlight_idx` is set, draw a rounded rectangle behind that word **before**
    drawing all text: fill `#F9044D` fully opaque, radius ≈ `0.25 × font_size`,
    padding ≈ `0.18 × font_size` around the word's bbox.
  - Word layout/wrapping is computed identically regardless of `highlight_idx`, so
    all variants of a phrase are pixel-identical except the pill.
- In `generate_video`:
  - Derive sidecar path from `subtitle_path`; load if present, keyed by SRT index.
  - In `create_text_clip`, per phrase: pre-render N variants (N = word count) as
    numpy arrays; build **one moviepy `VideoClip` with a `frame_function`** that
    selects the variant whose word window contains the elapsed time. Clip count per
    phrase stays 1, same as today.
  - Word windows: from sidecar, clamped to the phrase's SRT `[start, end]`; the pill
    stays on the previous word during inter-word gaps (no flicker, no empty state).
  - Fallback (no sidecar entry): split the phrase's SRT duration across words
    proportionally to word length.

### 3. Edge cases

- **No-space scripts (Chinese):** the phrase splits into a single "word" → whole-line
  pill. Acceptable degradation; this fork produces Indonesian content.
- **Single-word phrases:** pill covers the word for the full phrase duration.
- **Sidecar/SRT drift** (e.g. Whisper rewrote the SRT after fallback): a sidecar
  entry is used only if its words match the SRT phrase's whitespace-split tokens
  after normalization; otherwise estimate.

## Testing

- Unit tests for the cue→word alignment helper (clean match, punctuation, partial
  cues, failure → omission).
- Unit test for the proportional estimation fallback.
- End-to-end: generate one short test video and visually verify the pill tracks the
  audio word by word.
