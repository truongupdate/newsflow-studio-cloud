"""Test Auto Publish Pipeline - Full E2E test"""

import sys
from pathlib import Path
import shutil

# Add app to path
sys.path.insert(0, str(Path(__file__).parent))

from app.core.database import AppDatabase
from app.providers.local_provider import LocalMockProvider
from app.services.auto_publish.pipeline import AutoPublishPipeline


def test_pipeline():
    """Test the full pipeline."""
    print("=" * 60)
    print("Testing Auto Publish Pipeline")
    print("=" * 60)
    
    # Initialize with mock provider for testing
    db = AppDatabase()
    ai_provider = LocalMockProvider()
    pipeline = AutoPublishPipeline(db, ai_provider)
    
    # Create test folder with sample images
    test_dir = Path("test_images")
    test_dir.mkdir(exist_ok=True)
    
    # Copy some sample images if available
    sample_dirs = [Path("output"), Path("temp"), Path(".")]
    for sample_dir in sample_dirs:
        images = list(sample_dir.glob("*.jpg")) + list(sample_dir.glob("*.png"))
        if images:
            for img in images[:3]:  # Copy first 3 images
                shutil.copy2(img, test_dir / img.name)
            break
    
    # Check if we have images
    test_images = list(test_dir.glob("*.jpg")) + list(test_dir.glob("*.png"))
    if not test_images:
        print("\n[WARN] No test images found, creating dummy ones...")
        # Create dummy image files for testing
        for i in range(3):
            (test_dir / f"test_{i}.jpg").write_bytes(b"dummy")
    
    print(f"\n[*] Test folder: {test_dir.absolute()}")
    print(f"     Images: {len(list(test_dir.glob('*.*')))} files")
    
    # Create test job using folder path (not source name)
    config = {
        "source": str(test_dir.absolute()),  # Use absolute path as source
        "duration": 30,
        "style": "news",
        "topic": "test images"
    }
    
    print("\n[*] Creating job...")
    job = pipeline.create_job(
        config=config,
        platforms=["youtube"]
    )
    
    print(f"[OK] Job created: {job.id}")
    print(f"     Status: {job.status.value}")
    print(f"     Source: {job.config['source']}")
    
    # Start pipeline (synchronous for testing)
    print("\n[*] Starting pipeline...")
    
    try:
        pipeline.start_job(job.id, background=False)
    except Exception as e:
        print(f"[ERROR] Pipeline exception: {type(e).__name__}: {e}")
    
    # Check result
    print("\n[*] Final status:")
    final_job = pipeline.get_job(job.id)
    print(f"     Status: {final_job.status.value}")
    print(f"     Progress: {final_job.progress}%")
    
    if final_job.video_path:
        video_file = Path(final_job.video_path)
        print(f"     Video: {final_job.video_path}")
        if video_file.exists():
            print(f"     Size: {video_file.stat().st_size / 1024:.1f} KB")
        print(f"\n[OK] Pipeline completed successfully!")
    else:
        print(f"\n[FAIL] Pipeline failed")
        if final_job.error:
            print(f"       Error: {final_job.error}")
    
    print("\n" + "=" * 60)


if __name__ == "__main__":
    test_pipeline()
