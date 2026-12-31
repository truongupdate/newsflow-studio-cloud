from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import time
import unicodedata
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from threading import Event

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}


@dataclass(slots=True)
class StorytellingOptions:
    story_text: str = ""
    background_videos: list[str] = field(default_factory=list)
    background_images: list[str] = field(default_factory=list)
    image_folders: list[str] = field(default_factory=list)
    audio_path: str = ""
    music_path: str = ""
    srt_path: str = ""
    output_folder: str = "outputs"
    output_name: str = ""
    title: str = ""
    use_tts: bool = True
    tts_voice: str = "edge:vi-VN-NamMinhNeural"
    tts_rate: str = "+12%"
    tts_pitch: str = "+4Hz"
    voice_volume: float = 1.0
    music_enabled: bool = False
    music_volume: float = 0.18
    duck_music: bool = True
    subtitle_enabled: bool = True
    subtitle_position: str = "bottom"
    subtitle_font_size: int = 52
    subtitle_color: str = "#FFFFFF"
    subtitle_outline_color: str = "#000000"
    subtitle_outline_width: float = 3.0
    subtitle_background: bool = False
    subtitle_style: str = "TikTok caption"
    width: int = 1080
    height: int = 1920
    fps: int = 30
    quality: str = "balanced"
    fit_mode: str = "crop"
    image_duration: float = 4.0
    image_effect: str = "ken_burns"
    mixed_timeline: bool = False
    # Logo dai (PNG, nen trong suot) overlay co dinh 1 goc -> tang do tin cay tin tuc.
    logo_path: str = ""
    logo_position: str = "top_left"  # top_left | top_right | bottom_left | bottom_right
    logo_opacity: float = 0.85
    logo_margin: int = 36
    logo_height: int = 96
    # Transition fade ngan giua cac canh trong mixed timeline (cat canh muot nhu ban tin).
    transition_seconds: float = 0.0
    cleanup_temp: bool = False
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"


@dataclass(slots=True)
class StorytellingResult:
    output_path: str
    voice_path: str = ""
    subtitle_path: str = ""
    background_path: str = ""
    duration: float = 0.0
    report: dict = field(default_factory=dict)


def validate_storytelling_input(options: StorytellingOptions) -> None:
    _ensure_binary(options.ffmpeg_path, "FFmpeg")
    _ensure_binary(options.ffprobe_path, "FFprobe")
    text = (options.story_text or "").strip()
    if options.use_tts and not text:
        raise ValueError("Chế độ tự tạo giọng đọc cần nội dung câu chuyện.")
    if not options.use_tts and not options.audio_path:
        raise ValueError("Hãy chọn file audio hoặc bật tự tạo giọng đọc từ văn bản.")
    if options.audio_path and not Path(options.audio_path).exists():
        raise FileNotFoundError(f"Không tìm thấy file audio: {options.audio_path}")
    if options.music_enabled and options.music_path and not Path(options.music_path).exists():
        raise FileNotFoundError(f"Không tìm thấy file nhạc nền: {options.music_path}")
    if options.srt_path and not Path(options.srt_path).exists():
        raise FileNotFoundError(f"Không tìm thấy file phụ đề: {options.srt_path}")
    for path in [*options.background_videos, *options.background_images, *options.image_folders]:
        if path and not Path(path).exists():
            raise FileNotFoundError(f"Không tìm thấy tài nguyên nền: {path}")
    if options.width < 240 or options.height < 240:
        raise ValueError("Kích thước video phải từ 240px trở lên.")
    if options.fps not in {24, 25, 30, 60}:
        raise ValueError("FPS chỉ hỗ trợ 24, 25, 30 hoặc 60.")


def split_story_text(text: str) -> list[str]:
    cleaned = " ".join((text or "").replace("\r", "\n").split())
    parts = re.split(r"(?<=[.!?…。！？])\s+", cleaned)
    return [part.strip() for part in parts if part.strip()]


