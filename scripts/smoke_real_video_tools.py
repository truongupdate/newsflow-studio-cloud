from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.audio import AudioProcessor
from app.core.config import AppConfig
from app.core.media_probe import MediaProbe
from app.core.stt import SpeechToTextService
from app.core.subtitle import SubtitleDocument, SubtitleProcessor
from app.core.subtitle_overlay import SubtitleOverlayOptions, SubtitleOverlayRenderer
from app.core.translator import RewriteMode, SubtitleTranslator
from app.providers.local_provider import LocalMockProvider
from app.providers.tts_custom import CustomTtsProvider
from app.providers.tts_edge import EdgeTtsProvider
from app.providers.tts_piper import PiperTtsProvider


@dataclass(slots=True)
class CaseResult:
    tool: str
    mode: str
    status: str
    seconds: float
    output: str = ""
    detail: str = ""


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke test AI Video Factory Pro tools on a real video.")
    parser.add_argument("--video", required=True, help="Input video path")
    parser.add_argument("--output-root", default=str(ROOT / "outputs" / "real_video_tool_tests"))
    parser.add_argument("--full-stt", action="store_true", help="Also test medium/large-v3 Whisper models")
    args = parser.parse_args()

    video_path = Path(args.video)
    if not video_path.exists():
        raise FileNotFoundError(f"Video không tồn tại: {video_path}")

    run_dir = Path(args.output_root) / time.strftime("%Y%m%d_%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)

    config = AppConfig.load()
    processor = SubtitleProcessor()
    results: list[CaseResult] = []
    context: dict[str, object] = {"video": str(video_path), "run_dir": str(run_dir)}

    audio_path = run_dir / "audio" / f"{safe_name(video_path.stem)}.wav"
    base_document = SubtitleDocument()
    base_ass_path = run_dir / "subtitle" / "base.ass"
    voice_path = ""
    synthetic_voice_path = run_dir / "tts" / "synthetic_voice.mp3"

    results.append(run_case("Media", "ffprobe metadata", lambda: test_probe(config, video_path, context)))
    results.append(run_case("Audio", "extract 16k mono WAV", lambda: test_extract_audio(config, video_path, audio_path)))

    stt_models = ["tiny", "base", "small"]
    if args.full_stt:
        stt_models.extend(["medium", "large-v3"])
    else:
        results.append(
            CaseResult(
                "STT",
                "medium/large-v3",
                "SKIP",
                0.0,
                detail="Bỏ qua mặc định vì tải model rất nặng. Chạy thêm --full-stt nếu muốn test đủ model nặng.",
            )
        )

    for model_name in stt_models:
        result, document, srt_path, ass_path = run_stt_case(config, processor, audio_path, run_dir, model_name)
        results.append(result)
        if result.status == "PASS" and not base_document.lines:
            base_document = document
            base_ass_path = ass_path
            context["base_srt"] = str(srt_path)
            context["base_ass"] = str(ass_path)

    if not base_document.lines:
        write_report(run_dir, results, context)
        print(f"Không có SRT từ STT, dừng các bước phụ thuộc phụ đề. Report: {run_dir / 'report.md'}")
        return 1

    translated_document = base_document
    translated_ass_path = base_ass_path
    translation_result, translated_document, translated_ass_path = test_translation_modes(
        processor, base_document, run_dir
    )
    results.extend(translation_result)
    context["translated_ass"] = str(translated_ass_path)

    tts_results, voice_path = test_tts_modes(config, translated_document, run_dir)
    results.extend(tts_results)
    if voice_path:
        context["voice"] = voice_path

    results.append(
        run_case(
            "Audio",
            "synthetic voice for mix fallback",
            lambda: generate_synthetic_voice(config.ffmpeg_path, synthetic_voice_path),
        )
    )

    render_voice_path = voice_path if voice_path else str(synthetic_voice_path)
    results.extend(test_overlay_modes(config, video_path, translated_ass_path, render_voice_path, run_dir))
    results.extend(test_render_ratio_speed_modes(config, video_path, translated_ass_path, run_dir))
    results.extend(test_encoder_modes(config, video_path, translated_ass_path, run_dir))
    results.append(test_auto_workflow_local(config, video_path, translated_ass_path, render_voice_path, run_dir))

    write_report(run_dir, results, context)
    print(f"Smoke test xong. Report: {run_dir / 'report.md'}")
    print(f"JSON: {run_dir / 'report.json'}")
    print(summary_line(results))
    return 0 if not any(item.status == "FAIL" for item in results) else 2


def run_case(tool: str, mode: str, fn: Callable[[], str | tuple[str, str]]) -> CaseResult:
    start = time.perf_counter()
    try:
        value = fn()
        output = ""
        detail = ""
        if isinstance(value, tuple):
            output, detail = value
        else:
            output = str(value or "")
        return CaseResult(tool, mode, "PASS", round(time.perf_counter() - start, 3), output=output, detail=detail)
    except Exception as exc:
        return CaseResult(tool, mode, "FAIL", round(time.perf_counter() - start, 3), detail=str(exc))


def test_probe(config: AppConfig, video_path: Path, context: dict[str, object]) -> tuple[str, str]:
    info = MediaProbe(config.ffprobe_path).probe(str(video_path))
    media = asdict(info)
    media["resolution"] = info.resolution
    context["media"] = media
    return "", f"{info.duration:.2f}s, {info.resolution}, fps={info.fps}, audio={info.audio_codec}, video={info.video_codec}"


def test_extract_audio(config: AppConfig, video_path: Path, audio_path: Path) -> tuple[str, str]:
    output = AudioProcessor(config.ffmpeg_path).extract_audio(str(video_path), str(audio_path))
    return output, f"{Path(output).stat().st_size} bytes"


def run_stt_case(
    config: AppConfig,
    processor: SubtitleProcessor,
    audio_path: Path,
    run_dir: Path,
    model_name: str,
) -> tuple[CaseResult, SubtitleDocument, Path, Path]:
    document = SubtitleDocument()
    srt_path = run_dir / "subtitle" / f"stt_{model_name}.srt"
    ass_path = run_dir / "subtitle" / f"stt_{model_name}.ass"

    def _run() -> tuple[str, str]:
        nonlocal document
        document = SpeechToTextService(model_name=model_name).transcribe(str(audio_path))
        document = processor.split_long_lines(processor.clean_timing(document))
        processor.write_srt(document, str(srt_path))
        processor.write_ass(document, str(ass_path))
        return str(srt_path), f"{len(document.lines)} dòng, language={document.language}"

    return run_case("STT", f"Whisper {model_name}", _run), document, srt_path, ass_path


def test_translation_modes(
    processor: SubtitleProcessor,
    document: SubtitleDocument,
    run_dir: Path,
) -> tuple[list[CaseResult], SubtitleDocument, Path]:
    results: list[CaseResult] = []
    output_dir = run_dir / "translation"
    output_dir.mkdir(parents=True, exist_ok=True)
    translated_document = document
    translated_ass = run_dir / "subtitle" / "translated_vi_natural.ass"
    length_policies = ["Giữ nguyên độ dài", "Ngắn hơn 30%", "Tóm tắt mạnh", "Dài hơn, nhiều bình luận hơn"]
    languages = [
        "Vietnamese",
        "English",
        "Japanese",
        "Korean",
        "Chinese",
        "Thai",
        "French",
        "Spanish",
        "Indonesian",
        "Arabic",
        "Custom language",
    ]

    for mode in RewriteMode:
        for length_policy in length_policies:
            safe = f"{safe_name(mode.name.lower())}_{safe_name(length_policy)}"

            def _run(mode=mode, length_policy=length_policy, safe=safe) -> tuple[str, str]:
                translated = SubtitleTranslator(LocalMockProvider(), chunk_size=20).translate(
                    document,
                    target_language="Vietnamese",
                    mode=mode,
                    length_policy=length_policy,
                )
                path = output_dir / f"{safe}.srt"
                processor.write_srt(translated, str(path), use_translation=True)
                return str(path), f"{len(translated.lines)} dòng"

            results.append(run_case("Dịch / Viết lại", f"{mode.value} | {length_policy}", _run))

    for language in languages:
        def _run(language=language) -> tuple[str, str]:
            translated = SubtitleTranslator(LocalMockProvider(), chunk_size=35).translate(
                document,
                target_language=language,
                mode=RewriteMode.NATURAL,
                length_policy="Giữ nguyên độ dài",
            )
            path = output_dir / f"language_{safe_name(language)}.srt"
            processor.write_srt(translated, str(path), use_translation=True)
            return str(path), f"{language}: {len(translated.lines)} dòng"

        results.append(run_case("Ngôn ngữ dịch", language, _run))

    translated_document = SubtitleTranslator(LocalMockProvider(), chunk_size=35).translate(
        document,
        target_language="Vietnamese",
        mode=RewriteMode.NATURAL,
        length_policy="Giữ nguyên độ dài",
    )
    processor.write_ass(translated_document, str(translated_ass), use_translation=True)
    return results, translated_document, translated_ass


def test_tts_modes(config: AppConfig, document: SubtitleDocument, run_dir: Path) -> tuple[list[CaseResult], str]:
    results: list[CaseResult] = []
    output_dir = run_dir / "tts"
    output_dir.mkdir(parents=True, exist_ok=True)
    text = first_tts_text(document)
    voice_path = ""

    for rate in ["-10%", "+0%", "+10%", "+20%"]:
        output = output_dir / f"edge_rate_{safe_name(rate)}.mp3"

        def _run(rate=rate, output=output) -> tuple[str, str]:
            path = EdgeTtsProvider().synthesize(text, str(output), voice=config.default_voice_preset, rate=rate, pitch="+0Hz")
            return path, f"{Path(path).stat().st_size} bytes"

        result = run_case("TTS Edge", f"rate {rate}", _run)
        results.append(result)
        if result.status == "PASS" and not voice_path:
            voice_path = result.output

    results.append(run_case("TTS Piper", "provider configured", lambda: PiperTtsProvider().synthesize(text, str(output_dir / "piper.wav"))))
    results.append(
        run_case(
            "TTS Custom",
            "provider configured",
            lambda: CustomTtsProvider(config.custom_ai_endpoint, config.secrets.custom_ai_api_key).synthesize(
                text, str(output_dir / "custom.wav")
            ),
        )
    )
    for item in results:
        if item.tool in {"TTS Piper", "TTS Custom"} and item.status == "FAIL":
            item.status = "SKIP"
            item.detail = f"Chưa cấu hình provider: {item.detail}"
    return results, voice_path


def test_overlay_modes(
    config: AppConfig,
    video_path: Path,
    subtitle_path: Path,
    voice_path: str,
    run_dir: Path,
) -> list[CaseResult]:
    cases = [
        ("cover only", SubtitleOverlayOptions(burn_subtitle=False, cover_old_subtitle=True, preview_seconds=3), "", ""),
        ("burn only", SubtitleOverlayOptions(burn_subtitle=True, cover_old_subtitle=False, preview_seconds=3), str(subtitle_path), ""),
        ("cover + burn", SubtitleOverlayOptions(burn_subtitle=True, cover_old_subtitle=True, preview_seconds=3), str(subtitle_path), ""),
        (
            "cover + burn + mix voice",
            SubtitleOverlayOptions(burn_subtitle=True, cover_old_subtitle=True, preview_seconds=3),
            str(subtitle_path),
            voice_path,
        ),
    ]
    results: list[CaseResult] = []
    for label, options, sub, voice in cases:
        output = run_dir / "render" / "overlay" / f"{safe_name(label)}.mp4"

        def _run(options=options, sub=sub, voice=voice, output=output) -> tuple[str, str]:
            path = SubtitleOverlayRenderer(config.ffmpeg_path).render(
                str(video_path),
                str(output),
                subtitle_path=sub,
                voice_path=voice,
                options=options,
            )
            return path, f"{Path(path).stat().st_size} bytes"

        results.append(run_case("Đè phụ đề", label, _run))
    return results


def test_render_ratio_speed_modes(config: AppConfig, video_path: Path, subtitle_path: Path, run_dir: Path) -> list[CaseResult]:
    ratios = {
        "keep": (0, 0),
        "16:9": (1280, 720),
        "9:16": (720, 1280),
        "1:1": (720, 720),
    }
    speeds = {"fast": 30, "balanced": 26, "quality": 20}
    results: list[CaseResult] = []
    for ratio, (width, height) in ratios.items():
        for speed, crf in speeds.items():
            output = run_dir / "render" / "ratio_speed" / f"{safe_name(ratio)}_{speed}.mp4"
            options = SubtitleOverlayOptions(
                burn_subtitle=True,
                cover_old_subtitle=True,
                target_width=width,
                target_height=height,
                render_speed=speed,
                crf=crf,
                preview_seconds=3,
            )

            def _run(options=options, output=output) -> tuple[str, str]:
                path = SubtitleOverlayRenderer(config.ffmpeg_path).render(
                    str(video_path),
                    str(output),
                    subtitle_path=str(subtitle_path),
                    options=options,
                )
                return path, f"{Path(path).stat().st_size} bytes"

            results.append(run_case("Render ratio/speed", f"{ratio} | {speed}", _run))
    return results


def test_encoder_modes(config: AppConfig, video_path: Path, subtitle_path: Path, run_dir: Path) -> list[CaseResult]:
    results: list[CaseResult] = []
    for encoder in ["libx264", "h264_nvenc", "hevc_nvenc"]:
        output = run_dir / "render" / "encoder" / f"{encoder}.mp4"
        options = SubtitleOverlayOptions(
            burn_subtitle=True,
            cover_old_subtitle=False,
            encoder=encoder,
            render_speed="fast",
            crf=30,
            preview_seconds=1,
        )

        def _run(options=options, output=output) -> tuple[str, str]:
            path = SubtitleOverlayRenderer(config.ffmpeg_path).render(
                str(video_path),
                str(output),
                subtitle_path=str(subtitle_path),
                options=options,
            )
            return path, f"{Path(path).stat().st_size} bytes"

        result = run_case("Encoder", encoder, _run)
        if encoder != "libx264" and result.status == "FAIL":
            result.status = "SKIP"
            result.detail = f"GPU encoder không khả dụng trên máy hoặc FFmpeg build không hỗ trợ: {result.detail}"
        results.append(result)
    return results


def test_auto_workflow_local(
    config: AppConfig,
    video_path: Path,
    subtitle_path: Path,
    voice_path: str,
    run_dir: Path,
) -> CaseResult:
    output = run_dir / "render" / "auto_workflow_local.mp4"

    def _run() -> tuple[str, str]:
        path = SubtitleOverlayRenderer(config.ffmpeg_path).render(
            str(video_path),
            str(output),
            subtitle_path=str(subtitle_path),
            voice_path=voice_path,
            options=SubtitleOverlayOptions(
                burn_subtitle=True,
                cover_old_subtitle=True,
                render_speed="fast",
                crf=30,
                target_width=720,
                target_height=1280,
                preview_seconds=5,
            ),
        )
        return path, f"Auto local preview 5s, {Path(path).stat().st_size} bytes"

    return run_case("Làm tự động", "local SRT -> dịch mock -> TTS/mix fallback -> 9:16 render", _run)


def generate_synthetic_voice(ffmpeg_path: str, output_path: Path) -> tuple[str, str]:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        ffmpeg_path,
        "-y",
        "-hide_banner",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=48000",
        "-t",
        "3",
        "-c:a",
        "libmp3lame",
        str(output_path),
    ]
    completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr[-1200:])
    return str(output_path), f"{output_path.stat().st_size} bytes"


