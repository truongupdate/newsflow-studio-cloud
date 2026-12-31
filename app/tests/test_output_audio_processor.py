from __future__ import annotations

from pathlib import Path

from app.core.output_audio_processor import OutputAudioOptions, OutputAudioProcessor


class FakeFfmpegService:
    ffmpeg_path = "ffmpeg-test"

    def __init__(self):
        self.commands: list[list[str]] = []

    def validate_input_file(self, path: str, **kwargs):
        del kwargs
        source = Path(path)
        if not source.exists():
            raise FileNotFoundError(path)
        return source

    def probe_duration(self, path: str) -> float:
        del path
        return 12.5

    def run_command(self, args: list[str], **kwargs):
        del kwargs
        self.commands.append(args)
        output = Path(args[-1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"audio")
        return 0


def _media_files(tmp_path):
    original = tmp_path / "original.wav"
    voice = tmp_path / "voice.wav"
    original.write_bytes(b"RIFF" + b"0" * 128)
    voice.write_bytes(b"RIFF" + b"1" * 128)
    return original, voice


def test_output_audio_replace_mode_uses_voice_only_and_target_duration(tmp_path):
    original, voice = _media_files(tmp_path)
    output = tmp_path / "final_audio.aac"
    ffmpeg = FakeFfmpegService()
    processor = OutputAudioProcessor(ffmpeg)

    command = processor.build_command(
        str(original),
        str(voice),
        str(output),
        target_duration_seconds=10.0,
        options=OutputAudioOptions(mode="replace", voice_volume=1.4),
    )
    command_text = " ".join(command)

    assert "-i " + str(voice) in command_text
    assert "volume=1.400[voice]" in command_text
    assert "atrim=0:10.000" in command_text
    assert "apad=whole_dur=10.000" in command_text
    assert "loudnorm=I=-16:LRA=11:TP=-1.5" in command_text
    assert "-c:a aac -b:a 192k" in command_text
    assert "sidechaincompress" not in command_text


def test_output_audio_ducking_mix_uses_sidechaincompress_and_configured_volumes(tmp_path):
    original, voice = _media_files(tmp_path)
    output = tmp_path / "final_audio.wav"
    processor = OutputAudioProcessor(FakeFfmpegService())

    command = processor.build_command(
        str(original),
        str(voice),
        str(output),
        target_duration_seconds=8.25,
        options=OutputAudioOptions(mode="ducking_mix", ducking_db=-24, original_volume=0.75, voice_volume=1.25),
    )
    command_text = " ".join(command)

    assert "volume=0.750[orig]" in command_text
    assert "volume=1.250,asplit=2[voice_mix][voice_sc]" in command_text
    assert "sidechaincompress=threshold=0.015:ratio=" in command_text
    assert "amix=inputs=2:duration=longest" in command_text
    assert "atrim=0:8.250" in command_text
    assert "apad=whole_dur=8.250" in command_text
    assert "-c:a pcm_s16le" in command_text


def test_output_audio_subtitles_only_ignores_voice_input_and_keeps_original(tmp_path):
    original, voice = _media_files(tmp_path)
    output = tmp_path / "final_audio.aac"
    processor = OutputAudioProcessor(FakeFfmpegService())

    command = processor.build_command(
        str(original),
        str(voice),
        str(output),
        target_duration_seconds=6.0,
        options=OutputAudioOptions(mode="subtitles_only", original_volume=0.9),
    )
    command_text = " ".join(command)

    assert command.count("-i") == 1
    assert str(voice) not in command
    assert "volume=0.900[orig]" in command_text
    assert "sidechaincompress" not in command_text
    assert "amix=inputs=2" not in command_text


def test_output_audio_process_resolves_duration_runs_command_and_logs(tmp_path):
    original, voice = _media_files(tmp_path)
    output = tmp_path / "final_audio.wav"
    ffmpeg = FakeFfmpegService()
    logs: list[str] = []

    result = OutputAudioProcessor(ffmpeg).process(
        str(original),
        str(voice),
        str(output),
        options=OutputAudioOptions(mode="ducking_mix", ducking_db=-18),
        on_log=logs.append,
    )

    assert output.exists()
    assert result.target_duration == 12.5
    assert result.mode == "ducking_mix"
    assert ffmpeg.commands
    assert any("mode=ducking_mix" in line for line in logs)
    assert any("hoàn tất" in line for line in logs)


def test_output_audio_subtitles_only_process_allows_missing_voice_file(tmp_path):
    original, _voice = _media_files(tmp_path)
    output = tmp_path / "final_audio.wav"
    ffmpeg = FakeFfmpegService()

    result = OutputAudioProcessor(ffmpeg).process(
        str(original),
        str(tmp_path / "missing_voice.wav"),
        str(output),
        target_duration_seconds=3.0,
        options=OutputAudioOptions(mode="subtitles_only"),
    )

    assert result.voice_audio == ""
    assert result.warnings
    assert output.exists()
