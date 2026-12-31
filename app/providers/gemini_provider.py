from __future__ import annotations

import time

import requests

from app.providers.ai_base import AiProviderBase, AiRequest, AiResponse

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
PREFERRED_GEMINI_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
    "gemini-3-flash-preview",
]
TRANSIENT_STATUS_CODES = {429, 500, 502, 503, 504}
GEMINI_TRANSIENT_ATTEMPTS = 2
GEMINI_RATE_LIMIT_ATTEMPTS = 3


class GeminiProvider(AiProviderBase):
    name = "gemini"

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_GEMINI_MODEL,
        *,
        timeout: int | None = None,
        list_timeout: int | None = None,
    ):
        self.api_key = api_key
        self.model = _normalize_model_name(model)
        self.timeout = max(10, int(timeout or 120))
        self.list_timeout = max(5, int(list_timeout or 60))

    def generate(self, request: AiRequest) -> AiResponse:
        if not self.api_key:
            raise RuntimeError("Chưa cấu hình Gemini API key.")

        tried: list[str] = []
        errors: list[str] = []
        for model in self._candidate_models():
            if model in tried:
                continue
            tried.append(model)
            for attempt in range(1, GEMINI_RATE_LIMIT_ATTEMPTS + 1):
                try:
                    response = self._post_generate(model, request)
                except requests.RequestException as exc:
                    errors.append(f"{model}: network error: {exc}")
                    if attempt < GEMINI_TRANSIENT_ATTEMPTS:
                        time.sleep(1.2 * attempt)
                        continue
                    break

                if response.status_code < 400:
                    return self._parse_response(response, model)

                error_text = response.text[:800]
                errors.append(f"{model}: Gemini HTTP {response.status_code}: {error_text}")
                if _is_model_not_found(response):
                    break
                if _is_rate_limited(response):
                    if attempt < GEMINI_RATE_LIMIT_ATTEMPTS:
                        time.sleep(_retry_after_seconds(response, fallback=2.0 * attempt))
                        continue
                    raise RuntimeError(
                        "Gemini đang bị giới hạn tốc độ/quota HTTP 429. "
                        "Không thử tiếp các model khác để tránh nhân thêm request lỗi. "
                        f"Chi tiết: {error_text}"
                    )
                if _is_transient_model_error(response):
                    if attempt < GEMINI_TRANSIENT_ATTEMPTS:
                        time.sleep(1.2 * attempt)
                        continue
                    break
                raise RuntimeError(f"Gemini HTTP {response.status_code}: {error_text}")

        tried_text = ", ".join(tried) or self.model
        detail = "\n".join(errors[-4:])
        raise RuntimeError(
            "Gemini tạm thời không có model khả dụng.\n"
            f"Đã thử các model: {tried_text}.\n"
            f"{detail}\n"
            "Hãy thử lại sau vài phút hoặc đổi AI provider sang OpenAI/local trong Settings."
        )

    def _post_generate(self, model: str, request: AiRequest) -> requests.Response:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{_normalize_model_name(model)}:generateContent"
        payload: dict = {
            "contents": [{"role": "user", "parts": [{"text": request.prompt}]}],
            "generationConfig": {
                "temperature": request.temperature,
                "maxOutputTokens": request.max_tokens,
            },
        }
        if request.system:
            payload["systemInstruction"] = {"parts": [{"text": request.system}]}
        return requests.post(url, params={"key": self.api_key}, json=payload, timeout=self.timeout)

    def _parse_response(self, response: requests.Response, model: str) -> AiResponse:
        data = response.json()
        parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        text = "".join(part.get("text", "") for part in parts if isinstance(part, dict)).strip()
        usage = data.get("usageMetadata") or {}
        usage["model"] = model
        return AiResponse(text=text, provider=self.name, usage=usage)

    def _candidate_models(self) -> list[str]:
        candidates = [_normalize_model_name(self.model)]
        try:
            available = self.list_generate_content_models()
        except Exception:
            available = []
        for preferred in PREFERRED_GEMINI_MODELS:
            if preferred in available and preferred not in candidates:
                candidates.append(preferred)
        for model in available:
            if model not in candidates:
                candidates.append(model)
        return candidates

    def list_generate_content_models(self) -> list[str]:
        response = requests.get(
            "https://generativelanguage.googleapis.com/v1beta/models",
            params={"key": self.api_key},
            timeout=self.list_timeout,
        )
        if response.status_code >= 400:
            raise RuntimeError(
                f"Gemini ListModels HTTP {response.status_code}: {response.text[:500]}"
            )
        models = response.json().get("models") or []
        available = []
        for item in models:
            if not isinstance(item, dict):
                continue
            methods = item.get("supportedGenerationMethods") or []
            name = _normalize_model_name(str(item.get("name") or ""))
            if name and "generateContent" in methods:
                available.append(name)
        return _rank_models(available)


def _normalize_model_name(model: str) -> str:
    value = (model or DEFAULT_GEMINI_MODEL).strip()
    if value.startswith("models/"):
        value = value.removeprefix("models/")
    return value or DEFAULT_GEMINI_MODEL


def _is_model_not_found(response: requests.Response) -> bool:
    if response.status_code != 404:
        return False
    text = response.text.lower()
    return (
        "not found" in text
        or "not_found" in text
        or "is not supported for generatecontent" in text
    )


def _is_transient_model_error(response: requests.Response) -> bool:
    if response.status_code in TRANSIENT_STATUS_CODES:
        return True
    text = response.text.lower()
    return "high demand" in text or "unavailable" in text or "try again later" in text


def _is_rate_limited(response: requests.Response) -> bool:
    return response.status_code == 429


def _retry_after_seconds(response: requests.Response, *, fallback: float) -> float:
    headers = getattr(response, "headers", {}) or {}
    raw_value = headers.get("Retry-After") if hasattr(headers, "get") else None
    try:
        value = float(raw_value)
    except (TypeError, ValueError):
        value = fallback
    return max(0.5, min(value, 30.0))


def _rank_models(models: list[str]) -> list[str]:
    unique = list(dict.fromkeys(models))
    ranked = [model for model in PREFERRED_GEMINI_MODELS if model in unique]
    ranked.extend(
        sorted(
            model
            for model in unique
            if model not in ranked
            and "embedding" not in model
            and "image" not in model
            and "tts" not in model
        )
    )
    ranked.extend(model for model in unique if model not in ranked)
    return ranked
