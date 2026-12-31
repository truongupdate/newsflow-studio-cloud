from app.core.models.render import AudioMixConfig, RenderConfig, VideoTransformConfig
from app.core.render.ffmpeg_builder import (
    FfmpegCommandBuilder,
    best_available_encoder,
    format_command,
    is_gpu_encoder,
    normalize_encoder_preset,
    resolve_encoder_for_hardware_accel,
)


def test_render_builder_adds_aspect_filter_and_preview_limit(tmp_path):
    builder = FfmpegCommandBuilder("ffmpeg")
    output = tmp_path / "preview.mp4"
    command = builder.build_render(
        "input.mp4",
        str(output),
        transform=VideoTransformConfig(aspect_preset="9:16", flip_horizontal=True),
        audio=AudioMixConfig(original_audio_volume=0.4),
        render=RenderConfig.preview(str(output)),
    )

    command_text = format_command(command)

    assert "-vf" in command
    assert "scale=1080:1920" in command_text
    assert "hflip" in command_text
    assert "-t" in command
    assert "30.000" in command_text
    assert str(output) in command


def test_render_builder_uses_timeline_range_only_when_enabled(tmp_path):
    builder = FfmpegCommandBuilder("ffmpeg")
    output = tmp_path / "range.mp4"
    render = RenderConfig.final(str(output))
    render.use_timeline_range = True
    render.clip_start_ms = 5000
    render.clip_end_ms = 17000
    command = builder.build_render(
        "input.mp4",
        str(output),
        transform=VideoTransformConfig(),
        audio=AudioMixConfig(),
        render=render,
    )

    command_text = format_command(command)

    assert "-ss" in command
    assert "-t" in command
    assert "5.000" in command_text
    assert "12.000" in command_text
    assert command.index("-ss") < command.index("-i")


def test_render_builder_final_export_has_no_preview_trim(tmp_path):
    builder = FfmpegCommandBuilder("ffmpeg")
    output = tmp_path / "final.mp4"
    command = builder.build_render(
        "input.mp4",
        str(output),
        transform=VideoTransformConfig(),
        audio=AudioMixConfig(),
        render=RenderConfig.final(str(output)),
    )

    assert "-t" not in command
    assert "-ss" not in command


def test_render_builder_keeps_output_seek_when_burning_subtitles(tmp_path):
    builder = FfmpegCommandBuilder("ffmpeg")
    output = tmp_path / "range.mp4"
    render = RenderConfig.final(str(output))
    render.use_timeline_range = True
    render.clip_start_ms = 5000
    render.clip_end_ms = 17000
    render.burn_subtitles = True
    render.subtitle_path = str(tmp_path / "subs.ass")
    command = builder.build_render(
        "input.mp4",
        str(output),
        transform=VideoTransformConfig(),
        audio=AudioMixConfig(),
        render=render,
    )

    assert "-ss" in command
    assert command.index("-ss") > command.index("-i")


def test_render_builder_keeps_libx264_when_gpu_checkbox_enabled(tmp_path):
    builder = FfmpegCommandBuilder("ffmpeg")
    output = tmp_path / "final.mp4"
    render = RenderConfig.final(str(output))
    render.encoder = "libx264"
    render.use_gpu = True

    command = builder.build_render(
        "input.mp4",
        str(output),
        transform=VideoTransformConfig(),
        audio=AudioMixConfig(),
        render=render,
    )

    command_text = format_command(command)

    assert "-c:v libx264" in command_text
    assert "h264_nvenc" not in command_text


def test_render_builder_normalizes_cpu_encoder_options(tmp_path):
    builder = FfmpegCommandBuilder("ffmpeg")
    output = tmp_path / "final.mp4"
    render = RenderConfig.final(str(output))
    render.crf = 99
    render.preset = "bad-preset"

    command = builder.build_render(
        "input.mp4",
        str(output),
        transform=VideoTransformConfig(),
        audio=AudioMixConfig(),
        render=render,
    )
    command_text = format_command(command)

    assert "-preset medium" in command_text
    assert "-crf 51" in command_text
    assert "-pix_fmt yuv420p" in command_text
    assert "-max_muxing_queue_size 1024" in command_text
    assert "-movflags +faststart" in command_text