def generate_tts_from_text(
    text: str,
    output_path: str,
    tts_provider,
    *,
    voice: str,
    rate: str,
    pitch: str,
    ffmpeg_path: str = "ffmpeg",
    on_log: Callable[[str], None] | None = None,
    on_progress: Callable[[int, str], None] | None = None,
    cancel_event: Event | None = None,
) -> str:
    if not tts_provider:
        raise ValueError("Chưa có TTS provider.")
    chunks = _split_tts_chunks(text, max_chars=3200)
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    if len(chunks) == 1:
        _check_cancel(cancel_event)
        if on_log:
            on_log("TTS: tạo giọng đọc cho toàn bộ câu chuyện.")
        if on_progress:
            on_progress(5, "TTS: đang tạo giọng đọc (1/1)")
        tts_provider.synthesize(chunks[0], str(output), voice=voice, rate=rate, pitch=pitch)
        if on_progress:
            on_progress(100, "TTS: hoàn tất giọng đọc")
        return str(output)

    chunk_dir = output.parent / f"{output.stem}_tts_chunks"
    chunk_dir.mkdir(parents=True, exist_ok=True)
    chunk_paths: list[Path] = []
    for index, chunk in enumerate(chunks, start=1):
        _check_cancel(cancel_event)
        chunk_path = chunk_dir / f"chunk_{index:04d}.mp3"
        if on_log:
            on_log(f"TTS: tạo đoạn {index}/{len(chunks)}.")
        if on_progress:
            start_value = int((index - 1) / len(chunks) * 85)
            on_progress(start_value, f"TTS: đang tạo đoạn {index}/{len(chunks)}")
        tts_provider.synthesize(chunk, str(chunk_path), voice=voice, rate=rate, pitch=pitch)
        if on_progress:
            done_value = int(index / len(chunks) * 85)
            on_progress(done_value, f"TTS: xong đoạn {index}/{len(chunks)}")
        chunk_paths.append(chunk_path)
    concat = chunk_dir / "concat.txt"
    concat.write_text("\n".join(f"file '{_ffconcat_path(path)}'" for path in chunk_paths), encoding="utf-8")
    if on_progress:
        on_progress(90, "TTS: đang ghép các đoạn giọng đọc")
    _run_command(
        [
            ffmpeg_path,
            "-y",
            "-hide_banner",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat),
            "-ac",
            "2",
            "-ar",
            "48000",
            str(output),
        ],
        on_log=on_log,
        cancel_event=cancel_event,
        error_message="FFmpeg ghép audio TTS thất bại.",
    )
    if on_progress:
        on_progress(100, "TTS: hoàn tất giọng đọc")
    return str(output)


def get_audio_duration(path: str, ffprobe_path: str = "ffprobe") -> float:
    duration = _probe_duration(path, ffprobe_path)
    if duration <= 0:
        raise ValueError(f"Không đọc được thời lượng audio: {path}")
    return duration


def prepare_background_video(
    video_path: str,
    output_path: str,
    *,
    duration: float,
    options: StorytellingOptions,
    on_log: Callable[[str], None] | None = None,
    cancel_event: Event | None = None,
) -> str:
    if not video_path:
        return _create_default_background(
            output_path, duration=duration, options=options, on_log=on_log, cancel_event=cancel_event
        )
    return _render_video_segment(
        video_path, output_path, duration=duration, options=options, on_log=on_log, cancel_event=cancel_event
    )


def prepare_image_slideshow(
    image_paths: list[str],
    output_path: str,
    *,
    duration: float,
    options: StorytellingOptions,
    on_log: Callable[[str], None] | None = None,
    cancel_event: Event | None = None,
) -> str:
    return build_mixed_timeline(
        video_paths=[],
        image_paths=image_paths,
        output_path=output_path,
        duration=duration,
        options=options,
        on_log=on_log,
        cancel_event=cancel_event,
    )


def generate_subtitle_from_text(text: str, duration: float) -> list[tuple[float, float, str]]:
    segments = split_story_text(text)
    if not segments:
        return []
    total_weight = sum(max(1, len(item.split())) for item in segments)
    cursor = 0.0
    result: list[tuple[float, float, str]] = []
    for index, segment in enumerate(segments, start=1):
        weight = max(1, len(segment.split()))
        part_duration = max(1.2, duration * weight / max(1, total_weight))
        end = duration if index == len(segments) else min(duration, cursor + part_duration)
        result.append((cursor, max(cursor + 0.4, end), segment))
        cursor = end
        if cursor >= duration:
            break
    return result


