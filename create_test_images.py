"""Create valid test images for pipeline testing"""

from PIL import Image, ImageDraw, ImageFont
from pathlib import Path


def create_test_images():
    """Create 3 test images with text."""
    test_dir = Path("test_images")
    test_dir.mkdir(exist_ok=True)
    
    colors = [(255, 100, 100), (100, 255, 100), (100, 100, 255)]
    texts = ["Test Image 1", "Test Image 2", "Test Image 3"]
    
    for i, (color, text) in enumerate(zip(colors, texts)):
        # Create 1280x720 image
        img = Image.new('RGB', (1280, 720), color=color)
        draw = ImageDraw.Draw(img)
        
        # Add text
        try:
            font = ImageFont.truetype("arial.ttf", 60)
        except:
            font = ImageFont.load_default()
        
        # Center text
        bbox = draw.textbbox((0, 0), text, font=font)
        text_width = bbox[2] - bbox[0]
        text_height = bbox[3] - bbox[1]
        x = (1280 - text_width) // 2
        y = (720 - text_height) // 2
        
        draw.text((x, y), text, fill=(255, 255, 255), font=font)
        
        # Save
        img.save(test_dir / f"test_{i+1}.jpg", quality=95)
        print(f"Created: test_{i+1}.jpg")


if __name__ == "__main__":
    create_test_images()
    print("\nDone! Created 3 test images.")
