import math
import os.path
import re
import shutil
import subprocess
from datetime import datetime
from os import path

from loguru import logger

from app.config import config
from app.models import const
from app.models.schema import VideoConcatMode, VideoParams
from app.services import llm, material, subtitle, video, voice, upload_post
from app.services import state as sm
from app.utils import utils


def generate_script(task_id, params):
    # AI script generation removed by user request: local clips are picked
    # randomly, so generated narration added no value. Only a manually entered
    # script is used; an empty script produces a clips-only video.
    video_script = (params.video_script or "").strip()
    if video_script:
        logger.info("\n\n## using user-provided video script")
        logger.debug(f"video script: \n{video_script}")
    else:
        logger.info("\n\n## no script provided, generating a clips-only video")
    return video_script


def generate_terms(task_id, params, video_script):
    logger.info("\n\n## generating video terms")
    video_terms = params.video_terms
    if not video_terms:
        video_terms = llm.generate_terms(
            video_subject=params.video_subject, video_script=video_script, amount=5
        )
    else:
        if isinstance(video_terms, str):
            video_terms = [term.strip() for term in re.split(r"[,，]", video_terms)]
        elif isinstance(video_terms, list):
            video_terms = [term.strip() for term in video_terms]
        else:
            raise ValueError("video_terms must be a string or a list of strings.")

        logger.debug(f"video terms: {utils.to_json(video_terms)}")

    if not video_terms:
        sm.state.update_task(task_id, state=const.TASK_STATE_FAILED)
        logger.error("failed to generate video terms.")
        return None

    return video_terms


def save_script_data(task_id, video_script, video_terms, params):
    script_file = path.join(utils.task_dir(task_id), "script.json")
    script_data = {
        "script": video_script,
        "search_terms": video_terms,
        "params": params,
    }

    with open(script_file, "w", encoding="utf-8") as f:
        f.write(utils.to_json(script_data))


def generate_audio(task_id, params, video_script):
    '''
    Generate audio for the video script.
    If a custom audio file is provided, it will be used directly.
    There will be no subtitle maker object returned in this case.
    Otherwise, TTS will be used to generate the audio.
    Returns:
        - audio_file: path to the generated or provided audio file
        - audio_duration: duration of the audio in seconds
        - sub_maker: subtitle maker object if TTS is used, None otherwise
    '''
    logger.info("\n\n## generating audio")
    # /audio 和 /subtitle 请求模型不包含 custom_audio_file，
    # 这里统一做兼容读取，避免直调接口时抛属性错误。
    custom_audio_file = getattr(params, "custom_audio_file", None)
    if not custom_audio_file or not os.path.exists(custom_audio_file):
        if custom_audio_file:
            logger.warning(
                f"custom audio file not found: {custom_audio_file}, using TTS to generate audio."
            )
        else:
            logger.info("no custom audio file provided, using TTS to generate audio.")
        audio_file = path.join(utils.task_dir(task_id), "audio.mp3")
        sub_maker = voice.tts(
            text=video_script,
            voice_name=voice.parse_voice_name(params.voice_name),
            voice_rate=params.voice_rate,
            voice_file=audio_file,
        )
        if sub_maker is None:
            sm.state.update_task(task_id, state=const.TASK_STATE_FAILED)
            logger.error(
                """failed to generate audio:
1. check if the language of the voice matches the language of the video script.
2. check if the network is available. If you are in China, it is recommended to use a VPN and enable the global traffic mode.
            """.strip()
            )
            return None, None, None
        audio_duration = math.ceil(voice.get_audio_duration(sub_maker))
        if audio_duration == 0:
            sm.state.update_task(task_id, state=const.TASK_STATE_FAILED)
            logger.error("failed to get audio duration.")
            return None, None, None
        return audio_file, audio_duration, sub_maker
    else:
        logger.info(f"using custom audio file: {custom_audio_file}")
        audio_duration = voice.get_audio_duration(custom_audio_file)
        if audio_duration == 0:
            sm.state.update_task(task_id, state=const.TASK_STATE_FAILED)
            logger.error("failed to get audio duration from custom audio file.")
            return None, None, None
        return custom_audio_file, audio_duration, None