def create_srt_from_text(text: str, output_path: str, *, duration: float) -> str:
    subtitles = generate_subtitle_from_text(text, duration)
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    blocks = []
    for index, (start, end, body) in enumerate(subtitles, start=1):
        blocks.append(f"{index}\n{_srt_time(start)} --> {_srt_time(end)}\n{body}")
    path.write_text("\n\n".join(blocks), encoding="utf-8")
    return str(path)


def mix_voice_and_music(
    background_path: str,
    voice_path: str,
    output_path: str,
    *,
    music_path: str = "",
    subtitle_path: str = "",
    duration: float,
    options: StorytellingOptions,
    on_log: Callable[[str], None] | None = None,
    on_progress: Callable[[int, str], None] | None = None,
    cancel_event: Event | None = None,
) -> str:
    args = [options.ffmpeg_path, "-y", "-hide_banner", "-i", background_path, "-i", voice_path]
    music_index = None
    if options.music_enabled and music_path:
        music_index = 2
        args.extend(["-stream_loop", "-1", "-i", music_path])

    # Logo dai: them lam input rieng de overlay co dinh, chi khi file ton tai.
    logo_index = None
    if options.logo_path and Path(options.logo_path).is_file():
        # Index input = so co "-i" da xuat hien (moi input deu co dung 1 "-i").
        logo_index = sum(1 for a in args if a == "-i")
        args.extend(["-i", options.logo_path])

    filter_parts = []
    video_label = "[0:v:0]"
    if subtitle_path:
        filter_parts.append(f"{video_label}{_subtitle_filter(subtitle_path, options)}[vsub]")
        video_label = "[vsub]"
    if logo_index is not None:
        pos = (options.logo_position or "top_left").lower()
        margin = max(0, int(options.logo_margin))
        coords = {
            "top_left": f"{margin}:{margin}",
            "top_right": f"W-w-{margin}:{margin}",
            "bottom_left": f"{margin}:H-h-{margin}",
            "bottom_right": f"W-w-{margin}:H-h-{margin}",
        }.get(pos, f"{margin}:{margin}")
        opacity = max(0.0, min(1.0, float(options.logo_opacity)))
        logo_h = max(8, int(options.logo_height))
        # Scale logo theo chieu cao co dinh (giu ti le), ap alpha mo de chim diu,
        # roi overlay len video. format=auto giu kenh alpha cua PNG.
        filter_parts.append(
            f"[{logo_index}:v]scale=-1:{logo_h},format=rgba,"
            f"colorchannelmixer=aa={opacity:.3f}[logo]"
        )
        filter_parts.append(
            f"{video_label}[logo]overlay={coords}:format=auto[vlogo]"
        )
        video_label = "[vlogo]"
    filter_parts.append(f"{video_label}format=yuv420p[vout]")
    filter_parts.append(
        f"[1:a:0]volume={max(0.0, options.voice_volume):.3f},aresample=48000,atrim=0:{duration:.3f}[voicebase]"
    )
    if music_index is not None and options.duck_music:
        filter_parts.append("[voicebase]asplit=2[voice][voice_sc]")
    else:
        filter_parts.append("[voicebase]anull[voice]")
    audio_inputs = ["[voice]"]
    if music_index is not None:
        music_chain = (
            f"[{music_index}:a:0]volume={max(0.0, options.music_volume):.3f},aresample=48000,atrim=0:{duration:.3f}"
        )
        if options.duck_music:
            music_chain += "[musicraw]"
            filter_parts.append(music_chain)
            filter_parts.append(
                "[musicraw][voice_sc]sidechaincompress=threshold=0.04:ratio=8:attack=25:release=350[music]"
            )
        else:
            music_chain += "[music]"
            filter_parts.append(music_chain)
        audio_inputs.append("[music]")
    filter_parts.append(
        f"{''.join(audio_inputs)}amix=inputs={len(audio_inputs)}:duration=first:dropout_transition=0:normalize=0,alimiter=limit=0.97[aout]"
    )

    args.extend(["-filter_complex", ";".join(filter_parts), "-map", "[vout]", "-map", "[aout]"])
    args.extend(
        [
            "-t",
            f"{duration:.3f}",
            "-r",
            str(options.fps),
            "-c:v",
            "libx264",
            "-preset",
            _quality_preset(options.quality),
            "-crf",
            str(_quality_crf(options.quality)),
        ]
    )
    args.extend(["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", output_path])
    _run_command(
        args,
        on_log=on_log,
        on_progress=on_progress,
        cancel_event=cancel_event,
        expected_duration=duration,
        progress_start=70,
        progress_end=98,
        error_message="FFmpeg render video kể chuyện thất bại.",
    )
    return output_path


