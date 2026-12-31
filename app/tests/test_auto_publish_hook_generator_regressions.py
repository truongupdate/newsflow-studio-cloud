from __future__ import annotations

from app.services.auto_publish.hook_generator import strengthen_short_hook


def test_strengthen_short_hook_uses_complete_article_body_not_truncated_summary():
    title = "Chang trai mien Tay lam dao dien lang nhac Viet"
    summary = "Ca khuc Tim em ket hop Bao Anh da co hon 3."
    body = (
        "Ca khuc Tim em ket hop Bao Anh da co hon 3,6 trieu luot nghe sau mot tuan trinh lang. "
        "Nghe si cho biet san pham moi giup anh tiep can nhieu khan gia tre hon. "
        "Facebook ca nhan cua anh cung tang nhanh nguoi theo doi sau khi ca khuc duoc chia se. "
        "Ekip dang len ke hoach cho cac ban phoi tiep theo neu phan hoi tich cuc tiep tuc keo dai. "
        "Cau chuyen cho thay suc lan toa cua mot san pham am nhac co giai dieu de nho. "
        "Nhieu khan gia nhan xet giai dieu de hat theo, con phan loi gan voi trai nghiem tinh cam doi thuong cua nguoi tre. "
        "Dai dien ekip noi muc tieu tiep theo la dua ca khuc len nhieu nen tang nghe nhac hon, dong thoi thu thap phan hoi de chuan bi cho san pham tiep theo."
    )

    result = strengthen_short_hook(
        {"title": title, "summary": summary, "body": body},
        {"script": "Ca khuc moi dang duoc nhac den tren mang xa hoi."},
    )

    assert "3,6 trieu luot nghe" in result.script
    assert "da co hon 3." not in result.script
    assert len(result.script.split()) >= 165


def test_closing_question_does_not_treat_tran_dia_as_sport():
    result = strengthen_short_hook(
        {
            "title": "Phát hiện bom 350 kg dưới móng nhà",
            "body": (
                "Quả bom được phát hiện gần một trận địa cũ tại Nghệ An. "
                "Lực lượng công binh đã di chuyển quả bom đến nơi hủy nổ an toàn."
            ),
        },
        {"script": "Quả bom còn nguyên kíp nổ và nằm trong khu dân cư."},
    )

    assert "các trận tiếp theo" not in result.script
    assert result.script.endswith("?")


def test_closing_question_does_not_treat_danh_gia_as_economy():
    result = strengthen_short_hook(
        {
            "title": "Lực lượng chức năng đánh giá thiệt hại sau lũ",
            "body": (
                "Nhiều nhà dân bị hư hỏng sau lũ quét tại Lai Châu. "
                "Người dân được khuyến cáo tiếp tục theo dõi cảnh báo mưa lớn."
            ),
        },
        {"script": "Công tác tìm kiếm và hỗ trợ người dân đang tiếp tục."},
    )

    assert "chính sách này sẽ tác động" not in result.script.casefold()
    assert "các trận tiếp theo" not in result.script.casefold()


def test_accident_hook_does_not_promote_article_date_as_key_statistic():
    result = strengthen_short_hook(
        {
            "title": "Xe tải lật trên cao tốc Hàm Nghi - Vũng Áng",
            "body": (
                "Vụ tai nạn xảy ra sáng 18/7 và khiến một người tử vong. "
                "Tuyến cao tốc dài gần 54 km, cảnh sát giao thông đang điều tra nguyên nhân."
            ),
        },
        {"script": "Một người tử vong tại chỗ sau vụ tai nạn."},
        min_words=20,
        max_words=70,
    )

    assert not result.hook.startswith("18 la con so")
    assert "54 km" not in result.hook
    assert len(result.script.split()) <= 70


def test_accident_story_with_hospital_reference_does_not_use_health_cta():
    result = strengthen_short_hook(
        {
            "title": "Xe tải lật trên cao tốc khiến một người tử vong",
            "body": (
                "Người còn lại được đưa tới bệnh viện cấp cứu. "
                "Cảnh sát giao thông đang điều tra nguyên nhân tai nạn."
            ),
        },
        {
            "script": (
                "Vụ tai nạn xảy ra lúc 5h45. "
                "Theo bạn, điểm đáng chú ý nhất trong câu chuyện này là gì?"
            )
        },
    )

    assert "thông tin sức khỏe" not in result.script.casefold()
    assert result.script.count("?") == 1
    assert "tai nạn tương tự" in result.script.casefold()
