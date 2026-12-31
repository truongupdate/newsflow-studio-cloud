from __future__ import annotations

from dataclasses import replace

import pytest

from app.core.config import ApiSecrets, AppConfig
from app.core.reup.ai_metadata import AIMetadataService


class _Response:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload
        self.text = str(payload)

    def json(self):
        return self._payload


class _Session:
    def __init__(self, response: _Response | None = None, exc: Exception | None = None):
        self.response = response
        self.exc = exc

    def post(self, *args, **kwargs):
        del args, kwargs
        if self.exc:
            raise self.exc
        return self.response


def _config() -> AppConfig:
    return AppConfig(
        reup_metadata_base_url="https://api.test/v1",
        reup_metadata_model="cx/gpt-5.5",
        secrets=ApiSecrets(reup_metadata_api_key="secret"),
    )


def test_ai_metadata_api_error_is_clear():
    service = AIMetadataService(_config(), session=_Session(response=_Response(500, {"error": "fail"})))

    with pytest.raises(RuntimeError, match="HTTP 500"):
        service.generate_metadata(platform="youtube", video_path="movie.mp4")


def test_ai_metadata_trims_title_to_platform_limit():
    payload = {
        "choices": [
            {
                "message": {
                    "content": '{"titles":["'
                    + ("A" * 140)
                    + '"],"description":"desc","hashtags":["tag","tag"],"hooks":["h1"],"captions":["c1"]}'
                }
            }
        ]
    }
    service = AIMetadataService(_config(), session=_Session(response=_Response(200, payload)))

    result = service.generate_metadata(platform="youtube", video_path="movie.mp4")

    assert len(result.titles[0]) <= 100


def test_ai_metadata_dedups_hashtags():
    payload = {
        "choices": [
            {
                "message": {
                    "content": '{"titles":["Title"],"description":"desc","hashtags":["tag","tag","#tag2","#tag2"],"hooks":["h1"],"captions":["c1"]}'
                }
            }
        ]
    }
    service = AIMetadataService(_config(), session=_Session(response=_Response(200, payload)))

    result = service.generate_metadata(platform="tiktok", video_path="movie.mp4")

    assert result.hashtags == ["tag", "tag2"]


def test_ai_metadata_request_error_is_clear():
    service = AIMetadataService(_config(), session=_Session(exc=RuntimeError("network down")))

    with pytest.raises(RuntimeError, match="request failed"):
        service.generate_metadata(platform="youtube", video_path="movie.mp4")


def test_ai_metadata_filters_blacklist_terms():
    config = _config()
    config.reup_metadata_blacklist = "cấm, spoiler"
    payload = {
        "choices": [
            {
                "message": {
                    "content": '{"titles":["Title cấm spoiler"],"description":"desc spoiler","hashtags":["tag","cấm","ok"],"hooks":["hook spoiler"],"captions":["caption cấm"]}'
                }
            }
        ]
    }
    service = AIMetadataService(config, session=_Session(response=_Response(200, payload)))

    result = service.generate_metadata(platform="youtube", video_path="movie.mp4")

    assert result.titles == ["Title"]
    assert result.description == "desc"
    assert result.hashtags == ["tag", "ok"]
    assert result.hooks == ["hook"]
    assert result.captions == ["caption"]


def test_ai_metadata_reads_transcript_from_sidecar_file(tmp_path):
    payload = {
        "choices": [
            {
                "message": {
                    "content": '{"titles":["Title"],"description":"desc","hashtags":["tag"],"hooks":["h1"],"captions":["c1"]}'
                }
            }
        ]
    }
    captured: dict[str, object] = {}

    class _CaptureSession(_Session):
        def post(self, *args, **kwargs):
            captured["json"] = kwargs.get("json")
            return payload_response

    payload_response = _Response(200, payload)
    service = AIMetadataService(_config(), session=_CaptureSession())
    video_path = tmp_path / "movie.mp4"
    video_path.write_bytes(b"0")
    (tmp_path / "movie.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\nXin chao the gioi\n", encoding="utf-8")

    service.generate_metadata(platform="youtube", video_path=str(video_path))

    prompt = str(((captured["json"] or {}).get("messages") or [{}, {}])[1].get("content") or "")
    assert "Xin chao the gioi" in prompt


def test_ai_metadata_channel_variants_apply_platform_limit():
    base = AIMetadataService(_config())._normalize_result(
        {
            "titles": ["A" * 148],
            "description": "desc",
            "hashtags": ["tag"],
            "hooks": ["hook"],
            "captions": ["caption"],
        },
        platform="tiktok",
    )

    variants = AIMetadataService(_config()).create_channel_variants(base, ["channel_a"], platform="tiktok")

    assert len(variants["channel_a"].titles[0]) <= 150


def test_ai_thumbnail_ideas_are_parsed_and_trimmed():
    payload = {
        "choices": [
            {
                "message": {
                    "content": '{"short_text":"Day la text thumbnail rat dai hon sau tu","color_mood":"gold dramatic","layout":"left focus","image_prompt":"hero poster"}'
                }
            }
        ]
    }
    service = AIMetadataService(_config(), session=_Session(response=_Response(200, payload)))

    result = service.generate_thumbnail_ideas(platform="youtube", video_path="movie.mp4")

    assert result["short_text"] == "Day la text thumbnail rat dai"
    assert result["color_mood"] == "gold dramatic"
    assert result["layout"] == "left focus"
    assert result["image_prompt"] == "hero poster"