def first_tts_text(document: SubtitleDocument) -> str:
    chunks = []
    for line in document.lines[:3]:
        text = (line.translation or line.text).replace("\n", " ").strip()
        if text:
            chunks.append(text)
    return " ".join(chunks)[:400] or "Xin chào, đây là bài kiểm tra giọng đọc."


def write_report(run_dir: Path, results: list[CaseResult], context: dict[str, object]) -> None:
    payload = {"context": context, "summary": summary_counts(results), "results": [asdict(item) for item in results]}
    (run_dir / "report.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = ["# AI Video Factory Pro - Real Video Smoke Test", "", f"Video: `{context.get('video', '')}`", ""]
    media = context.get("media")
    if isinstance(media, dict):
        lines.append(
            f"Media: `{media.get('duration', 0):.2f}s`, `{media.get('resolution')}`, "
            f"fps `{media.get('fps')}`, audio `{media.get('audio_codec')}`, video `{media.get('video_codec')}`"
        )
        lines.append("")
    counts = summary_counts(results)
    lines.extend([f"Summary: PASS `{counts['PASS']}`, FAIL `{counts['FAIL']}`, SKIP `{counts['SKIP']}`", ""])
    lines.append("| Tool | Mode | Status | Seconds | Output | Detail |")
    lines.append("|---|---|---:|---:|---|---|")
    for item in results:
        lines.append(
            "| "
            + " | ".join(
                [
                    escape_md(item.tool),
                    escape_md(item.mode),
                    item.status,
                    f"{item.seconds:.3f}",
                    f"`{item.output}`" if item.output else "",
                    escape_md(item.detail[:500]),
                ]
            )
            + " |"
        )
    (run_dir / "report.md").write_text("\n".join(lines), encoding="utf-8")


def summary_counts(results: list[CaseResult]) -> dict[str, int]:
    return {status: sum(1 for item in results if item.status == status) for status in ["PASS", "FAIL", "SKIP"]}


def summary_line(results: list[CaseResult]) -> str:
    counts = summary_counts(results)
    return f"PASS={counts['PASS']} FAIL={counts['FAIL']} SKIP={counts['SKIP']}"


def safe_name(value: str) -> str:
    safe = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in str(value)).strip("_")
    return safe or "item"


def escape_md(value: str) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


if __name__ == "__main__":
    raise SystemExit(main())
