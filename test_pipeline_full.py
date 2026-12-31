"""Full E2E test - Auto Publish Pipeline with auto_publish=True.

Tests the entire flow: collect -> analyze -> script -> render -> publish.
"""

import sys
from pathlib import Path
import shutil

sys.path.insert(0, str(Path(__file__).parent))

from app.core.database import AppDatabase
from app.providers.local_provider import LocalMockProvider
from app.services.auto_publish.pipeline import AutoPublishPipeline


def banner(msg: str) -> None:
    print("\n" + "=" * 60)
    print(msg)
    print("=" * 60)


def prepare_test_images() -> Path:
    test_dir = Path("test_images")
    test_dir.mkdir(exist_ok=True)

    existing = list(test_dir.glob("*.jpg")) + list(test_dir.glob("*.png"))
    if existing:
        return test_dir

    for sample_dir in [Path("output"), Path("temp"), Path(".")]:
        if not sample_dir.exists():
            continue
        images = list(sample_dir.glob("*.jpg")) + list(sample_dir.glob("*.png"))
        if images:
            for img in images[:3]:
                shutil.copy2(img, test_dir / img.name)
            return test_dir

    print("[WARN] No real images found, creating PNG dummies via Pillow")
    try:
        from PIL import Image
        for i in range(3):
            Image.new("RGB", (1080, 1920), (40 + i * 60, 60, 100)).save(
                test_dir / f"test_{i}.jpg", "JPEG"
            )
    except Exception:
        for i in range(3):
            (test_dir / f"test_{i}.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 1024)
    return test_dir


def run_case(name: str, config: dict, platforms: list[str]) -> None:
    banner(f"CASE: {name}")
    db = AppDatabase()
    pipeline = AutoPublishPipeline(db, LocalMockProvider())

    job = pipeline.create_job(config=config, platforms=platforms)
    print(f"[*] Job: {job.id}  status={job.status.value}")
    print(f"    config={config}")
    print(f"    platforms={platforms}")

    try:
        pipeline.start_job(job.id, background=False)
    except Exception as exc:
        print(f"[ERROR] Pipeline raised: {type(exc).__name__}: {exc}")

    final = pipeline.get_job(job.id)
    print(f"[RES] status={final.status.value} progress={final.progress}%")
    print(f"      video={final.output_path}")
    print(f"      url={final.video_url}")
    print(f"      error={final.error_log}")
    if final.output_path and Path(final.output_path).exists():
        print(f"      size={Path(final.output_path).stat().st_size / 1024:.1f} KB")


def main() -> None:
    test_dir = prepare_test_images()
    print(f"Test folder: {test_dir.absolute()}")
    print(f"Images: {len(list(test_dir.glob('*.*')))}")

    base_config = {
        "source": str(test_dir.absolute()),
        "topic": "Test pipeline E2E",
        "duration": 10,
        "style": "news",
        "caption": "Test caption",
        "hashtags": "#test #ai",
    }

    run_case(
        "1. Review mode (default) - should land in READY",
        {**base_config},
        ["youtube"],
    )

    run_case(
        "2. Auto-publish ON - should attempt publish (will fail NOT_CONFIGURED)",
        {**base_config, "auto_publish": True},
        ["youtube", "tiktok", "facebook"],
    )

    run_case(
        "3. Dry-run mode - should land in READY without calling publishers",
        {**base_config, "auto_publish": True, "dry_run": True},
        ["youtube"],
    )


if __name__ == "__main__":
    main()
