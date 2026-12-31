from __future__ import annotations

from app.services.auto_publish.narration_sanitizer import (
    sanitize_article_text_for_script,
    sanitize_script_payload,
)


def test_article_text_prefers_complete_body_over_truncated_summary():
    title = "Chang trai mien Tay lam dao dien lang nhac Viet"
    summary = "Ca khuc Tim em ket hop Bao Anh da co hon 3."
    body = (
        "Ca khuc Tim em ket hop Bao Anh da co hon 3,6 trieu luot nghe "
        "sau mot tuan trinh lang. Facebook ca nhan cua nghe si cung tang "
        "nhanh nguoi theo doi."
    )

    cleaned = sanitize_article_text_for_script(
        title=title,
        summary=summary,
        body=body,
    )

    assert "3,6 trieu luot nghe" in cleaned
    assert "da co hon 3." not in cleaned


def test_script_payload_drops_incomplete_number_and_clause_sentences():
    payload = {
        "title": "Ban tin am nhac moi",
        "hook": "Mot ca khuc moi dang tang toc tren mang xa hoi.",
        "script": (
            "Ban tin am nhac moi. "
            "Ca khuc Tim em da co hon 3. "
            "Hngle cho biet anh tung phat hanh. "
            "Ban phoi moi giup ca si tiep can nhieu khan gia tre hon."
        ),
    }

    result = sanitize_script_payload(payload, fallback_title="Ban tin am nhac moi")
    script = result["script"]

    assert "da co hon 3." not in script
    assert "tung phat hanh." not in script
    assert "Ban phoi moi" in script


def test_article_text_removes_liveblog_minute_markers_and_event_labels():
    title = "Iran tuot ve truc tiep tai World Cup 2026"
    body = (
        f"{title} | Iran khong the gianh ve truc tiep sau tran hoa cang thang. | "
        "- | 90'+7 | Lan xa cuu thua | Bong tiep tuc duoc nhoi vao vong cam "
        "trong nhung phut bu gio. | "
        "Ket qua nay khien cuc dien bang dau thay doi va doi bong phai cho luot tran tiep theo."
    )

    cleaned = sanitize_article_text_for_script(title=title, body=body)

    assert "Iran khong the gianh ve truc tiep" in cleaned
    assert "90'+7" not in cleaned
    assert "Lan xa cuu thua" not in cleaned
    assert "Bong tiep tuc duoc nhoi" not in cleaned


def test_article_text_removes_inline_photo_credit_and_view_clip_labels():
    cleaned = sanitize_article_text_for_script(
        title="Lai Châu tan hoang sau lũ",
        body=(
            "Lũ quét làm nhiều căn nhà bị hư hỏng. "
            "Ảnh: UBND xã Ngọc Chiến. "
            "XEM CLIP: Nước lũ tràn qua quốc lộ 32. "
            "Lực lượng chức năng đang tìm kiếm người mất tích."
        ),
    )

    assert "Ảnh:" not in cleaned
    assert "XEM CLIP" not in cleaned
    assert "Lực lượng chức năng" in cleaned


def test_script_payload_drops_isolated_letters_and_dangling_location_clauses():
    result = sanitize_script_payload(
        {
            "title": "Tin thời tiết",
            "script": (
                "Mưa lớn gây sạt lở tại nhiều khu vực. "
                "Tại Sơn La, từ đêm 16 đến rạng sáng 17/7. "
                "Vì một phần diện tích thuộc Lâm Đồng, Bộ Nội vụ. "
                "Đ. "
                "Người dân được khuyến cáo tránh xa khu vực nguy hiểm."
            ),
        }
    )

    script = result["script"]
    assert "Tại Sơn La" not in script
    assert "Bộ Nội vụ" not in script
    assert " Đ." not in f" {script}"
    assert script.endswith("Người dân được khuyến cáo tránh xa khu vực nguy hiểm.")