def render_storytelling_video(
    options: StorytellingOptions,
    *,
    tts_provider=None,
    on_log: Callable[[str], None] | None = None,
    on_progress: Callable[[int, str], None] | None = None,
    cancel_event: Event | None = None,
) -> StorytellingResult:
    started = time.monotonic()
    validate_storytelling_input(options)
    output_path = export_storytelling_video(options)
    work_dir = Path(output_path).with_suffix("")
    work_dir.mkdir(parents=True, exist_ok=True)
    if on_progress:
        on_progress(5, "Đã kiểm tra dữ liệu đầu vào")

    if options.use_tts:
        voice_path = str(work_dir / "voice.wav")
        if on_progress:
            on_progress(6, "Đang tạo giọng đọc")

        def _tts_progress(value: int, message: str) -> None:
            if not on_progress:
                return
            safe_value = max(0, min(100, int(value)))
            mapped = 6 + int(safe_value / 100 * 18)
            on_progress(min(24, max(6, mapped)), message)

        generate_tts_from_text(
            options.story_text,
            voice_path,
            tts_provider,
            voice=_raw_voice(options.tts_voice),
            rate=options.tts_rate,
            pitch=options.tts_pitch,
            ffmpeg_path=options.ffmpeg_path,
            on_log=on_log,
            on_progress=_tts_progress,
            cancel_event=cancel_event,
        )
    else:
        voice_path = options.audio_path
    duration = get_audio_duration(voice_path, options.ffprobe_path)
    if on_progress:
        on_progress(25, f"Audio dài {duration:.1f}s")

    assets = collect_background_assets(options)
    background_path = str(work_dir / "background.mp4")
    if assets["videos"] and not options.mixed_timeline and not assets["images"]:
        prepare_background_video(
            assets["videos"][0],
            background_path,
            duration=duration,
            options=options,
            on_log=on_log,
            cancel_event=cancel_event,
        )
    elif assets["images"] and not options.mixed_timeline and not assets["videos"]:
        prepare_image_slideshow(
            assets["images"],
            background_path,
            duration=duration,
            options=options,
            on_log=on_log,
            cancel_event=cancel_event,
        )
    else:
        build_mixed_timeline(
            video_paths=assets["videos"],
            image_paths=assets["images"],
            output_path=background_path,
            duration=duration,
            options=options,
            on_log=on_log,
            cancel_event=cancel_event,
        )
    if on_progress:
        on_progress(55, "Đã dựng nền video/slideshow")

    subtitle_path = ""
    if options.subtitle_enabled:
        if options.srt_path:
            subtitle_path = options.srt_path
        elif options.story_text.strip():
            subtitle_path = create_srt_from_text(options.story_text, str(work_dir / "subtitle.srt"), duration=duration)
    if on_progress:
        on_progress(68, "Đã chuẩn bị phụ đề")

    mix_voice_and_music(
        background_path,
        voice_path,
        output_path,
        music_path=options.music_path,
        subtitle_path=subtitle_path,
        duration=duration,
        options=options,
        on_log=on_log,
        on_progress=on_progress,
        cancel_event=cancel_event,
    )
    if options.cleanup_temp:
        shutil.rmtree(work_dir, ignore_errors=True)
    if on_progress:
        on_progress(100, "Hoàn tất video kể chuyện")
    return StorytellingResult(
        output_path=output_path,
        voice_path=voice_path,
        subtitle_path=subtitle_path,
        background_path=background_path,
        duration=duration,
        report={"elapsed_seconds": round(time.monotonic() - started, 3), "options": _safe_options_dict(options)},
    )


def export_storytelling_video(options: StorytellingOptions) -> str:
    folder = Path(options.output_folder or "outputs")
    folder.mkdir(parents=True, exist_ok=True)
    name = (options.output_name or "").strip()
    if not name:
        name = f"story_video_{datetime.now().strftime('%Y%m%d_%H%M%S')}.mp4"
    if not name.lower().endswith(".mp4"):
        name += ".mp4"
    return str(folder / _safe_filename(name))