def create_silent_audio(task_id, duration, filename="audio.mp3"):
    """Create a silent audio track used as the timeline for clips-only videos.
    Returns the file path, or None on failure."""
    audio_file = path.join(utils.task_dir(task_id), filename)
    result = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
            "-t", str(duration), "-q:a", "9", audio_file,
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0 or not os.path.exists(audio_file):
        logger.error(f"failed to create silent track: {result.stderr.strip()[:300]}")
        return None
    return audio_file


def enforce_max_duration(task_id, params, audio_file, audio_duration, suffix=""):
    """Cap the final video length at params.max_video_duration seconds.

    The whole pipeline derives the video length from the voiceover audio, so
    trimming the audio here (with a short fade-out to avoid an abrupt cut) is
    enough to cap the combined video and the final render as well.
    Returns the (possibly trimmed) audio file and its duration.
    """
    max_duration = getattr(params, "max_video_duration", 0) or 0
    if max_duration <= 0 or audio_duration <= max_duration:
        return audio_file, audio_duration

    logger.info(
        f"\n\n## enforcing max video duration: {max_duration}s "
        f"(voiceover is {audio_duration}s)"
    )
    trimmed_file = path.join(utils.task_dir(task_id), f"audio-trimmed{suffix}.mp3")
    fade = min(1.0, max_duration / 2)
    result = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-loglevel", "error",
            "-i", audio_file,
            "-t", str(max_duration),
            "-af", f"afade=t=out:st={max_duration - fade}:d={fade}",
            trimmed_file,
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0 or not os.path.exists(trimmed_file):
        logger.warning(
            f"failed to trim audio to {max_duration}s, keeping full duration. "
            f"ffmpeg: {result.stderr.strip()[:300]}"
        )
        return audio_file, audio_duration
    return trimmed_file, max_duration


def generate_subtitle(task_id, params, video_script, sub_maker, audio_file):
    '''
    Generate subtitle for the video script.
    If subtitle generation is disabled or no subtitle maker is provided, it will return an empty string.
    Otherwise, it will generate the subtitle using the specified provider.
    Returns:
        - subtitle_path: path to the generated subtitle file
    '''
    logger.info("\n\n## generating subtitle")
    if not params.subtitle_enabled or sub_maker is None:
        return ""

    subtitle_path = path.join(utils.task_dir(task_id), "subtitle.srt")
    subtitle_provider = config.app.get("subtitle_provider", "edge").strip().lower()
    logger.info(f"\n\n## generating subtitle, provider: {subtitle_provider}")

    subtitle_fallback = False
    if subtitle_provider == "edge":
        voice.create_subtitle(
            text=video_script, sub_maker=sub_maker, subtitle_file=subtitle_path
        )
        if not os.path.exists(subtitle_path):
            subtitle_fallback = True
            logger.warning("subtitle file not found, fallback to whisper")

    if subtitle_provider == "whisper" or subtitle_fallback:
        subtitle.create(audio_file=audio_file, subtitle_file=subtitle_path)
        logger.info("\n\n## correcting subtitle")
        subtitle.correct(subtitle_file=subtitle_path, video_script=video_script)

    subtitle_lines = subtitle.file_to_subtitles(subtitle_path)
    if not subtitle_lines:
        logger.warning(f"subtitle file is invalid: {subtitle_path}")
        return ""

    return subtitle_path


def get_video_materials(task_id, params, video_terms, audio_duration):
    if params.video_source == "local":
        logger.info("\n\n## preprocess local materials")
        materials = video.preprocess_video(
            materials=params.video_materials, clip_duration=params.video_clip_duration
        )
        if not materials:
            sm.state.update_task(task_id, state=const.TASK_STATE_FAILED)
            logger.error(
                "no valid materials found, please check the materials and try again."
            )
            return None
        return [material_info.url for material_info in materials]
    else:
        logger.info(f"\n\n## downloading videos from {params.video_source}")
        downloaded_videos = material.download_videos(
            task_id=task_id,
            search_terms=video_terms,
            source=params.video_source,
            video_aspect=params.video_aspect,
            video_contact_mode=params.video_concat_mode,
            audio_duration=audio_duration * params.video_count,
            max_clip_duration=params.video_clip_duration,
        )
        if not downloaded_videos:
            sm.state.update_task(task_id, state=const.TASK_STATE_FAILED)
            logger.error(
                "failed to download videos, maybe the network is not available. if you are in China, please use a VPN."
            )
            return None
        return downloaded_videos


