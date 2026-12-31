from app.core.audio import AudioProcessor


def test_mix_voice_uses_loudnorm_limiter_and_stereo_resample(monkeypatch, tmp_path):
    video = tmp_path / "video.mp4"
    voice = tmp_path / "voice.wav"
    output = tmp_path / "out.mp4"
    video.write_bytes(b"video")
    voice.write_bytes(b"voice")
    captured = {}

    def fake_run(self, args, *, cancel_event=None, on_log=None):
        del self, cancel_event, on_log
        captured["args"] = args

    monkeypatch.setattr(AudioProcessor, "_run", fake_run)

    AudioProcessor("ffmpeg").mix_voice(str(video), str(voice), str(output))

    command_text = " ".join(captured["args"])
    assert "aresample=48000:async=1:first_pts=0" in command_text
    assert "aformat=sample_fmts=fltp:channel_layouts=stereo" in command_text
    assert "loudnorm=I=-16:LRA=11:TP=-1.5" in command_text
    assert "alimiter=limit=0.95" in command_text