def test_render_builder_uses_nvenc_cq_and_normalized_preset(tmp_path):
    builder = FfmpegCommandBuilder("ffmpeg")
    output = tmp_path / "final.mp4"
    render = RenderConfig.final(str(output))
    render.encoder = "h264_nvenc"
    render.use_gpu = True
    render.crf = -10
    render.preset = "fast"

    command = builder.build_render(
        "input.mp4",
        str(output),
        transform=VideoTransformConfig(),
        audio=AudioMixConfig(),
        render=render,
    )
    command_text = format_command(command)

    assert "-c:v h264_nvenc" in command_text
    assert "-cq 0" in command_text
    assert "-preset p3" in command_text
    assert "-spatial_aq 1" in command_text
    assert "-rc-lookahead 20" in command_text
    assert "-crf" not in command

def test_auto_encoder_prefers_gpu_candidates_before_cpu(monkeypatch):
    best_available_encoder.cache_clear()
    available = {"h264_nvenc": False, "h264_qsv": True, "h264_amf": True}
    monkeypatch.setattr(
        "app.core.render.ffmpeg_builder.ffmpeg_encoder_available",
        lambda ffmpeg_path, encoder: available.get(encoder, encoder == "libx264"),
    )

    assert best_available_encoder("ffmpeg-test") == "h264_qsv"
    assert resolve_encoder_for_hardware_accel("auto", "ffmpeg-test", requested_encoder="libx264") == "h264_qsv"

    best_available_encoder.cache_clear()
    available.update({"h264_nvenc": False, "h264_qsv": False, "h264_amf": True})
    assert best_available_encoder("ffmpeg-test") == "h264_amf"

    best_available_encoder.cache_clear()
    available.update({"h264_nvenc": False, "h264_qsv": False, "h264_amf": False})
    assert best_available_encoder("ffmpeg-test") == "libx264"


def test_render_builder_treats_qsv_and_amf_as_gpu_encoders(tmp_path):
    assert is_gpu_encoder("h264_qsv")
    assert is_gpu_encoder("h264_amf")
    assert normalize_encoder_preset("h264_qsv", "fast") == "fast"
    assert normalize_encoder_preset("h264_amf", "quality") == "quality"

    builder = FfmpegCommandBuilder("ffmpeg")
    output = tmp_path / "qsv.mp4"
    render = RenderConfig.final(str(output))
    render.encoder = "h264_qsv"
    render.use_gpu = True
    render.crf = 19
    render.preset = "fast"

    command = builder.build_render(
        "input.mp4",
        str(output),
        transform=VideoTransformConfig(),
        audio=AudioMixConfig(),
        render=render,
    )
    command_text = format_command(command)

    assert "-c:v h264_qsv" in command_text
    assert "-global_quality 19" in command_text
    assert "-preset fast" in command_text
    assert "-crf" not in command
    assert "-cq" not in command


def test_merge_tts_segments_uses_adelay_and_amix_without_normalize(tmp_path):
    builder = FfmpegCommandBuilder("ffmpeg")
    output = tmp_path / "dub.wav"
    command = builder.build_merge_tts_segments(["a.wav", "b.wav"], [0, 1250], str(output))
    command_text = format_command(command)

    assert "adelay=1250|1250" in command_text
    assert "aresample=48000:async=1:first_pts=0" in command_text
    assert "amix=inputs=2" in command_text
    assert "normalize=0" in command_text
    assert "loudnorm=I=-16:LRA=11:TP=-1.5" in command_text
    assert "alimiter=limit=0.95" in command_text
    assert str(output) in command


def test_render_builder_adds_localized_subtitle_blur_before_burned_subtitles(tmp_path):
    builder = FfmpegCommandBuilder("ffmpeg")
    output = tmp_path / "final.mp4"
    render = RenderConfig.final(str(output))
    render.burn_subtitles = True
    render.subtitle_path = str(tmp_path / "subs.ass")
    render.subtitle_canvas_width = 1024
    render.subtitle_canvas_height = 576
    render.subtitle_region_blur_enabled = True
    render.subtitle_region_blur_strength = 6
    render.subtitle_region_blur_expr = "between(t,0.000,1.200)+between(t,2.000,3.000)"

    command = builder.build_render(
        "input.mp4",
        str(output),
        transform=VideoTransformConfig(),
        audio=AudioMixConfig(),
        render=render,
    )

    command_text = format_command(command)

    assert "-filter_complex" in command
    assert "crop=" in command_text
    assert "boxblur=luma_radius=6" in command_text
    assert "overlay=" in command_text
    assert "enable='between(t,0.000,1.200)+between(t,2.000,3.000)'" in command_text
    assert "subtitles='" in command_text


