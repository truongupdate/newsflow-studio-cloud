"""Test individual auto-publish components."""

from __future__ import annotations

import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from app.providers.local_provider import LocalMockProvider


def section(title: str) -> None:
    print("\n" + "=" * 60)
    print(f"  {title}")
    print("=" * 60)


def test_collectors() -> bool:
    section("1. Collectors")
    from app.services.auto_publish.collectors import (
        LocalFolderCollector,
        URLCollector,
        get_collector,
    )

    test_dir = Path("test_images")
    test_dir.mkdir(exist_ok=True)

    try:
        # Folder
        c = get_collector(str(test_dir.absolute()))
        assert isinstance(c, LocalFolderCollector), f"expected LocalFolderCollector, got {type(c)}"
        images = c.collect(str(test_dir.absolute()))
        print(f"  LocalFolder: {len(images)} images")

        # URL
        c2 = get_collector("https://example.com/x.jpg")
        assert isinstance(c2, URLCollector), f"expected URLCollector, got {type(c2)}"
        url_images = c2.collect("https://example.com/x.jpg")
        print(f"  URL: {len(url_images)} images (expected 0 — not implemented)")

        # Missing folder
        c3 = LocalFolderCollector()
        missing = c3.collect("c:/no_such_folder_test")
        assert missing == [], f"expected empty list, got {missing}"
        print("  Missing folder: handled OK")

        return True
    except Exception:
        traceback.print_exc()
        return False


def test_analyzer() -> bool:
    section("2. ImageAnalyzer")
    from app.services.auto_publish.analyzer import ImageAnalyzer

    try:
        provider = LocalMockProvider()
        analyzer = ImageAnalyzer(provider)

        test_dir = Path("test_images")
        images = list(test_dir.glob("*.jpg")) + list(test_dir.glob("*.png"))

        # With images
        result = analyzer.analyze_images(images, topic="Test")
        assert isinstance(result, dict)
        for key in ("description", "mood", "subjects", "context"):
            assert key in result, f"missing key {key}"
        print(f"  with images: keys={list(result.keys())}")

        # Empty list
        empty = analyzer.analyze_images([], topic="X")
        assert empty["description"] == "No images provided"
        print("  empty list: handled OK")

        # No provider
        analyzer_no = ImageAnalyzer(provider=None)
        no_provider = analyzer_no.analyze_images(images, topic="Y")
        assert isinstance(no_provider, dict)
        print("  no provider: handled OK")

        return True
    except Exception:
        traceback.print_exc()
        return False


def test_script_gen() -> bool:
    section("3. ScriptGenerator")
    from app.services.auto_publish.script_generator import ScriptGenerator

    try:
        gen = ScriptGenerator(LocalMockProvider())
        analysis = {
            "description": "A peaceful sunset over mountains",
            "mood": "calm",
            "subjects": "mountains, sky",
            "context": "evening, nature",
        }
        script = gen.generate_script(analysis, topic="Khám phá thiên nhiên", duration=20, tone="calm")
        assert isinstance(script, dict)
        for k in ("title", "hook", "script"):
            assert k in script, f"missing key {k}"
        print(f"  title='{script['title'][:50]}'")
        print(f"  hook='{script['hook'][:50]}'")
        print(f"  script_len={len(script['script'])}")
        assert script["script"], "empty script"
        return True
    except Exception:
        traceback.print_exc()
        return False


def test_renderer() -> bool:
    section("4. VideoRenderer")
    from app.core.config import OUTPUT_DIR
    from app.services.auto_publish.renderer import VideoRenderer

    try:
        renderer = VideoRenderer()
        test_dir = Path("test_images")
        images = sorted(list(test_dir.glob("*.jpg")) + list(test_dir.glob("*.png")))
        # Filter out dummy files (need real images)
        valid_images = [p for p in images if p.stat().st_size > 100]
        if not valid_images:
            print("  [SKIP] no valid images (only dummy bytes)")
            return True

        out = OUTPUT_DIR / "auto_publish" / "test_renderer_out.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.unlink(missing_ok=True)

        script = {"title": "Test", "hook": "Hook", "script": "Test script"}
        result = renderer.render_slideshow(valid_images[:3], script, out, duration=6, aspect_ratio="9:16")
        assert result.exists()
        print(f"  render OK -> {result.name} ({result.stat().st_size / 1024:.1f} KB)")

        # Empty list -> raises
        try:
            renderer.render_slideshow([], script, out, duration=6)
            print("  [FAIL] expected ValueError on empty images")
            return False
        except ValueError:
            print("  empty images: ValueError OK")

        # 16:9 aspect
        out16 = OUTPUT_DIR / "auto_publish" / "test_renderer_16x9.mp4"
        out16.unlink(missing_ok=True)
        renderer.render_slideshow(valid_images[:2], script, out16, duration=4, aspect_ratio="16:9")
        assert out16.exists()
        print(f"  16:9 OK -> {out16.name}")

        return True
    except Exception:
        traceback.print_exc()
        return False