def generate_final_videos(
    task_id, params, downloaded_videos, audio_files, subtitle_paths, video_titles=None
):
    final_video_paths = []
    combined_video_paths = []
    video_concat_mode = (
        params.video_concat_mode if params.video_count == 1 else VideoConcatMode.random
    )
    video_transition_mode = params.video_transition_mode

    # 兼容单音频/单字幕调用：把字符串归一化成列表，按视频序号取各自的素材。
    if isinstance(audio_files, str):
        audio_files = [audio_files]
    if isinstance(subtitle_paths, str):
        subtitle_paths = [subtitle_paths]
    if video_titles is None:
        video_titles = [getattr(params, "video_title", "") or ""]

    _progress = 50
    for i in range(params.video_count):
        index = i + 1
        audio_file = audio_files[i] if i < len(audio_files) else audio_files[-1]
        subtitle_path = subtitle_paths[i] if i < len(subtitle_paths) else ""
        params.video_title = (
            video_titles[i] if i < len(video_titles) else ""
        )
        combined_video_path = path.join(
            utils.task_dir(task_id), f"combined-{index}.mp4"
        )
        logger.info(f"\n\n## combining video: {index} => {combined_video_path}")
        video.combine_videos(
            combined_video_path=combined_video_path,
            video_paths=downloaded_videos,
            audio_file=audio_file,
            video_aspect=params.video_aspect,
            video_concat_mode=video_concat_mode,
            video_transition_mode=video_transition_mode,
            max_clip_duration=params.video_clip_duration,
            threads=params.n_threads,
            video_index=i,
            video_total=params.video_count,
        )

        _progress += 50 / params.video_count / 2
        sm.state.update_task(task_id, progress=_progress)

        final_video_path = path.join(utils.task_dir(task_id), f"final-{index}.mp4")

        logger.info(f"\n\n## generating video: {index} => {final_video_path}")
        video.generate_video(
            video_path=combined_video_path,
            audio_path=audio_file,
            subtitle_path=subtitle_path,
            output_file=final_video_path,
            params=params,
        )

        _progress += 50 / params.video_count / 2
        sm.state.update_task(task_id, progress=_progress)

        final_video_paths.append(final_video_path)
        combined_video_paths.append(combined_video_path)

    return final_video_paths, combined_video_paths