def collect_background_assets(options: StorytellingOptions) -> dict[str, list[str]]:
    videos = [
        str(Path(path)) for path in options.background_videos if path and Path(path).suffix.lower() in VIDEO_EXTENSIONS
    ]
    images = [
        str(Path(path)) for path in options.background_images if path and Path(path).suffix.lower() in IMAGE_EXTENSIONS
    ]
    for folder in options.image_folders:
        root = Path(folder)
        if root.exists() and root.is_dir():
            images.extend(str(path) for path in sorted(root.rglob("*")) if path.suffix.lower() in IMAGE_EXTENSIONS)
    return {"videos": videos, "images": images}


def _interleave_assets(
    video_paths: list[str], image_paths: list[str]
) -> list[tuple[str, str]]:
    """Xen ke video (B-roll that) va anh AI thanh mot chuoi xen nhau.

    Phan bo deu B-roll vao giua cac anh thay vi don tat ca vao mot cho. Khi mot
    ben het, phan con lai duoc noi tiep. Giu thu tu tuong doi cua tung loai.
    Vi du: 2 video + 4 anh -> image, video, image, video, image, image
    (footage that rai deu, mo dau bang anh de vao de tai roi chen B-roll).
    """
    videos = [("video", path) for path in video_paths]
    images = [("image", path) for path in image_paths]
    if not videos:
        return images
    if not images:
        return videos
    # Rai video deu vao day anh: cu sau moi `step` anh thi chen 1 video.
    step = max(1, len(images) // len(videos))
    merged: list[tuple[str, str]] = []
    vi = 0
    for idx, image_asset in enumerate(images):
        merged.append(image_asset)
        if vi < len(videos) and (idx + 1) % step == 0:
            merged.append(videos[vi])
            vi += 1
    # Con video chua chen (vi anh it hon vi tri can) thi noi tiep o cuoi.
    while vi < len(videos):
        merged.append(videos[vi])
        vi += 1
    return merged


def build_mixed_timeline(
    *,
    video_paths: list[str],
    image_paths: list[str],
    output_path: str,
    duration: float,
    options: StorytellingOptions,
    on_log: Callable[[str], None] | None = None,
    cancel_event: Event | None = None,
) -> str:
    if duration <= 0:
        raise ValueError("Thời lượng timeline phải lớn hơn 0.")
    # Xen ke B-roll (video that: logo dai, canh quay) voi anh AI de tang do tin cay
    # tin tuc. Truoc day noi [tat ca video] + [tat ca anh] khien B-roll bi don thanh
    # mot cum dau timeline; xen ke giup footage that rai deu, nhip giong ban tin that.
    assets: list[tuple[str, str]] = _interleave_assets(video_paths, image_paths)
    if not assets:
        return _create_default_background(
            output_path, duration=duration, options=options, on_log=on_log, cancel_event=cancel_event
        )

    temp_dir = Path(output_path).with_suffix(".segments")
    temp_dir.mkdir(parents=True, exist_ok=True)
    segment_paths: list[Path] = []
    cursor = 0.0
    index = 0
    while cursor < duration - 0.05:
        _check_cancel(cancel_event)
        kind, path = assets[index % len(assets)]
        remaining = duration - cursor
        segment_duration = min(remaining, _asset_segment_duration(kind, path, options))
        segment_path = temp_dir / f"segment_{len(segment_paths) + 1:04d}.mp4"
        if on_log:
            on_log(f"Timeline: dựng đoạn {len(segment_paths) + 1}, {kind}, {segment_duration:.1f}s.")
        if kind == "video":
            _render_video_segment(
                path,
                str(segment_path),
                duration=segment_duration,
                options=options,
                on_log=on_log,
                cancel_event=cancel_event,
            )
        else:
            _render_image_segment(
                path,
                str(segment_path),
                duration=segment_duration,
                options=options,
                on_log=on_log,
                cancel_event=cancel_event,
            )
        segment_paths.append(segment_path)
        cursor += segment_duration
        index += 1

    concat = temp_dir / "concat.txt"
    concat.write_text("\n".join(f"file '{_ffconcat_path(path)}'" for path in segment_paths), encoding="utf-8")
    _run_command(
        [
            options.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat),
            "-c",
            "copy",
            output_path,
        ],
        on_log=on_log,
        cancel_event=cancel_event,
        error_message="FFmpeg nối timeline nền thất bại.",
    )
    return output_path


