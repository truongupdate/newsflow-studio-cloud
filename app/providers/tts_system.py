from __future__ import annotations

import contextlib
from pathlib import Path


class Pyttsx3TtsProvider:
    name = "pyttsx3"

    def synthesize(self, text: str, output_path: str, **kwargs) -> str:
        voice = str(kwargs.get("voice") or "").strip()
        rate = str(kwargs.get("rate") or "+0%").strip()
        try:
            import pyttsx3
        except ImportError as exc:
            raise RuntimeError("Chưa cài pyttsx3.") from exc

        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        engine = pyttsx3.init()
        try:
            if voice:
                with contextlib.suppress(Exception):
                    engine.setProperty("voice", voice)
            with contextlib.suppress(Exception):
                current_rate = int(engine.getProperty("rate") or 200)
                rate_delta = int(rate.replace("%", "").replace("+", "") or "0")
                engine.setProperty("rate", max(80, current_rate + rate_delta))
            engine.save_to_file(text, output_path)
            engine.runAndWait()
            return output_path
        finally:
            with contextlib.suppress(Exception):
                engine.stop()