def start(task_id, params: VideoParams, stop_at: str = "video"):
    logger.info(f"start task: {task_id}, stop_at: {stop_at}")
    sm.state.update_task(task_id, state=const.TASK_STATE_PROCESSING, progress=5)

    # 1. Get the user-provided script (may be empty for a clips-only video)
    video_script = generate_script(task_id, params)
    if video_script and "Error: " in video_script:
        sm.state.update_task(task_id, state=const.TASK_STATE_FAILED)
        return

    sm.state.update_task(task_id, state=const.TASK_STATE_PROCESSING, progress=10)

    if stop_at == "script":
        sm.state.update_task(
            task_id, state=const.TASK_STATE_COMPLETE, progress=100, script=video_script
        )
        return {"script": video_script}

    # 2. Generate terms
    video_terms = ""
    if params.video_source != "local":
        if not video_script:
            sm.state.update_task(task_id, state=const.TASK_STATE_FAILED)
            logger.error(
                "a video script is required when using stock video sources, "
                "because search keywords are derived from it."
            )
            return
        video_terms = generate_terms(task_id, params, video_script)
        if not video_terms:
            sm.state.update_task(task_id, state=const.TASK_STATE_FAILED)
            return

    save_script_data(task_id, video_script, video_terms, params)

    if stop_at == "terms":
        sm.state.update_task(
            task_id, state=const.TASK_STATE_COMPLETE, progress=100, terms=video_terms
        )
        return {"script": video_script, "terms": video_terms}

    sm.state.update_task(task_id, state=const.TASK_STATE_PROCESSING, progress=20)

    # 3. Generate audio — one track per video. Each video can have its own
    # voiceover recording (custom_audio_files); videos without one get a
    # silent track of max_video_duration seconds.
    video_count = params.video_count or 1
    per_video_audio = [
        f for f in (getattr(params, "custom_audio_files", None) or [])
    ]
    single_custom = getattr(params, "custom_audio_file", None)
    fallback_duration = getattr(params, "max_video_duration", 0) or 30

    audio_files = []
    audio_durations = []
    has_recording = []
    sub_maker = None

    if any(f and os.path.exists(f) for f in per_video_audio):
        for i in range(video_count):
            f = per_video_audio[i] if i < len(per_video_audio) else ""
            has_recording.append(bool(f and os.path.exists(f)))
            if f and os.path.exists(f):
                dur = voice.get_audio_duration(f)
                if dur <= 0:
                    sm.state.update_task(task_id, state=const.TASK_STATE_FAILED)
                    logger.error(f"failed to get duration of recording: {f}")
                    return
                f, dur = enforce_max_duration(
                    task_id, params, f, dur, suffix=f"-{i + 1}"
                )
            else:
                logger.info(
                    f"video {i + 1}: no recording, using a "
                    f"{fallback_duration}s silent track"
                )
                f = create_silent_audio(
                    task_id, fallback_duration, f"audio-silent-{i + 1}.mp3"
                )
                dur = fallback_duration
                if not f:
                    sm.state.update_task(task_id, state=const.TASK_STATE_FAILED)
                    return
            audio_files.append(f)
            audio_durations.append(dur)
    elif video_script or (single_custom and os.path.exists(single_custom)):
        audio_file, audio_duration, sub_maker = generate_audio(
            task_id, params, video_script
        )
        if not audio_file:
            sm.state.update_task(task_id, state=const.TASK_STATE_FAILED)
            return
        audio_file, audio_duration = enforce_max_duration(
            task_id, params, audio_file, audio_duration
        )
        audio_files = [audio_file] * video_count
        audio_durations = [audio_duration] * video_count
    else:
        # Clips-only videos: no narration to derive the length from, so use
        # the max-duration setting (default 30s) and one shared silent track.
        logger.info(
            f"\n\n## no script/recording: using a {fallback_duration}s silent "
            "track (set Max Video Duration to control the length)"
        )
        audio_file = create_silent_audio(task_id, fallback_duration, "audio.mp3")
        if not audio_file:
            sm.state.update_task(task_id, state=const.TASK_STATE_FAILED)
            return
        audio_files = [audio_file] * video_count
        audio_durations = [fallback_duration] * video_count

    audio_file = audio_files[0]
    audio_duration = max(audio_durations)

    sm.state.update_task(task_id, state=const.TASK_STATE_PROCESSING, progress=30)

    if stop_at == "audio":
        sm.state.update_task(
            task_id,
            state=const.TASK_STATE_COMPLETE,
            progress=100,
            audio_file=audio_file,
        )
        return {"audio_file": audio_file, "audio_duration": audio_duration}

    # 4. Generate subtitle. Per-video recordings are transcribed with whisper
    # (one .srt per video); the script/TTS path keeps its single subtitle.
    if any(has_recording) and params.subtitle_enabled:
        subtitle_paths = []
        for i in range(video_count):
            if not has_recording[i]:
                subtitle_paths.append("")
                continue
            sp = path.join(utils.task_dir(task_id), f"subtitle-{i + 1}.srt")
            logger.info(f"\n\n## transcribing recording {i + 1} with whisper")
            subtitle.create(audio_file=audio_files[i], subtitle_file=sp)
            if subtitle.file_to_subtitles(sp):
                subtitle_paths.append(sp)
            else:
                logger.warning(
                    f"whisper produced no usable subtitle for recording {i + 1}"
                )
                subtitle_paths.append("")
        subtitle_path = subtitle_paths[0]
    else:
        subtitle_path = generate_subtitle(
            task_id, params, video_script, sub_maker, audio_file
        )
        subtitle_paths = [subtitle_path] * video_count

    if stop_at == "subtitle":
        sm.state.update_task(
            task_id,
            state=const.TASK_STATE_COMPLETE,
            progress=100,
            subtitle_path=subtitle_path,
        )
        return {"subtitle_path": subtitle_path}

    sm.state.update_task(task_id, state=const.TASK_STATE_PROCESSING, progress=40)

    # 5. Get video materials
    downloaded_videos = get_video_materials(
        task_id, params, video_terms, audio_duration
    )
    if not downloaded_videos:
        sm.state.update_task(task_id, state=const.TASK_STATE_FAILED)
        return

    if stop_at == "materials":
        sm.state.update_task(
            task_id,
            state=const.TASK_STATE_COMPLETE,
            progress=100,
            materials=downloaded_videos,
        )
        return {"materials": downloaded_videos}

    sm.state.update_task(task_id, state=const.TASK_STATE_PROCESSING, progress=50)

    # 仅完整视频生成流程才需要处理视频拼接模式；
    # 这样可以避免 /subtitle 和 /audio 这类请求访问不存在的字段。
    if type(params.video_concat_mode) is str:
        params.video_concat_mode = VideoConcatMode(params.video_concat_mode)

    # 6. Generate final videos
    video_titles = getattr(params, "video_titles", None) or [
        getattr(params, "video_title", "") or ""
    ]
    final_video_paths, combined_video_paths = generate_final_videos(
        task_id, params, downloaded_videos, audio_files, subtitle_paths, video_titles
    )

    if not final_video_paths:
        sm.state.update_task(task_id, state=const.TASK_STATE_FAILED)
        return

    logger.success(
        f"task {task_id} finished, generated {len(final_video_paths)} videos."
    )

    # Copy the final videos into the user-configured output folder so they are
    # easy to find outside of storage/tasks. Failures here must not fail the
    # task — the videos already exist in the task directory.
    output_root = (config.app.get("video_output_dir") or "").strip()
    if output_root:
        try:
            # Videos are grouped per day: <output>/<yyyy-mm-dd>/<title HH-MM-SS>.mp4.
            # makedirs(exist_ok=True) reuses the day folder when it already exists.
            now = datetime.now()
            dest_dir = path.join(
                path.expanduser(output_root), now.strftime("%Y-%m-%d")
            )
            os.makedirs(dest_dir, exist_ok=True)
            time_part = now.strftime("%H-%M-%S")
            for i, video_path in enumerate(final_video_paths):
                title = video_titles[i] if i < len(video_titles) else ""
                safe_title = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", title).strip()
                base_name = f"{safe_title or 'video'} {time_part}"
                dest_path = path.join(dest_dir, f"{base_name}.mp4")
                n = 2
                while path.exists(dest_path):
                    dest_path = path.join(dest_dir, f"{base_name}-{n}.mp4")
                    n += 1
                shutil.copy2(video_path, dest_path)
            logger.success(f"videos copied to output folder: {dest_dir}")
        except Exception as e:
            logger.warning(
                f"failed to copy videos to output folder {output_root}: {e}"
            )

    # 7. Cross-post to TikTok/Instagram (if enabled)
    cross_post_results = []
    if upload_post.upload_post_service.is_configured() and upload_post.upload_post_service.auto_upload:
        logger.info("\n\n## cross-posting videos to TikTok/Instagram")
        for video_path in final_video_paths:
            result = upload_post.cross_post_video(
                video_path=video_path,
                title=params.video_subject or "Check out this video! #shorts #viral"
            )
            cross_post_results.append(result)
            if result.get('success'):
                logger.info(f"✅ Cross-posted: {video_path}")
            else:
                logger.warning(f"⚠️ Failed to cross-post: {video_path} - {result.get('error', 'Unknown error')}")

    kwargs = {
        "videos": final_video_paths,
        "combined_videos": combined_video_paths,
        "script": video_script,
        "terms": video_terms,
        "audio_file": audio_file,
        "audio_duration": audio_duration,
        "subtitle_path": subtitle_path,
        "materials": downloaded_videos,
        "cross_post_results": cross_post_results if cross_post_results else None,
    }
    sm.state.update_task(
        task_id, state=const.TASK_STATE_COMPLETE, progress=100, **kwargs
    )
    return kwargs


if __name__ == "__main__":
    task_id = "task_id"
    params = VideoParams(
        video_subject="金钱的作用",
        voice_name="zh-CN-XiaoyiNeural-Female",
        voice_rate=1.0,
    )
    start(task_id, params, stop_at="video")
