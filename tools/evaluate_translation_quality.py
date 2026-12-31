from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.config import AppConfig
from app.core.translation_quality_benchmark import (
    TRANSLATION_QUALITY_CASES,
    evaluate_translation_outputs,
)
from app.core.translator import TranslationEngineManager
from app.providers.nllb_ct2_translation import NllbCt2TranslationProvider
from app.providers.opus_mt_provider import OpusMtEnViTranslationProvider, OpusMtToViTranslationProvider


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate translation engines on Chinese/English context tests.")
    parser.add_argument("--engine", default="opus_to_vi", help="Translation engine id, e.g. groq, opus_to_vi, nllb_ct2.")
    parser.add_argument("--model", default="", help="Optional model override for Groq/OpenAI-compatible engines.")
    parser.add_argument(
        "--allow-fallback",
        action="store_true",
        help="When --model is set for Groq, allow fallback to other configured models.",
    )
    parser.add_argument("--use-cache", action="store_true", help="Use existing translation caches during benchmark.")
    parser.add_argument("--output-json", default="", help="Optional path for a JSON report.")
    args = parser.parse_args()

    config = AppConfig.load()
    if not args.use_cache:
        config.enable_translation_cache = False
        config.groq_translation_use_cache = False
    provider = _make_benchmark_provider(
        config,
        args.engine,
        model=args.model,
        allow_fallback=bool(args.allow_fallback),
    )
    outputs: dict[str, str] = {}
    errors: dict[str, str] = {}
    durations: dict[str, float] = {}
    for case in TRANSLATION_QUALITY_CASES:
        started = time.perf_counter()
        try:
            translated = provider.translate_texts([case.source_text], case.source_language, case.target_language)
            outputs[case.case_id] = str(translated[0] if translated else "")
        except Exception as exc:
            outputs[case.case_id] = ""
            errors[case.case_id] = f"{exc.__class__.__name__}: {exc}"
        durations[case.case_id] = time.perf_counter() - started

    report = evaluate_translation_outputs(outputs)
    total_seconds = sum(durations.values())
    payload = {
        "engine": args.engine,
        "model": args.model,
        "provider": getattr(provider, "name", provider.__class__.__name__),
        "score": report.score,
        "total": report.total,
        "passed": report.passed,
        "total_seconds": round(total_seconds, 3),
        "average_seconds_per_case": round(total_seconds / max(1, report.total), 3),
        "cases": [
            {
                "case_id": result.case.case_id,
                "source_language": result.case.source_language,
                "source_text": result.case.source_text,
                "reference_meaning": result.case.reference_meaning,
                "output": result.output,
                "error": errors.get(result.case.case_id, ""),
                "duration_seconds": round(durations.get(result.case.case_id, 0.0), 3),
                "passed": result.passed,
                "missing_patterns": list(result.missing_patterns),
                "forbidden_hits": list(result.forbidden_hits),
            }
            for result in report.case_results
        ],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if args.output_json:
        output_path = Path(args.output_json)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report.passed else 1


def _make_benchmark_provider(config: AppConfig, engine: str, *, model: str = "", allow_fallback: bool = False):
    value = (engine or "").strip().lower()
    if value in {"nllb", "nllb_ct2"}:
        return NllbCt2TranslationProvider(
            config.nllb_ct2_model_path,
            device=config.translation_device,
            quantization=config.translation_quantization,
            enable_cache=False,
        )
    if value in {"opus", "opus_mt", "opus_to_vi"}:
        return OpusMtToViTranslationProvider(device=config.translation_device)
    if value in {"opus_en_vi", "opus-mt-en-vi"}:
        return OpusMtEnViTranslationProvider(device=config.translation_device)
    if model and value in {"groq", "openai_compatible", "krouter"}:
        config.openai_compatible_model = model.strip()
    manager = TranslationEngineManager(config, value)
    provider = manager._select_provider(value)
    if model and getattr(provider, "name", "") == "groq" and not allow_fallback:
        model_name = model.strip()
        provider.model = model_name
        runtime = provider._groq_runtime()
        runtime.config.primary_model = model_name
        runtime.config.quality_models = (model_name,)
        runtime.config.balanced_models = (model_name,)
        runtime.config.fast_models = (model_name,)
        runtime.config.fallback_models = (model_name,)
        runtime.config.auto_model_fallback = False
    return provider


if __name__ == "__main__":
    raise SystemExit(main())