def _with_transition(vf: str, options: "StorytellingOptions", duration: float) -> str:
    """Them fade in/out ngan o hai dau segment de cat canh muot nhu ban tin.

    Chi ap khi transition_seconds > 0. Fade duoc gan o CUOI chuoi vf (sau khi anh/
    video da scale + zoompan), nen khong anh huong Ken Burns. Thoi luong fade duoc
    kep toi da 1/3 do dai segment de khong nuot mat noi dung o canh ngan.
    """
    fade = max(0.0, float(getattr(options, "transition_seconds", 0.0)))
    if fade <= 0.0 or duration <= 0.0:
        return vf
    fade = min(fade, duration / 3.0)
    out_start = max(0.0, duration - fade)
    return (
        f"{vf},fade=t=in:st=0:d={fade:.3f},"
        f"fade=t=out:st={out_start:.3f}:d={fade:.3f}"
    )


def _render_video_segment(
    path: str, output_path: str, *, duration: float, options: StorytellingOptions, on_log=None, cancel_event=None
) -> str:
    _run_command(
        [
            options.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-stream_loop",
            "-1",
            "-t",
            f"{duration:.3f}",
            "-i",
            path,
            "-an",
            "-vf",
            _with_transition(_fit_filter(options), options, duration),
            "-r",
            str(options.fps),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "28",
            "-pix_fmt",
            "yuv420p",
            output_path,
        ],
        on_log=on_log,
        cancel_event=cancel_event,
        error_message="FFmpeg dựng đoạn video nền thất bại.",
    )
    return output_path


def _render_image_segment(
    path: str, output_path: str, *, duration: float, options: StorytellingOptions, on_log=None, cancel_event=None
) -> str:
    # Luu y: voi zoompan, -t PHAI dat o phia OUTPUT (sau -vf). zoompan sinh d={frames}
    # frame cho MOI frame input; ket hop -loop 1 (input vo han) + -t o input side se
    # khien so frame no ra, output dai gap nhieu lan duration mong muon. Dat -t o output
    # cat dung so frame = duration * fps.
    _run_command(
        [
            options.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-loop",
            "1",
            "-i",
            path,
            "-an",
            "-vf",
            _with_transition(_image_filter(options, duration), options, duration),
            "-r",
            str(options.fps),
            "-t",
            f"{duration:.3f}",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "28",
            "-pix_fmt",
            "yuv420p",
            output_path,
        ],
        on_log=on_log,
        cancel_event=cancel_event,
        error_message="FFmpeg dựng ảnh thành video thất bại.",
    )
    return output_path


def _create_default_background(
    output_path: str, *, duration: float, options: StorytellingOptions, on_log=None, cancel_event=None
) -> str:
    _run_command(
        [
            options.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-f",
            "lavfi",
            "-i",
            f"color=c=0x111111:s={options.width}x{options.height}:r={options.fps}:d={duration:.3f}",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "28",
            "-pix_fmt",
            "yuv420p",
            output_path,
        ],
        on_log=on_log,
        cancel_event=cancel_event,
        error_message="FFmpeg tạo nền mặc định thất bại.",
    )
    return output_path


def _fit_filter(options: StorytellingOptions) -> str:
    width, height = int(options.width), int(options.height)
    mode = (options.fit_mode or "crop").lower()
    if mode == "stretch":
        return f"scale={width}:{height},setsar=1,format=yuv420p"
    if mode == "blur":
        return (
            "split=2[bg][fg];"
            f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},boxblur=24:2[bg];"
            f"[fg]scale={width}:{height}:force_original_aspect_ratio=decrease[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,format=yuv420p"
        )
    if mode == "contain":
        return f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,format=yuv420p"
    return f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1,format=yuv420p"


