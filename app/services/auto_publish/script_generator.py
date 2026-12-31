"""Script generator for video content."""

from __future__ import annotations

import logging
import re

from app.providers.ai_base import AiProviderBase, AiRequest
from app.providers.local_provider import LocalMockProvider
from app.services.auto_publish.narration_sanitizer import sanitize_script_payload
from app.services.auto_publish.script_timing import (
    clamp_narration_seconds,
    narration_word_range,
    target_narration_words,
)

logger = logging.getLogger(__name__)
_SECTION_RE = re.compile(r"^\s*(TITLE|HOOK|SCRIPT|VISUAL)\s*[:\-]\s*(.*)$", re.IGNORECASE)


class ScriptGenerator:
    """Generate video scripts from image analysis."""
    
    def __init__(self, provider: AiProviderBase | None = None):
        """Initialize with AI provider."""
        self.provider = provider or LocalMockProvider()
    
    def generate_script(
        self,
        analysis: dict[str, str],
        topic: str,
        duration: int = 30,
        tone: str = "engaging"
    ) -> dict[str, str]:
        """Generate video script from analysis.
        
        Args:
            analysis: Image analysis results
            topic: Video topic
            duration: Target duration in seconds
            tone: Script tone (engaging, informative, dramatic, etc.)
            
        Returns:
            Dict with 'script', 'title', 'hook'
        """
        target_seconds = clamp_narration_seconds(duration)
        minimum_words, maximum_words = narration_word_range(target_seconds)
        target_words = target_narration_words(target_seconds)

        prompt = f"""# PROMPT BIÊN TẬP KỊCH BẢN VIDEO TIN TỨC TRIỆU VIEW (PHONG CÁCH THEANH28 / VTV24 MONEY)

## 1. VAI TRÒ & MỤC TIÊU
Bạn là **biên tập viên kể chuyện tin tức hàng đầu** cho TikTok, Reels và YouTube Shorts.
Nhiệm vụ: chuyển hóa bài báo bên dưới thành một **bài kể chuyện tin tức ngắn cuốn hút, mượt mà khi đọc thành tiếng**, độ dài khoảng {target_seconds} giây ({minimum_words}-{maximum_words} từ tiếng Việt).

## 2. CÔNG THỨC 4 NHỊP KỂ CHUYỆN LIỀN MẠCH (BẮT BUỘC)
- **NHỊP 1 — MỞ MÀN BẰNG ĐIỂM GÂY TÒ MÒ / CON SỐ ĐẮT GIÁ (1 câu, 14–20 từ):**
  Mở thẳng bằng cú ngoặt, sự tương phản, hoặc con số ấn tượng nhất trong bài báo khiến người xem phải dừng ngón tay ngay lập tức.
  *CẤM tuyệt đối* mở kiểu công văn khô khan ("Ông A là nhân viên tại B...") và *CẤM tuyệt đối* câu sáo rỗng ("Vụ việc... đang gây sốt", "Thông tin mới nhất về...", "Sự việc đang thu hút sự chú ý...").
- **NHỊP 2 — DIỄN BIẾN CÓ MẠCH KỂ TỰ NHIÊN (2–3 câu):**
  Kể rõ chuyện gì xảy ra, ai liên quan và vì sao đáng chú ý. Dùng các từ nối mượt để giọng đọc liền hơi, tự nhiên như biên tập viên đang nói chuyện (ví dụ: *"Cụ thể..."*, *"Đáng chú ý..."*, *"Không dừng lại ở đó..."*, *"Thế nhưng..."*). Tránh liệt kê từng câu cụt lủn rời rạc.
- **NHỊP 3 — CHI TIẾT ĐINH / CON SỐ CHỐT HẠ (1–2 câu):**
  Đẩy cao trào bằng chi tiết đắt giá nhất, mốc tiền/tỷ lệ/quyết định cụ thể từ bài báo.
- **NHỊP 4 — CÂU CHỐT KHẲNG ĐỊNH DỨT KHOÁT (1 câu):**
  Chốt gọn hệ quả thực tế hoặc cột mốc sắp diễn ra. *CẤM* kết bằng câu hỏi tương tác ("Theo bạn thì sao?", "Bạn nghĩ gì?").

## 3. LUẬT ĐỌC LIỀN MẠCH CHO TEXT-TO-SPEECH & FACT-CHECK
- **100% đúng sự thật bài báo:** KHÔNG bịa thêm tên người, con số, địa điểm hay thời gian.
- **CHỈ CHỌN ĐÚNG 1 SỰ KIỆN** quan trọng nhất nếu bài báo có nhiều mục; tuyệt đối không gộp 2–3 tin vào 1 clip.
- **Viết để ĐỌC THÀNH TIẾNG mượt mà:**
  - Viết đầy đủ các chữ viết tắt khó đọc (VD: viết "Thành phố Hồ Chí Minh" thay vì "TP.HCM", "Ủy ban nhân dân" thay vì "UBND", "Mặt trận Tổ quốc" thay vì "MTTQ").
  - KHÔNG dùng dấu ngoặc đơn `(...)`, dấu gạch chéo `/` (viết "ngày 31 tháng 3 năm 2027" thay vì "31/3/2027", viết "mỗi tháng" thay vì "/tháng").
  - Câu dài vừa phải, ngắt dấu phẩy hợp lý để người đọc lấy hơi mượt, không bị đứt quãng.
  - Mỗi câu PHẢI có đủ chủ ngữ - vị ngữ trọn vẹn; CẤM ngắt dấu chấm thành mảnh câu cụt kiểu "Cụ thể, ngay sau khi kết thúc...".
  - KHÔNG dùng lời chào ("Dạ", "Vâng", "Xin chào các bạn", "Dưới đây là").

CHỦ ĐỀ / TIÊU ĐỀ BÀI BÁO: {topic}
THÔNG TIN BÀI BÁO:
- Tóm tắt: {analysis.get('description', '')}
- Cảm xúc: {analysis.get('mood', '')}
- Ngữ cảnh: {analysis.get('context', '')}

## ĐỊNH DẠNG OUTPUT (BẮT BUỘC)
TRẢ VỀ ĐÚNG 4 MỤC SAU (Ghi in hoa tên mục):
TITLE: <tiêu đề ngắn gọn, giật nhẹ đúng sự thật, tối đa 14 từ, không dấu ngoặc kép>
HOOK: <câu mở đầu đắt giá ở Nhịp 1>
SCRIPT: <toàn bộ lời đọc liền mạch gồm Nhịp 1 + 2 + 3 + 4, viết sẵn dễ đọc TTS>
VISUAL: <gợi ý cảnh minh họa>"""

        response = self.provider.generate(AiRequest(prompt=prompt))
        
        # Parse response
        text = response.text
        result = {
            "title": topic,
            "hook": "",
            "script": text
        }
        
        # Try to extract sections
        lines = text.split("\n")
        current_section = None
        section_content = []
        
        for line in lines:
            line = line.strip()
            if not line:
                continue
            
            section_match = _SECTION_RE.match(line)
            if section_match:
                if current_section and section_content:
                    result[current_section] = "\n".join(section_content).strip()
                current_section = section_match.group(1).lower()
                section_content = [section_match.group(2).strip()]
            elif current_section:
                section_content.append(line)
        
        # Finalize last section
        if current_section and section_content:
            result[current_section] = "\n".join(section_content).strip()
        
        fallback_body = " ".join(
            str(part).strip()
            for part in (
                analysis.get("description", ""),
                analysis.get("subjects", ""),
                analysis.get("context", ""),
            )
            if part
        )
        return sanitize_script_payload(
            result,
            fallback_title=topic,
            fallback_body=fallback_body,
        )