def test_render_builder_adds_old_subtitle_mask_and_audio_duration_guard(tmp_path):
    builder = FfmpegCommandBuilder("ffmpeg")
    output = tmp_path / "final.mp4"
    render = RenderConfig.final(str(output))
    render.burn_subtitles = True
    render.subtitle_path = str(tmp_path / "subs.ass")
    render.subtitle_canvas_width = 1024
    render.subtitle_canvas_height = 576
    render.old_subtitle_mask_enabled = True
    render.old_subtitle_mask_mode = "box"
    render.old_subtitle_mask_x = 0
    render.old_subtitle_mask_y = 460
    render.old_subtitle_mask_width = 1024
    render.old_subtitle_mask_height = 116
    render.expected_output_duration_ms = 45000
    audio = AudioMixConfig(dub_path="dub.wav", dub_audio_volume=1.35)

    command = builder.build_render(
        "input.mp4",
        str(output),
        transform=VideoTransformConfig(),
        audio=audio,
        render=render,
    )

    command_text = format_command(command)

    assert "-filter_complex" in command
    assert "drawbox=x=0:y=460:w=1024:h=116:color=black@1.0:t=fill" in command_text
    assert "atrim=0:45.000" in command_text
    assert "apad=whole_dur=45.000" in command_text


def test_render_builder_escapes_subtitle_paths_for_windows_filters(tmp_path):
    builder = FfmpegCommandBuilder("ffmpeg")
    output = tmp_path / "final.mp4"
    render = RenderConfig.final(str(output))
    render.burn_subtitles = True
    render.subtitle_path = r"C:\Videos\[demo],cut;1\sub's.ass"

    command = builder.build_render(
        "input.mp4",
        str(output),
        transform=VideoTransformConfig(),
        audio=AudioMixConfig(),
        render=render,
    )
    command_text = format_command(command)

    assert "subtitles='C\\:/Videos/\\[demo\\]\\,cut\\;1/sub\\'s.ass'" in command_text


def test_render_builder_upscales_small_source_to_min_short_side(tmp_path):
    builder = FfmpegCommandBuilder("ffmpeg")
    output = tmp_path / "final.mp4"
    render = RenderConfig.final(str(output))
    render.min_output_short_side = 1080

    command = builder.build_render(
        "input.mp4",
        str(output),
        transform=VideoTransformConfig(),
        audio=AudioMixConfig(),
        render=render,
    )
    command_text = format_command(command)

    assert "-vf" in command
    assert "scale=w=" in command_text
    assert "1080" in command_text
    assert "flags=lanczos" in command_text


def test_render_builder_skips_upscale_when_aspect_preset_set(tmp_path):
    builder = FfmpegCommandBuilder("ffmpeg")
    output = tmp_path / "final.mp4"
    render = RenderConfig.final(str(output))
    render.min_output_short_side = 1080

    command = builder.build_render(
        "input.mp4",
        str(output),
        transform=VideoTransformConfig(aspect_preset="9:16"),
        audio=AudioMixConfig(),
        render=render,
    )
    command_text = format_command(command)

    # Aspect preset already pins the canvas, so no extra min-resolution scale.
    assert "scale=w=" not in command_text
    assert "scale=1080:1920" in command_text


def test_render_builder_upscale_appends_to_subtitle_filter_complex(tmp_path):
    builder = FfmpegCommandBuilder("ffmpeg")
    output = tmp_path / "final.mp4"
    render = RenderConfig.final(str(output))
    render.min_output_short_side = 1080
    render.burn_subtitles = True
    render.subtitle_path = str(tmp_path / "subs.ass")
    render.subtitle_canvas_width = 720
    render.subtitle_canvas_height = 1280
    render.subtitle_region_blur_enabled = True
    render.subtitle_region_blur_strength = 6
    render.subtitle_region_blur_expr = "between(t,0.000,1.200)"

    command = builder.build_render(
        "input.mp4",
        str(output),
        transform=VideoTransformConfig(),
        audio=AudioMixConfig(),
        render=render,
    )
    command_text = format_command(command)

    # Upscale runs in the filter_complex graph after subtitles are burned in.
    assert "[vscaled]" in command_text
    assert "subtitles='" in command_text
    assert command_text.index("subtitles='") < command_text.index("[vscaled]")


def test_render_builder_disables_upscale_when_zero(tmp_path):
    builder = FfmpegCommandBuilder("ffmpeg")
    output = tmp_path / "final.mp4"
    render = RenderConfig.final(str(output))
    render.min_output_short_side = 0

    command = builder.build_render(
        "input.mp4",
        str(output),
        transform=VideoTransformConfig(),
        audio=AudioMixConfig(),
        render=render,
    )
    command_text = format_command(command)

    assert "scale=w=" not in command_text