def _image_filter(options: StorytellingOptions, duration: float) -> str:
    effect = (options.image_effect or "").lower()
    base = _fit_filter(options)
    if effect in {"zoom_in", "zoom out nhẹ", "zoom_out", "ken_burns", "random"}:
        frames = max(1, int(math.ceil(duration * options.fps)))
        # Zoom luot DEU suot ca segment thay vi cham cap som roi dung yen.
        # Tinh buoc tang/frame = tong bien thien zoom / so frame -> canh dai zoom
        # cham hon, canh ngan nhanh hon, nhung luon trai deu, khong giat o dau.
        zoom_total = 0.08  # zoom toi da 1.08 (phong to 8%)
        step = zoom_total / max(1, frames)
        if effect == "zoom_out":
            zoom = f"max(zoom-{step:.6f},1.0)"
        else:
            zoom = f"min(zoom+{step:.6f},{1.0 + zoom_total:.3f})"
        # Ken Burns muot: zoompan lam tron x/y ve pixel nguyen moi frame -> jitter.
        # Render zoompan o 4x output roi downscale bicubic ve output: buoc lam tron
        # chi con ~1/4 pixel sau khi thu nho -> rung giam ro, anh net hon.
        sw, sh = options.width * 4, options.height * 4
        return (
            f"scale={sw}:{sh}:force_original_aspect_ratio=increase,"
            f"crop={sw}:{sh},"
            f"zoompan=z='{zoom}':d={frames}:"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"s={sw}x{sh}:fps={options.fps},"
            f"scale={options.width}:{options.height}:flags=bicubic,"
            f"format=yuv420p,setsar=1"
        )
    if effect == "fade":
        return f"{base},fade=t=in:st=0:d=0.35,fade=t=out:st={max(0.0, duration - 0.35):.3f}:d=0.35"
    return base


# Moi anh xuat hien toi thieu 5.5s -> zoom luot cham, de chiu, khong gap gap.
MIN_IMAGE_SCENE_SECONDS = 5.5

def _asset_segment_duration(kind: str, path: str, options: StorytellingOptions) -> float:
    if kind == "image":
        return max(MIN_IMAGE_SCENE_SECONDS, float(options.image_duration or 4.0))
    return max(2.0, min(8.0, float(options.image_duration or 6.0) * 1.5))


def _run_command(
    command: list[str],
    *,
    on_log: Callable[[str], None] | None = None,
    on_progress: Callable[[int, str], None] | None = None,
    cancel_event: Event | None = None,
    expected_duration: float = 0.0,
    progress_start: int = 0,
    progress_end: int = 98,
    error_message: str,
) -> None:
    started = time.monotonic()
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace"
    )
    tail: list[str] = []
    assert process.stderr is not None
    for line in process.stderr:
        if cancel_event and cancel_event.is_set():
            process.terminate()
            raise RuntimeError("Đã hủy xử lý kể chuyện.")
        clean = line.strip()
        if clean:
            tail.append(clean)
            tail = tail[-80:]
            if on_log and ("time=" in clean or "error" in clean.lower() or "invalid" in clean.lower()):
                on_log(f"FFmpeg: {clean}")
            if on_progress and expected_duration > 0:
                rendered = _parse_ffmpeg_time(clean)
                if rendered is not None:
                    span = max(1, int(progress_end) - int(progress_start))
                    value = int(progress_start) + int(rendered / expected_duration * span)
                    on_progress(min(int(progress_end), max(int(progress_start), value)), "Đang render video kể chuyện")
    return_code = process.wait()
    if return_code != 0:
        raise RuntimeError("\n".join(tail[-20:]) or error_message)
    if on_log:
        on_log(f"FFmpeg hoàn tất sau {time.monotonic() - started:.1f}s.")