def test_script_payload_removes_near_duplicate_fact_sentences():
    result = sanitize_script_payload(
        {
            "title": "Bé trai nguy kịch sau buổi học",
            "script": (
                "Gia đình cho biết học phí là 10 triệu đồng một tháng. "
                "Học phí được gia đình cho biết là 10 triệu đồng mỗi tháng. "
                "Chiều 10/7, người mẹ đón con và thấy bé khó thở."
            ),
        }
    )

    assert result["script"].casefold().count("10 triệu đồng") == 1


def test_script_payload_keeps_more_informative_duplicate_casualty_sentence():
    result = sanitize_script_payload(
        {
            "title": "Xe tai lat tren cao toc",
            "script": (
                "Vu tai nan khien mot nguoi tu vong. "
                "Mot nguoi tu vong tai cho, nguoi con lai duoc dua toi benh vien cap cuu. "
                "Canh sat giao thong dang dieu tra nguyen nhan."
            ),
        }
    )

    script = result["script"].casefold()
    assert "vu tai nan khien mot nguoi tu vong" not in script
    assert "nguoi con lai duoc dua toi benh vien cap cuu" in script


def test_script_payload_keeps_detailed_accident_investigation_sentence():
    result = sanitize_script_payload(
        {
            "title": "Tin giao thong",
            "script": (
                "Co quan chuc nang dang lam ro nguyen nhan vu tai nan nay. "
                "Doi canh sat giao thong dang phan luong va dieu tra nguyen nhan tai nan."
            ),
        }
    )

    assert "dang lam ro nguyen nhan" not in result["script"].casefold()
    assert "dang phan luong va dieu tra" in result["script"].casefold()


def test_script_payload_repairs_missing_space_between_location_and_sentence():
    result = sanitize_script_payload(
        {
            "title": "Tin giao thong",
            "script": "Hà TĩnhXe tải lật trên cao tốc. Hiện trường đang được xử lý..",
        }
    )

    assert result["script"].startswith("Xe tải")
    assert "Hà Tĩnh Xe tải" not in result["script"]
    assert "t ải" not in result["script"]
    assert ".." not in result["script"]


def test_article_text_keeps_complete_sentences_across_multiline_body():
    cleaned = sanitize_article_text_for_script(
        title="Xe tải lật trên cao tốc Hàm Nghi - Vũng Áng",
        summary=(
            "Xe tải lật trên cao tốc Hàm Nghi - Vũng Áng\n"
            "Xe tải tông hộ lan rồi lật xuống taluy khiến một người tử vong.\n"
            "Lúc 5h45, xe chạy theo hướng Bắc - Nam thì xảy ra tai nạn."
        ),
        body=(
            "Xe tải lật trên cao tốc Hàm Nghi - Vũng Áng\n"
            "Lúc 5h45, xe chạy theo hướng Bắc - Nam thì xảy ra tai nạn. "
            "Một người tử vong tại chỗ, người còn lại được đưa đi cấp cứu.\n"
            "Cao tốc Hàm Nghi - Vũng Áng dài gần 54 km.\n"
            "Tại hiện trường, đầu xe biến dạng và nhiều mảnh vỡ văng trên đường.\n"
            "Cảnh sát giao thông đang phân luồng và điều tra nguyên nhân."
        ),
    )

    assert "Lúc 5h45" in cleaned
    assert "Cao tốc Hàm Nghi - Vũng Áng" in cleaned
    assert "Tại hiện trường" in cleaned
    assert "Cảnh sát giao thông" in cleaned


def test_article_text_removes_short_author_credit_before_repeated_title():
    cleaned = sanitize_article_text_for_script(
        title="Xe tải lật trên cao tốc",
        body="Xe tải lật trên cao tốc\nMột người tử vong sau tai nạn.\nĐức Hùng",
        summary="Xe tải lật trên cao tốc\nVụ việc xảy ra lúc 5h45.",
    )

    assert "Đức Hùng" not in cleaned
    assert "Một người tử vong" in cleaned


def test_script_keeps_question_ending_with_tuong_tu():
    result = sanitize_script_payload(
        {
            "title": "Tin giao thông",
            "script": "Vụ tai nạn khiến một người tử vong. Theo bạn, làm sao hạn chế tai nạn tương tự?",
        }
    )

    assert result["script"].endswith("tương tự?")
