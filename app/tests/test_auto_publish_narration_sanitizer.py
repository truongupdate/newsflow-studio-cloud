from __future__ import annotations

from app.services.auto_publish.narration_sanitizer import (
    sanitize_article_text_for_script,
    sanitize_script_payload,
)


def test_article_text_sanitizer_removes_related_story_bullets_and_duplicate_title():
    title = 'TikToker 7.5 IELTS gọi đồ ăn bằng tiếng Anh ở Hội An vì "chưa quen giọng bản địa"'
    body = (
        f"{title} | "
        "Đoạn clip đã nhanh chóng được gỡ bỏ sau khi nhận nhiều phản ứng trái chiều. | "
        "- Lương bao nhiêu mới đủ sống khi đi làm tại khu trung tâm ở Hà Nội - TP.HCM? | "
        "- 1 mỹ nam lộ cảnh ôm chị đẹp hơn 7 tuổi trong quán karaoke. | "
        "Mới đây, cộng đồng mạng xôn xao trước đoạn clip gọi đồ ăn trong khách sạn bằng tiếng Anh. | "
        "Huy Hoàng sau đó đã gỡ clip và gửi lời xin lỗi."
    )

    cleaned = sanitize_article_text_for_script(title=title, body=body)

    assert title not in cleaned
    assert "Lương bao nhiêu" not in cleaned
    assert "1 mỹ nam" not in cleaned
    assert "Mới đây, cộng đồng mạng xôn xao" in cleaned
    assert "gửi lời xin lỗi" in cleaned


def test_script_payload_removes_repeated_title_and_dangling_sentence():
    title = "Ăn sữa chua ngay sau bữa ăn có tốt?"
    payload = {
        "title": title,
        "hook": "Ăn sữa chua ngay sau bữa chính có thể phản tác dụng.",
        "script": (
            f"{title}. "
            "Ăn sữa chua ngay sau bữa chính có thể phản tác dụng. "
            f"{title} Bác sĩ khuyến cáo thói quen này không giúp nhẹ bụng như nhiều người nghĩ. "
            "- Lương bao nhiêu mới đủ sống khi đi làm tại trung tâm? Chỉ bữa cơm trưa đã ngốn 80.000 đồng "
            "- Tiếp viên hàng không bị chụp lén 2 tấm ảnh thành hiện tượng mạng. "
            "Dạ dày đang tiết nhiều axit để tiêu hóa thức ăn, làm độ pH trong. "
            "Buổi xế 15 đến 16."
        ),
    }

    result = sanitize_script_payload(payload, fallback_title=title)
    script = result["script"]

    assert script.count(title) == 1
    assert "Lương bao nhiêu" not in script
    assert "Chỉ bữa cơm trưa" not in script
    assert "Tiếp viên hàng không" not in script
    assert "pH trong." not in script
    assert "Buổi xế 15 đến 16 giờ." in script
    assert "Bác sĩ khuyến cáo" in script