def _probe_duration(path: str, ffprobe_path: str) -> float:
    _ensure_binary(ffprobe_path, "FFprobe")
    completed = subprocess.run(
        [ffprobe_path, "-v", "error", "-show_entries", "format=duration", "-of", "json", path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=60,
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or "FFprobe đọc duration thất bại.")
    data = json.loads(completed.stdout or "{}")
    return float((data.get("format") or {}).get("duration") or 0.0)


def _ensure_binary(binary: str, label: str) -> None:
    candidate = (binary or "").strip()
    if candidate and (Path(candidate).exists() or shutil.which(candidate)):
        return
    raise FileNotFoundError(f"Không tìm thấy {label}. Hãy cấu hình đường dẫn {label} trong Settings.")


def _subtitle_filter(subtitle_path: str, options: StorytellingOptions) -> str:
    style = _subtitle_force_style(options)
    return f"subtitles='{_escape_filter_path(subtitle_path)}':force_style='{_escape_filter_value(style)}'"


def _subtitle_force_style(options: StorytellingOptions) -> str:
    style_key = _ascii_key(options.subtitle_style)
    position_key = _ascii_key(options.subtitle_position)
    if "top" in position_key or position_key.startswith("tren"):
        alignment = 8
        margin_v = 80
    elif "middle" in position_key or "center" in position_key or position_key.startswith("giua"):
        alignment = 5
        margin_v = 40
    else:
        alignment = 2
        margin_v = 90

    font_size = max(12, int(options.subtitle_font_size or 52))
    outline = max(0.0, float(options.subtitle_outline_width or 0.0))
    shadow = 1 if any(key in style_key for key in ("tiktok", "story", "youtube")) else 0
    bold = -1 if any(key in style_key for key in ("tiktok", "story", "karaoke")) else 0
    border_style = 3 if options.subtitle_background else 1
    back_alpha = 96 if options.subtitle_background else 255
    return ",".join(
        [
            "FontName=Arial",
            f"FontSize={font_size}",
            f"PrimaryColour={_ass_color(options.subtitle_color, 0)}",
            f"OutlineColour={_ass_color(options.subtitle_outline_color, 0)}",
            f"BackColour={_ass_color('#000000', back_alpha)}",
            f"Outline={outline:.1f}",
            f"Shadow={shadow}",
            f"Bold={bold}",
            f"BorderStyle={border_style}",
            f"Alignment={alignment}",
            f"MarginV={margin_v}",
        ]
    )


def _ass_color(value: str, alpha: int) -> str:
    text = (value or "").strip().lstrip("#")
    if len(text) == 3:
        text = "".join(char * 2 for char in text)
    if not re.fullmatch(r"[0-9a-fA-F]{6}", text):
        text = "FFFFFF"
    red, green, blue = text[0:2], text[2:4], text[4:6]
    return f"&H{max(0, min(255, int(alpha))):02X}{blue.upper()}{green.upper()}{red.upper()}"


def _ascii_key(value: str) -> str:
    normalized = unicodedata.normalize("NFD", value or "")
    return "".join(char for char in normalized if unicodedata.category(char) != "Mn").casefold()


def _split_tts_chunks(text: str, max_chars: int) -> list[str]:
    sentences = split_story_text(text)
    chunks: list[str] = []
    current = ""
    for sentence in sentences or [text]:
        candidate = f"{current} {sentence}".strip()
        if current and len(candidate) > max_chars:
            chunks.append(current)
            current = sentence
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def _quality_preset(value: str) -> str:
    return {"fast": "veryfast", "balanced": "medium", "quality": "slow"}.get((value or "").lower(), "medium")


def _quality_crf(value: str) -> int:
    return {"fast": 28, "balanced": 23, "quality": 19}.get((value or "").lower(), 23)


def _raw_voice(value: str) -> str:
    text = (value or "").strip()
    for prefix in ("melo:", "piper:", "edge:", "fpt:", "elevenlabs:", "system:", "custom:"):
        if text.lower().startswith(prefix):
            return text[len(prefix) :].strip()
    return text


def _safe_filename(value: str) -> str:
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    return safe or f"story_video_{datetime.now().strftime('%Y%m%d_%H%M%S')}.mp4"


def _safe_options_dict(options: StorytellingOptions) -> dict:
    data = asdict(options)
    return {key: value for key, value in data.items() if key not in {"story_text"}}


def _srt_time(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    hours, rest = divmod(ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _escape_filter_path(path: str) -> str:
    return str(Path(path)).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def _escape_filter_value(value: str) -> str:
    return (value or "").replace("\\", "\\\\").replace("'", "\\'")


def _ffconcat_path(path: Path) -> str:
    return str(path.resolve()).replace("\\", "/").replace("'", "'\\''")


def _parse_ffmpeg_time(line: str) -> float | None:
    match = re.search(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", line)
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _check_cancel(cancel_event: Event | None) -> None:
    if cancel_event and cancel_event.is_set():
        raise RuntimeError("Đã hủy xử lý kể chuyện.")