def test_publishers() -> bool:
    section("5. Publishers (factory + adapters)")
    from app.services.auto_publish.publishers import (
        FacebookPublisher,
        TikTokPublisher,
        YouTubePublisher,
        get_publisher,
    )

    try:
        for name, cls in (
            ("youtube", YouTubePublisher),
            ("tiktok", TikTokPublisher),
            ("facebook", FacebookPublisher),
        ):
            p = get_publisher(name)
            assert isinstance(p, cls), f"factory returned wrong type for {name}: {type(p)}"
            configured = p.is_configured()
            print(f"  {name}: type=OK configured={configured}")

            # publish() on unconfigured returns NOT_CONFIGURED
            if not configured:
                res = p.publish(Path("nonexistent.mp4"), "caption", ["#tag"])
                assert not res.success
                assert res.error == "NOT_CONFIGURED"
                print(f"    unconfigured publish: {res.error} OK")

        # Unknown platform raises
        try:
            get_publisher("instagram")
            print("  [FAIL] unknown platform should raise")
            return False
        except ValueError:
            print("  unknown platform: ValueError OK")

        return True
    except Exception:
        traceback.print_exc()
        return False


def test_settings_store() -> bool:
    section("6. AutoPublishSettingsStore")
    from app.services.auto_publish.settings_store import (
        AutoPublishSettings,
        AutoPublishSettingsStore,
    )

    try:
        store = AutoPublishSettingsStore()
        s = store.load()
        assert isinstance(s, AutoPublishSettings)
        print(f"  load OK: script keys={list(s.script.keys())[:5]}")
        print(f"            video keys={list(s.video.keys())[:5]}")
        print(f"            schedule keys={list(s.schedule.keys())[:5]}")
        return True
    except Exception:
        traceback.print_exc()
        return False


def test_store_persistence() -> bool:
    section("7. AutoPublishStore (DB persistence)")
    from app.core.database import AppDatabase
    from app.services.auto_publish.models import AutoPublishJob, JobStatus, PublishPlatform
    from app.services.auto_publish.store import AutoPublishStore

    try:
        db = AppDatabase()
        store = AutoPublishStore(db)

        job = AutoPublishJob(
            id="test-comp-1",
            config={"source": "x", "topic": "y"},
            platforms=[PublishPlatform.YOUTUBE],
            status=JobStatus.PENDING,
        )
        store.create(job)
        print("  create OK")

        loaded = store.get("test-comp-1")
        assert loaded is not None
        assert loaded.id == "test-comp-1"
        print(f"  get OK: status={loaded.status.value}")

        loaded.status = JobStatus.RENDERING
        loaded.progress = 70
        store.update(loaded)
        again = store.get("test-comp-1")
        assert again.status == JobStatus.RENDERING
        assert again.progress == 70
        print("  update OK")

        all_jobs = store.get_all(limit=10)
        assert any(j.id == "test-comp-1" for j in all_jobs)
        print(f"  list OK: {len(all_jobs)} jobs")

        # Cleanup
        try:
            store.delete("test-comp-1")
            print("  delete OK")
        except Exception as e:
            print(f"  delete: {e!s} (non-fatal)")

        return True
    except Exception:
        traceback.print_exc()
        return False


def main() -> int:
    results = {
        "collectors": test_collectors(),
        "analyzer": test_analyzer(),
        "script_gen": test_script_gen(),
        "renderer": test_renderer(),
        "publishers": test_publishers(),
        "settings_store": test_settings_store(),
        "store_persistence": test_store_persistence(),
    }

    section("SUMMARY")
    failed = [k for k, v in results.items() if not v]
    for name, ok in results.items():
        print(f"  {'OK  ' if ok else 'FAIL'}  {name}")

    if failed:
        print(f"\n[X] {len(failed)} component(s) failed: {failed}")
        return 1
    print(f"\n[OK] All {len(results)} components passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
