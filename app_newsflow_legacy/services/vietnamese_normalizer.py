"""Vietnamese text normalization for offline TTS (no Node.js required).

File: app/services/vietnamese_normalizer.py
Purpose: Turn raw Vietnamese news text into a fully spoken-out form so a local
    Piper voice reads it naturally. This is a pragmatic, dependency-free Text
    Normalization (TN) front-end covering the categories that appear in real
    news/social copy: integers, negatives, decimals, percentages, fractions,
    ratios, dates, clock times (and ranges), years, phone numbers, OTP/account/
    ID digit strings, currencies, measurement units, math symbols/powers, Roman
    numerals, Vietnamese + English abbreviations, emails/URLs/IP/files, hashtags,
    mentions, emoji, and a phonetic respelling for common English terms.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-06-06

Design:
    The normalizer runs a fixed *ordered* pipeline. Order matters because many
    token shapes overlap (e.g. ``1/5`` could be a date or a fraction, ``10:30``
    a time or a ratio, ``3-1`` a score or a date-range). Each pass consumes the
    digits/symbols it recognizes and emits spoken words (letters only), so later
    digit-based passes never re-touch an earlier conversion. Genuinely ambiguous
    cases are resolved with plausibility guards (valid day/month/hour ranges) and
    light context gating (e.g. a sports keyword promotes ``3-1`` to a score).

Scope and limitations:
    Unknown tokens are left as-is so the voice still attempts them. This is a
    reader for news copy, not a full statistical TN model; the trade-offs for
    ambiguous shapes are documented at each pass.
"""

from __future__ import annotations

import re

__all__ = [
    "expand_abbreviations",
    "expand_english",
    "normalize_vietnamese",
    "number_to_words",
    "read_date",
    "read_digits",
    "read_score",
    "read_time",
    "read_year",
]

# Digit words.
_DIGITS = ("không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín")

_MONTH_MAX = 12
_DAY_MAX = 31
_HOUR_MAX = 23
_MIN_SEC_MAX = 59


# ---------------------------------------------------------------------------
# Core integer reader
# ---------------------------------------------------------------------------

def _read_three_digits(num: int, *, full: bool) -> str:
    """Read a 0..999 group into Vietnamese words."""
    hundreds, rem = divmod(num, 100)
    tens, units = divmod(rem, 10)
    parts: list[str] = []

    if hundreds > 0 or full:
        parts.append(f"{_DIGITS[hundreds]} trăm")

    if tens == 0:
        if units > 0:
            if hundreds > 0 or full:
                parts.append("lẻ")
            parts.append(_DIGITS[units])
    elif tens == 1:
        parts.append("mười")
        if units == 5:
            parts.append("lăm")
        elif units > 0:
            parts.append(_DIGITS[units])
    else:
        parts.append(f"{_DIGITS[tens]} mươi")
        if units == 1:
            parts.append("mốt")
        elif units == 5:
            parts.append("lăm")
        elif units > 0:
            parts.append(_DIGITS[units])

    return " ".join(parts)


# Scale words for groups of three digits, smallest first.
_SCALES = ("", "nghìn", "triệu", "tỷ")


def number_to_words(value: int) -> str:
    """Convert an integer into spoken Vietnamese words (negatives prefixed 'âm')."""
    if value < 0:
        return "âm " + number_to_words(-value)
    if value == 0:
        return _DIGITS[0]

    groups: list[int] = []
    remaining = value
    while remaining > 0:
        remaining, group = divmod(remaining, 1000)
        groups.append(group)

    # For values beyond "tỷ" (10^9), fold the high groups into billions.
    if len(groups) > len(_SCALES):
        high = 0
        for index in range(len(groups) - 1, 2, -1):
            high = high * 1000 + groups[index]
        billions_words = number_to_words(high) + " tỷ"
        lower = value - high * 1_000_000_000
        if lower == 0:
            return billions_words
        return f"{billions_words} {number_to_words(lower)}".strip()

    parts: list[str] = []
    highest = len(groups) - 1
    for index in range(highest, -1, -1):
        group = groups[index]
        if group == 0:
            continue
        full = index != highest
        words = _read_three_digits(group, full=full)
        if not words:
            continue
        scale = _SCALES[index]
        parts.append(f"{words} {scale}".strip() if scale else words)
    return " ".join(parts).strip()


def read_digits(digits: str) -> str:
    """Read a digit string one digit at a time (phone/OTP/account/ID/IP)."""
    return " ".join(_DIGITS[int(ch)] for ch in digits if ch.isdigit())

_LETTER_WORDS: dict[str, str] = {
    "A": "a",
    "B": "bê",
    "C": "xê",
    "D": "đê",
    "E": "e",
    "F": "ép",
    "G": "giê",
    "H": "hát",
    "I": "i",
    "J": "giây",
    "K": "cây",
    "L": "eo",
    "M": "em",
    "N": "en",
    "O": "ô",
    "P": "pê",
    "Q": "quy",
    "R": "a",
    "S": "ét",
    "T": "tê",
    "U": "u",
    "V": "vê",
    "W": "đắp-liu",
    "X": "ích",
    "Y": "i dài",
    "Z": "dét",
}

def _read_letters(token: str) -> str:
    """Read a short Latin letter code one letter at a time."""
    return " ".join(
        _LETTER_WORDS.get(ch.upper(), ch)
        for ch in token
        if ch.isalpha()
    )

def _read_dotted_number(token: str) -> str:
    """Read version-like numbers as 'one chấm two', segment by segment."""
    parts = []
    for segment in token.split("."):
        if segment.isdigit():
            parts.append(number_to_words(int(segment)))
        else:
            parts.append(read_digits(segment))
    return " chấm ".join(part for part in parts if part)


def read_year(year: int) -> str:
    """Read a year value (same as a plain integer in Vietnamese)."""
    return number_to_words(year)


def _read_decimal(int_raw: str, frac_raw: str) -> str:
    """Read a decimal as '<int> phẩy <digits>' (fraction read digit-by-digit)."""
    int_words = number_to_words(int(int_raw)) if int_raw.isdigit() else _DIGITS[0]
    frac_words = " ".join(_DIGITS[int(d)] for d in frac_raw if d.isdigit())
    return f"{int_words} phẩy {frac_words}".strip()


def _read_numeric(token: str) -> str:
    """Read a numeric token with optional thousands dots and a decimal mark.

    Vietnamese convention uses ``.`` for thousands and ``,`` for the decimal
    mark, but English-style ``.`` decimals (e.g. ``3.14``) also appear. The
    heuristic: a ``,`` is always the decimal mark; a ``.`` is a thousands
    separator only when every dot-group is exactly three digits, otherwise the
    last dot is treated as a decimal point.
    """
    if "," in token:
        int_part, _, dec_part = token.partition(",")
        int_raw = int_part.replace(".", "")
        if dec_part:
            return _read_decimal(int_raw, dec_part)
        return number_to_words(int(int_raw)) if int_raw.isdigit() else token

    if "." in token:
        segs = token.split(".")
        is_thousands = (
            len(segs) > 1
            and 1 <= len(segs[0]) <= 3
            and segs[0].isdigit()
            and all(len(s) == 3 and s.isdigit() for s in segs[1:])
        )
        if is_thousands:
            joined = "".join(segs)
            return number_to_words(int(joined))
        int_raw = "".join(segs[:-1]) or "0"
        frac_raw = segs[-1]
        if int_raw.isdigit() and frac_raw.isdigit():
            return _read_decimal(int_raw, frac_raw)
        return token

    return number_to_words(int(token)) if token.isdigit() else token


# ---------------------------------------------------------------------------
# Readers for structured tokens
# ---------------------------------------------------------------------------

def read_date(day: int, month: int, year: int | None = None) -> str:
    """Read a date as 'ngày D tháng M [năm Y]'."""
    spoken = f"ngày {number_to_words(day)} tháng {number_to_words(month)}"
    if year is not None:
        spoken += f" năm {number_to_words(year)}"
    return spoken


def read_score(home: int, away: int) -> str:
    """Read a sports score 'a-b' as 'a đối b'."""
    return f"{number_to_words(home)} đối {number_to_words(away)}"


def read_time(hour: int, minute: int | None = None, second: int | None = None) -> str:
    """Read a clock time as 'H giờ [M phút] [S giây]'."""
    spoken = f"{number_to_words(hour)} giờ"
    if minute:
        spoken += f" {number_to_words(minute)} phút"
    if second:
        spoken += f" {number_to_words(second)} giây"
    return spoken


# ---------------------------------------------------------------------------
# Lookup tables
# ---------------------------------------------------------------------------

# Common English / proper-noun terms the Vietnamese voice mispronounces, mapped
# to an accepted phonetic spelling. Whole-word, case-insensitive, longest-first.
_ENGLISH_PRONUNCIATIONS: dict[str, str] = {
    "facebook": "Phây-bút",
    "google": "Gu-gồ",
    "youtube": "Diu-túp",
    "tiktok": "Tích-tóc",
    "iphone": "Ai-phôn",
    "ipad": "Ai-pát",
    "smartphone": "smát-phôn",
    "laptop": "láp-tóp",
    "internet": "in-tơ-nét",
    "email": "i-meo",
    "online": "on-lai",
    "offline": "óp-lai",
    "video": "vi-đê-ô",
    "clip": "clíp",
    "live": "lai",
    "livestream": "lai-strim",
    "stream": "strim",
    "fan": "phen",
    "hot": "hót",
    "trend": "trend",
    "viral": "vai-rồ",
    "show": "sô",
    "gameshow": "ghêm-sô",
    "teaser": "ti-dơ",
    "trailer": "trây-lơ",
    "logo": "lô-gô",
    "app": "áp",
    "server": "sơ-vơ",
    "kbps": "ki lô bít",
    "openai": "Ô-pần ây ai",
    "chatgpt": "Chát gi pi ti",
    "microsoft": "Mai-crô-sóp",
    "apple": "Áp-pồ",
    "samsung": "Sam-sung",
    "nvidia": "En-vi-đi-a",
    "tesla": "Tét-la",
    "meta": "Mê-ta",
    "instagram": "In-sta-gram",
    "whatsapp": "Quát-sáp",
    "telegram": "Te-lê-gram",
    "mrna": "em a en a",
    "netflix": "Nét-phlích",
    "amazon": "A-ma-zon",
    "shopee": "Sho-pi",
    "lazada": "La-da-da",
    "grab": "Gráp",
    "spacex": "Spây-x ích",
    "tiktok shop": "Tích-tóc Sóp",
    "abc": "ây bi xi",
    "asean": "A sê an",
    "centcom": "Bộ tư lệnh Trung tâm Mỹ",
    "nato": "Nây-tô",
    "fifa": "Phi-pha",
    "uefa": "iu i pha",
    "aff cup": "ây ép ép cúp",
    "sea games": "Xi Ghêm",
    "vn-index": "Vê en In-đéc",
    "hnx-index": "hát en ích In-đéc",
    "upcom-index": "Úp-com In-đéc",
    "nasdaq": "Nát-đắc",
    "dow jones": "Đao Giôn",
    "s&p 500": "ét en pi năm trăm",
    "wwd": "đắp-liu đắp-liu đi",
    "vogue": "Vốc",
    "gucci": "Gu-chi",
    "louis vuitton": "Lu-i Vuy-tông",
    "prada": "Pra-đa",
    "dior": "Đi-o",
    "avant garde": "a-văng gác",
    "streetwear": "strít-que",
    "vintage": "vin-tịch",
    "hoodie": "hu-đi",
    "bomber": "bom-bơ",
    "world cup": "Goắt-cắp",
    "champions league": "Trem-pi-ơn Lích",
    "manchester united": "Men-chét-tơ Iu-nai-tịt",
    "manchester city": "Men-chét-tơ Si-ti",
    "manchester": "Men-chét-tơ",
    "liverpool": "Li-vơ-pun",
    "arsenal": "Ác-xơ-nồ",
    "chelsea": "Chen-xi",
    "tottenham": "Tót-tơ-nâm",
    "real madrid": "Rê-an Ma-đrít",
    "barcelona": "Bác-xê-lô-na",
    "bayern munich": "Bai-ơn Muy-ních",
    "paris saint-germain": "Pa-ri Xanh Giéc-manh",
}

# Curated English acronyms spelled out letter-by-letter (Vietnamese rendering).
# Only well-known ones are listed so genuine Vietnamese all-caps words are never
# mangled.
_ACRONYMS: dict[str, str] = {
    "AI": "ây ai",
    "API": "ây pi ai",
    "CEO": "xi i ô",
    "CFO": "xi ép ô",
    "CTO": "xi ti ô",
    "COO": "xi ô ô",
    "KPI": "cây pi ai",
    "GDP": "gi đi pi",
    "USD": "diu ét đi",
    "ATM": "ây ti em",
    "CPU": "xi pi diu",
    "GPU": "gi pi diu",
    "GPT": "gi pi ti",
    "USB": "diu ét bi",
    "PDF": "pi đi ép",
    "HTML": "ếch ti em eo",
    "CSS": "xi ét ét",
    "SEO": "ét i ô",
    "OTP": "ô tê pê",
    "SIM": "sim",
    "GPS": "gi pi ét",
    "HD": "ếch đi",
    "TV": "ti vi",
    "PR": "pi a",
    "VIP": "víp",
    "FAQ": "ép ây kiu",
    "URL": "diu a eo",
    "HTTP": "ếch ti ti pi",
    "SQL": "ét kiu eo",
    "DNS": "đi en ét",
    "IT": "ai ti",
    "HR": "ếch a",
    "ROI": "a ô ai",
    "WHO": "đắp-liu hát ô",
    "WTO": "đắp-liu ti ô",
    "IMF": "ai em ép",
    "UN": "iu en",
    "EU": "i u",
    "FBI": "ép bi ai",
    "CIA": "xi ai ây",
    "UAV": "u a vê",
    "VAR": "va a",
    "AFC": "ây ép xi",
    "FDI": "ép đi ai",
    "ODA": "ô đi ây",
    "FTA": "ép ti ây",
    "RCEP": "a xép",
    "CPTPP": "xi pi ti pi pi",
    "RSV": "a ét vê",
    "DNA": "đi en ây",
    "RNA": "a en ây",
    "ADN": "a đê en",
    "HIV": "hát ai vi",
    "AIDS": "ây đi ét",
    "HPV": "hát pi vi",
    "PCR": "pi xê a",
    "F0": "ép không",
    "F1": "ép một",
}

# Common Vietnamese news abbreviations → spoken expansion (longest-first).
_ABBREVIATIONS: dict[str, str] = {
    "TP. Hồ Chí Minh": "Thành phố Hồ Chí Minh",
    "TP Hồ Chí Minh": "Thành phố Hồ Chí Minh",
    "TP.HCM": "Thành phố Hồ Chí Minh",
    "TP. HCM": "Thành phố Hồ Chí Minh",
    "TP HCM": "Thành phố Hồ Chí Minh",
    "TPHCM": "Thành phố Hồ Chí Minh",
    "Tp. Hồ Chí Minh": "Thành phố Hồ Chí Minh",
    "Tp.HCM": "Thành phố Hồ Chí Minh",
    "Tp HCM": "Thành phố Hồ Chí Minh",
    "HCM": "Hồ Chí Minh",
    "TP. Hà Nội": "Thành phố Hà Nội",
    "TP Hà Nội": "Thành phố Hà Nội",
    "TP.HN": "Thành phố Hà Nội",
    "TP. HN": "Thành phố Hà Nội",
    "TP HN": "Thành phố Hà Nội",
    "TPHN": "Thành phố Hà Nội",
    "Tp. Hà Nội": "Thành phố Hà Nội",
    "Tp.HN": "Thành phố Hà Nội",
    "Tp HN": "Thành phố Hà Nội",
    "HN": "Hà Nội",
    "TP. Đà Nẵng": "Thành phố Đà Nẵng",
    "TP Đà Nẵng": "Thành phố Đà Nẵng",
    "TPDN": "Thành phố Đà Nẵng",
    "Tp. Đà Nẵng": "Thành phố Đà Nẵng",
    "Tp Đà Nẵng": "Thành phố Đà Nẵng",
    "TP. Cần Thơ": "Thành phố Cần Thơ",
    "TP Cần Thơ": "Thành phố Cần Thơ",
    "TPCT": "Thành phố Cần Thơ",
    "Tp. Cần Thơ": "Thành phố Cần Thơ",
    "Tp Cần Thơ": "Thành phố Cần Thơ",
    "TP. Hải Phòng": "Thành phố Hải Phòng",
    "TP Hải Phòng": "Thành phố Hải Phòng",
    "TPHP": "Thành phố Hải Phòng",
    "Tp. Hải Phòng": "Thành phố Hải Phòng",
    "Tp Hải Phòng": "Thành phố Hải Phòng",
    "TP.": "Thành phố ",
    "T.Ư": "Trung ương",
    "TW": "Trung ương",
    "ĐBSCL": "Đồng bằng sông Cửu Long",
    "UBND": "Ủy ban nhân dân",
    "UBNN": "Ủy ban nhân dân",
    "UBMTTQ": "Ủy ban Mặt trận Tổ quốc",
    "HĐND": "Hội đồng nhân dân",
    "MTTQ": "Mặt trận Tổ quốc",
    "ĐBQH": "Đại biểu Quốc hội",
    "QH": "Quốc hội",
    "BHXH": "Bảo hiểm xã hội",
    "BHYT": "Bảo hiểm y tế",
    "ATGT": "an toàn giao thông",
    "TTATGT": "trật tự an toàn giao thông",
    "ANTT": "an ninh trật tự",
    "PCCC": "phòng cháy chữa cháy",
    "TNGT": "tai nạn giao thông",
    "GTVT": "Giao thông Vận tải",
    "GD&ĐT": "Giáo dục và Đào tạo",
    "GD-ĐT": "Giáo dục và Đào tạo",
    "GDĐT": "Giáo dục và Đào tạo",
    "NN&PTNT": "Nông nghiệp và Phát triển nông thôn",
    "NN-PTNT": "Nông nghiệp và Phát triển nông thôn",
    "TT&TT": "Thông tin và Truyền thông",
    "KH&ĐT": "Kế hoạch và Đầu tư",
    "KH-ĐT": "Kế hoạch và Đầu tư",
    "LĐ-TB&XH": "Lao động Thương binh và Xã hội",
    "TN&MT": "Tài nguyên và Môi trường",
    "VH-TT&DL": "Văn hóa Thể thao và Du lịch",
    "KT-XH": "kinh tế xã hội",
    "KTXH": "kinh tế xã hội",
    "QĐ": "Quyết định",
    "NĐ": "Nghị định",
    "TT": "Thủ tướng",
    "TX": "Thị xã",
    "TT.": "Thị trấn ",
    "ĐH": "Đại học",
    "CĐ": "Cao đẳng",
    "THPT": "Trung học phổ thông",
    "THCS": "Trung học cơ sở",
    "CSGT": "cảnh sát giao thông",
    "CA": "công an",
    "Q.": "Quận ",
    "P.": "Phường ",
    "H.": "Huyện ",
    "X.": "Xã ",
    "KĐT": "khu đô thị",
    "KCN": "khu công nghiệp",
    "BĐS": "bất động sản",
    "GPMB": "giải phóng mặt bằng",
    "TĐC": "tái định cư",
    "VĐV": "vận động viên",
    "HLV": "huấn luyện viên",
    "CLB": "câu lạc bộ",
    "TAND": "Tòa án nhân dân",
    "VKSND": "Viện kiểm sát nhân dân",
    "Bộ YT": "Bộ Y tế",
    "BV": "Bệnh viện",
    "BS": "bác sĩ",
    "ThS": "thạc sĩ",
    "TS": "tiến sĩ",
    "PGS.TS": "phó giáo sư tiến sĩ",
    "GS": "giáo sư",
    "ĐHQG": "Đại học Quốc gia",
    "SV": "sinh viên",
    "HS": "học sinh",
    "GV": "giáo viên",
    "DN": "doanh nghiệp",
    "DNNN": "doanh nghiệp nhà nước",
    "TMĐT": "thương mại điện tử",
    "MXH": "mạng xã hội",
    "BQP": "Bộ Quốc phòng",
    "BCA": "Bộ Công an",
}

# Emoji → spoken description (variation selectors are stripped beforehand).
_EMOJI: dict[str, str] = {
    "😀": " mặt cười ",
    "😃": " mặt cười ",
    "😄": " mặt cười ",
    "😁": " mặt cười ",
    "😂": " cười ra nước mắt ",
    "🤣": " cười ra nước mắt ",
    "😍": " mặt yêu thích ",
    "🥰": " mặt yêu thích ",
    "❤": " trái tim đỏ ",
    "🧡": " trái tim cam ",
    "💛": " trái tim vàng ",
    "💚": " trái tim xanh lá ",
    "💙": " trái tim xanh dương ",
    "👍": " ngón tay cái ",
    "👎": " ngón tay xuống ",
    "🔥": " ngọn lửa ",
    "🎉": " pháo giấy ",
    "✨": " lấp lánh ",
    "⭐": " ngôi sao ",
    "😱": " mặt sợ hãi ",
    "😢": " mặt khóc ",
    "😭": " mặt khóc ",
}

# Currency symbols → spoken unit (prefix symbols become a trailing unit).
_CURRENCY_PREFIX: dict[str, str] = {
    "$": "đô la",
    "US$": "đô la Mỹ",
    "€": "euro",
    "£": "bảng Anh",
    "¥": "yên",
    "₫": "đồng",
    "₩": "won",
    "₹": "ru pi",
    "₽": "rúp",
}

# Currency codes spoken after an amount (longest keys first via sort at use).
_CURRENCY_CODES: dict[str, str] = {
    "VNĐ": "đồng",
    "VND": "đồng",
    "đ": "đồng",
    "USD": "đô la Mỹ",
    "EUR": "euro",
    "JPY": "yên Nhật",
    "GBP": "bảng Anh",
    "CNY": "nhân dân tệ",
    "KRW": "won",
    "AUD": "đô la Úc",
    "SGD": "đô la Sing",
    "THB": "bạt Thái",
    "BTC": "bít coin",
    "ETH": "ê the",
    "USDT": "tê đơ",
}

# Math operators / special symbols → spoken words.
_SYMBOL_WORDS: dict[str, str] = {
    "×": " nhân ",  # noqa: RUF001
    "÷": " chia ",
    "≈": " xấp xỉ ",
    "≠": " khác ",
    "≤": " nhỏ hơn hoặc bằng ",
    "≥": " lớn hơn hoặc bằng ",
    "=": " bằng ",
    ">": " lớn hơn ",
    "<": " nhỏ hơn ",
    "±": " cộng trừ ",
    "&": " và ",
    "@": " a còng ",
}

# Superscript characters → their normal digit (for powers like 10⁵).
_SUPERSCRIPT_DIGITS = {
    "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4",
    "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9",
}

# Sports keywords that promote a hyphenated pair to a score (whole-word).
_SCORE_CONTEXT: tuple[str, ...] = (
    "thắng", "thua", "hòa", "hoà", "tỉ số", "tỷ số", "dẫn", "ngược dòng",
    "chủng cuộc", "đánh bại", "vượt qua", "cầm hòa", "cầm hoà", "ghi bàn",
    "tỷ lệ", "set", "ván", "trận", "lượt về", "lượt đi",
)
_SCORE_CONTEXT_RE = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(k) for k in _SCORE_CONTEXT) + r")(?!\w)",
    re.IGNORECASE,
)

# Ratio keywords that promote a colon/slash pair to a ratio.
_RATIO_CONTEXT_RE = re.compile(
    r"(?<!\w)(?:tỉ lệ|tỷ lệ|khung hình|màn hình|tỉ số|tỷ số|tỉ lệ khung)(?!\w)",
    re.IGNORECASE,
)

# Roman-numeral context words (only then is a Roman token read as a number).
_ROMAN_CONTEXT = (
    "thế kỷ", "thế kỉ", "quý", "khóa", "khoá", "kỳ", "kì", "vùng", "nhóm",
    "loại", "chương", "đại hội", "hạng", "kỷ", "phần",
)


# ---------------------------------------------------------------------------
# Regexes
# ---------------------------------------------------------------------------

_URL_RE = re.compile(r"\bhttps?://\S+", re.IGNORECASE)
_WWW_RE = re.compile(r"\bwww\.", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_IP_RE = re.compile(r"\b(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\b")
_FILE_RE = re.compile(
    r"\b([\w-]+)\.(pdf|mp4|mp3|docx?|xlsx?|pptx?|png|jpeg|gif|zip|rar|txt|csv|exe)\b",
    re.IGNORECASE,
)
_TLD_RE = re.compile(r"\.(com|vn|net|org|edu|gov|info|io|ai)\b", re.IGNORECASE)
_HASHTAG_RE = re.compile(r"#(\w+)")
_PHONE_RE = re.compile(r"(?<![\w.])(\+84|0)(\d{8,10})(?![\w])")
_TIME_RANGE_RE = re.compile(r"\b(\d{1,2})\s*h\s*[-\u2013]\s*(\d{1,2})\s*h\b", re.IGNORECASE)
_COLON_TIME_RE = re.compile(r"\b(\d{1,2}):(\d{2})(?::(\d{2}))?\b")
_H_TIME_RE = re.compile(r"\b(\d{1,2})\s*h(?:\s*(\d{1,2}))?\b", re.IGNORECASE)
_RATIO_COLON_RE = re.compile(r"\b(\d{1,3}):(\d{1,3})\b")
_YEAR_RANGE_RE = re.compile(r"\b(\d{4})\s*[-\u2013]\s*(\d{4})\b")
_ISO_DATE_RE = re.compile(r"\b(\d{4})[-/](\d{1,2})[-/](\d{1,2})\b")
_DATE_RE = re.compile(r"\b(\d{1,2})[-/](\d{1,2})(?:[-/](\d{2,4}))?\b")
# Same, but separator-aware so hyphen vs slash can default differently.
_DATE_SEP_RE = re.compile(r"\b(\d{1,2})([-/])(\d{1,2})(?:[-/](\d{2,4}))?\b")
_SPACE_DATE_RE = re.compile(
    r"\b(ngày|hôm|vào|sáng|chiều|trưa|tối|đêm|mùng|mồng)\s+"
    r"(\d{1,2})\s+(\d{1,2})(?:\s+(\d{2,4}))?\b",
    re.IGNORECASE,
)
# Date cue words that, when they immediately precede a bare d/m token, confirm
# it is a date (not a fraction/score). Checked against the text before the match.
_DATE_CUE_RE = re.compile(
    r"(?:ngày|hôm|vào|sáng|chiều|trưa|tối|đêm|mùng|mồng|trước|sau|từ|đến)\s+\S*$",
    re.IGNORECASE,
)
_SCORE_RE = re.compile(
    r"(?<![\d/\u2013-])(\d{1,3})\s*[-\u2013]\s*(\d{1,3})(?![\d.,]*[-/\u2013]\d)"
)
_FRACTION_RE = re.compile(r"\b(\d{1,3})/(\d{1,3})\b")
_ROMAN_RE = re.compile(r"\b(M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3}))\b")
_SUPERSCRIPT_RE = re.compile(r"([\w⁰¹²³⁴⁵⁶⁷⁸⁹]*?)([²³⁰¹⁴⁵⁶⁷⁸⁹]+)")
_NEGATIVE_RE = re.compile(r"(?<![\w])-\s*(\d[\d.,]*\d|\d)")
_NUMBER_RE = re.compile(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?|\d+")
_SPACED_THOUSANDS_RE = re.compile(r"\b\d{1,3}(?:\s+\d{3})+(?:,\d+)?\b")
_SPORT_AGE_RE = re.compile(r"\bU\s*[- ]?\s*(\d{2})(?=\b)", re.IGNORECASE)
_MODEL_CODE_RE = re.compile(
    r"\b(AH|UH|CH|KC|MQ|RQ|MIG|SU|F|B|C|S|T)\s*[- ]\s*(\d{1,3})(?=\b)",
    re.IGNORECASE,
)
_MODEL_PREFIX_WORDS = {
    "AH": "ây hát",
    "UH": "du hát",
    "CH": "xê hát",
    "F": "ép",
    "B": "bê",
    "C": "xê",
    "KC": "cây xê",
    "SU": "Su",
    "MIG": "MiG",
    "MQ": "em kiu",
    "RQ": "a kiu",
    "S": "ét",
    "T": "tê",
}
_FLIGHT_CODE_RE = re.compile(
    r"\b(VN|VJ|QH|BL|VU|JT|KE|OZ|QR|EK|SQ|CX|TG|AK|FD)(\d{2,4})(?=\b)",
    re.IGNORECASE,
)
_FLIGHT_PREFIX_WORDS = {
    "VN": "vê en",
    "VJ": "vê giây",
    "QH": "quy hát",
    "BL": "bê eo",
    "VU": "vê u",
    "JT": "giây tê",
    "KE": "cây i",
    "OZ": "ô dét",
    "QR": "kiu a",
    "EK": "i cây",
    "SQ": "ét kiu",
    "CX": "xê ích",
    "TG": "tê giê",
    "AK": "ây cây",
    "FD": "ép đi",
}
_LICENSE_PLATE_RE = re.compile(
    r"\b(\d{2})([A-Z]{1,2})(\d?)\s*[- ]?\s*(\d{3})(?:[.\s-]?(\d{2,3}))\b",
    re.IGNORECASE,
)
_EXCHANGE_TICKER_RE = re.compile(
    r"\b(HOSE|HNX|UPCOM)\s*[:/-]\s*([A-Z]{2,5})(?=\b)",
    re.IGNORECASE,
)
_STOCK_TICKER_CONTEXT_RE = re.compile(
    r"\b(mã cổ phiếu|mã chứng khoán|cổ phiếu|ticker|mã CK|mã)\s+([A-Z]{2,5})(?=\b)",
    re.IGNORECASE,
)
_CONTEXT_CODE_RE = re.compile(
    r"\b(mã hồ sơ|hồ sơ|mã đơn hàng|mã đơn|đơn hàng|mã vận đơn|vận đơn|"
    r"ca bệnh|bệnh nhân|mã ca|số hiệu|mã số)\s*[:#-]?\s*([A-Z]{1,5})[-\s]?(\d{2,10})(?=\b)",
    re.IGNORECASE,
)
_VERSION_RE = re.compile(r"(?<![\w])v(\d+(?:\.\d+){1,3})(?![\w])", re.IGNORECASE)
_PLATFORM_VERSION_RE = re.compile(
    r"\b(iOS|Android|Windows|macOS)\s+(\d+(?:\.\d+){0,3})(?=\b)",
    re.IGNORECASE,
)
_PLATFORM_WORDS = {
    "IOS": "ai ô ét",
    "ANDROID": "An-droi",
    "WINDOWS": "Win-đâu",
    "MACOS": "Mác ô ét",
}
_GPT_MODEL_RE = re.compile(r"\bGPT\s*[- ]?\s*(\d+(?:\.\d+)?)(o)?(?=\b)", re.IGNORECASE)
_TECH_MODEL_RE = re.compile(r"\b(RTX|GTX|RX)\s*[- ]?\s*(\d{3,5})(?=\b)", re.IGNORECASE)
_DEVICE_MODEL_RE = re.compile(
    r"\b(iPhone|iPad|Galaxy)\s+([A-Z]?\d{1,3})(?:\s+(Pro Max|Pro|Ultra|Plus|Max))?(?=\b)",
    re.IGNORECASE,
)
_DEVICE_WORDS = {
    "IPHONE": "Ai-phôn",
    "IPAD": "Ai-pát",
    "GALAXY": "Ga-la-xy",
}
_DEVICE_SUFFIX_WORDS = {
    "pro max": "Prô Mác",
    "pro": "Prô",
    "ultra": "Un-tra",
    "plus": "Plớt",
    "max": "Mác",
}
_COVID_RE = re.compile(r"\bCOVID\s*[- ]?\s*(19)?\b", re.IGNORECASE)
_SARS_COV_RE = re.compile(r"\bSARS\s*[- ]\s*CoV\s*[- ]\s*(\d+)\b", re.IGNORECASE)
_VIRUS_STRAIN_RE = re.compile(r"\b([A-Z])(\d)([A-Z])(\d)\b")
_PM_RE = re.compile(r"\bPM\s*(\d+(?:\.\d+)?)\b", re.IGNORECASE)
_CHEMICAL_FORMULA_RE = re.compile(r"\b(CO|NO|SO|O)(\d{1,2})\b")
_LEGAL_DOC_RE = re.compile(
    r"\b(\d{1,4})/(\d{4})/(NĐ-CP|ND-CP|QH\d{1,2}|TT-BTC|TT-BCA|TT-BYT|QĐ-TTG|QD-TTG)\b",
    re.IGNORECASE,
)
_LEGAL_DOC_SUFFIX_WORDS = {
    "NĐ-CP": "nghị định chính phủ",
    "ND-CP": "nghị định chính phủ",
    "TT-BTC": "thông tư bộ tài chính",
    "TT-BCA": "thông tư bộ công an",
    "TT-BYT": "thông tư bộ y tế",
    "QĐ-TTG": "quyết định thủ tướng",
    "QD-TTG": "quyết định thủ tướng",
}
_HIGHWAY_RE = re.compile(r"\bQL\s*\.?\s*(\d{1,3})([A-Z]?)\b", re.IGNORECASE)
_PROVINCIAL_ROAD_RE = re.compile(r"\b(?:ĐT|DT)\s*\.?\s*(\d{2,4})\b", re.IGNORECASE)
_KM_MARKER_RE = re.compile(r"\bkm\s*(\d{1,4})\s*\+\s*(\d{1,3})\b", re.IGNORECASE)
_ADMIN_SHORTCODE_RE = re.compile(r"\b([QP])\.?\s*(\d{1,2})(?!\w)", re.IGNORECASE)
_CLASS_CODE_RE = re.compile(r"\b(lớp|lop|khối|khoi)\s+(\d{1,2})([A-Z])(\d{1,2})(?!\w)", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Public expansion helpers
# ---------------------------------------------------------------------------

def expand_abbreviations(text: str) -> str:
    """Expand common Vietnamese news abbreviations (longest keys first).

    Dotted keys (``TP.``, ``Q.``) are matched literally; bare alphabetic keys
    (``UBND``, ``CLB``) are matched on word boundaries so they never fire inside
    a longer word.
    """
    for key in sorted(_ABBREVIATIONS, key=len, reverse=True):
        replacement = _ABBREVIATIONS[key]
        if key[-1] == ".":
            # Dotted prefix like "TP." / "Q." — match literally (the trailing
            # dot already bounds it) but require a non-word char or string start
            # before it so it is a standalone token.
            pattern = re.compile(r"(?<![\w])" + re.escape(key))
        else:
            pattern = re.compile(r"(?<![\w])" + re.escape(key) + r"(?![\w])")
        text = pattern.sub(replacement, text)
    return text


def expand_english(text: str) -> str:
    """Respell known English terms phonetically (whole-word, longest-first)."""
    result = text
    for key in sorted(_ENGLISH_PRONUNCIATIONS, key=len, reverse=True):
        pattern = re.compile(rf"(?<!\w){re.escape(key)}(?!\w)", re.IGNORECASE)
        result = pattern.sub(_ENGLISH_PRONUNCIATIONS[key], result)
    return result


def _expand_acronyms(text: str) -> str:
    """Spell out curated English acronyms letter-by-letter."""
    def _sub(match: re.Match[str]) -> str:
        token = match.group(0)
        return _ACRONYMS.get(token, token)

    keys = sorted(_ACRONYMS, key=len, reverse=True)
    pattern = re.compile(r"\b(" + "|".join(map(re.escape, keys)) + r")\b")
    return pattern.sub(_sub, text)


# ---------------------------------------------------------------------------
# Individual passes
# ---------------------------------------------------------------------------

def _replace_emoji(text: str) -> str:
    """Speak known emoji and drop variation selectors."""
    text = text.replace("\ufe0f", "")
    result = []
    for ch in text:
        result.append(_EMOJI.get(ch, ch))
    return "".join(result)


def _replace_urls(text: str) -> str:
    """Speak web URLs: strip scheme/www and voice the TLD dot."""
    def _strip(match: re.Match[str]) -> str:
        body = match.group(0).split("://", 1)[-1]
        return body

    text = _URL_RE.sub(_strip, text)
    text = _WWW_RE.sub("", text)
    return _TLD_RE.sub(lambda m: " chấm " + _tld_word(m.group(1)), text)


def _tld_word(tld: str) -> str:
    """Spoken form of a top-level domain."""
    mapping = {
        "com": "com",
        "vn": "vi en",
        "net": "nét",
        "org": "o ét gờ",
        "edu": "i đi diu",
        "gov": "gi ô vi",
        "io": "ai ô",
        "ai": "ây ai",
        "info": "in pho",
    }
    return mapping.get(tld.lower(), tld.lower())


def _replace_emails(text: str) -> str:
    """Speak emails: '@' → 'a còng', TLD dot voiced."""
    def _sub(match: re.Match[str]) -> str:
        token = match.group(0)
        token = token.replace("@", " a còng ")
        token = _TLD_RE.sub(lambda m: " chấm " + _tld_word(m.group(1)), token)
        token = token.replace(".", " chấm ")
        return token

    return _EMAIL_RE.sub(_sub, text)


def _replace_ip(text: str) -> str:
    """Speak IPv4 addresses digit-by-digit with 'chấm' separators."""
    def _sub(match: re.Match[str]) -> str:
        groups = [read_digits(match.group(i)) for i in range(1, 5)]
        return " chấm ".join(groups)

    return _IP_RE.sub(_sub, text)


def _replace_files(text: str) -> str:
    """Speak file names: '<name> chấm <ext-letters>'."""
    ext_words = {
        "pdf": "pi đi ép", "mp4": "em pi bốn", "mp3": "em pi ba",
        "doc": "đi ô xi", "docx": "đi ô xi ích", "xls": "ích eo ét",
        "xlsx": "ích eo ét ích", "ppt": "pi pi ti", "pptx": "pi pi ti ích",
        "png": "pi en gi", "jpg": "giây pi gi", "jpeg": "giây pi i gi",
        "gif": "gíp", "zip": "díp", "rar": "ra", "txt": "ti ích ti",
        "csv": "xi ét vi", "exe": "i ích i",
    }

    def _sub(match: re.Match[str]) -> str:
        name = match.group(1)
        ext = match.group(2).lower()
        return f"{name} chấm {ext_words.get(ext, ext)}"

    return _FILE_RE.sub(_sub, text)


def _replace_hashtags(text: str) -> str:
    """Speak hashtags as 'hashtag <word>'."""
    return _HASHTAG_RE.sub(lambda m: f"hashtag {m.group(1)}", text)


def _replace_phones(text: str) -> str:
    """Speak phone numbers digit-by-digit ('+84' → 'cộng tám bốn')."""
    def _sub(match: re.Match[str]) -> str:
        prefix, rest = match.group(1), match.group(2)
        head = "cộng tám bốn" if prefix == "+84" else "không"
        return f"{head} {read_digits(rest)}".strip()

    return _PHONE_RE.sub(_sub, text)

def _replace_model_codes(text: str) -> str:
    """Speak common aircraft/military model codes such as AH-64 or F 16."""
    def _sub(match: re.Match[str]) -> str:
        prefix = match.group(1).upper()
        digits = match.group(2)
        prefix_words = _MODEL_PREFIX_WORDS.get(prefix, prefix)
        return f"{prefix_words} {read_digits(digits)}"

    return _MODEL_CODE_RE.sub(_sub, text)

def _replace_sport_age_groups(text: str) -> str:
    """Speak sports age groups such as U23 as 'U hai mươi ba'."""
    return _SPORT_AGE_RE.sub(
        lambda m: f"U {number_to_words(int(m.group(1)))}",
        text,
    )

def _replace_flight_codes(text: str) -> str:
    """Speak common airline flight codes such as VN123 digit-by-digit."""
    def _sub(match: re.Match[str]) -> str:
        prefix = match.group(1).upper()
        digits = match.group(2)
        return f"{_FLIGHT_PREFIX_WORDS.get(prefix, prefix)} {read_digits(digits)}"

    return _FLIGHT_CODE_RE.sub(_sub, text)


def _read_decimal_number_words(token: str) -> str:
    """Read a short decimal token with 'phẩy' for spoken measurements."""
    if "." not in token:
        return number_to_words(int(token)) if token.isdigit() else token
    int_part, _, frac_part = token.partition(".")
    if not int_part.isdigit() or not frac_part.isdigit():
        return token
    return f"{number_to_words(int(int_part))} phẩy {read_digits(frac_part)}"

def _replace_news_domain_codes(text: str) -> str:
    """Speak common health, pollution, legal-document and traffic codes."""
    lowered = text.casefold()
    if not any(
        marker in lowered
        for marker in (
            "covid", "sars", "h5n1", "h1n1", "pm", "co2", "no2", "so2",
            "nđ-cp", "nd-cp", "qh", "tt-btc", "tt-bca", "tt-byt", "qđ-ttg",
            "ql", "đt", "dt", "km",
        )
    ):
        return text

    def _covid(match: re.Match[str]) -> str:
        suffix = match.group(1)
        return "Cô vít mười chín" if suffix else "Cô vít"

    def _sars_cov(match: re.Match[str]) -> str:
        return f"Sars cô vê {number_to_words(int(match.group(1)))}"

    def _virus(match: re.Match[str]) -> str:
        return " ".join(
            (
                _read_letters(match.group(1)),
                read_digits(match.group(2)),
                _read_letters(match.group(3)),
                read_digits(match.group(4)),
            )
        )

    def _pm(match: re.Match[str]) -> str:
        return f"pê em {_read_decimal_number_words(match.group(1))}"

    def _chemical(match: re.Match[str]) -> str:
        letters = _read_letters(match.group(1))
        return f"{letters} {number_to_words(int(match.group(2)))}"

    def _legal_doc(match: re.Match[str]) -> str:
        number = read_digits(match.group(1))
        year = read_digits(match.group(2))
        suffix = match.group(3).upper()
        if suffix.startswith("QH"):
            suffix_words = f"quốc hội {read_digits(suffix[2:])}"
        else:
            suffix_words = _LEGAL_DOC_SUFFIX_WORDS.get(suffix, _read_letters(suffix))
        return f"{number} trên {year} trên {suffix_words}"

    def _highway(match: re.Match[str]) -> str:
        route_number = number_to_words(int(match.group(1)))
        suffix = match.group(2)
        suffix_words = f" {_read_letters(suffix)}" if suffix else ""
        return f"quốc lộ {route_number}{suffix_words}"

    def _provincial_road(match: re.Match[str]) -> str:
        return f"đường tỉnh {read_digits(match.group(1))}"

    def _km_marker(match: re.Match[str]) -> str:
        km = number_to_words(int(match.group(1)))
        offset = number_to_words(int(match.group(2)))
        return f"ki lô mét {km} cộng {offset}"

    text = _COVID_RE.sub(_covid, text)
    text = _SARS_COV_RE.sub(_sars_cov, text)
    text = _VIRUS_STRAIN_RE.sub(_virus, text)
    text = _PM_RE.sub(_pm, text)
    text = _CHEMICAL_FORMULA_RE.sub(_chemical, text)
    text = _LEGAL_DOC_RE.sub(_legal_doc, text)
    text = _KM_MARKER_RE.sub(_km_marker, text)
    text = _HIGHWAY_RE.sub(_highway, text)
    return _PROVINCIAL_ROAD_RE.sub(_provincial_road, text)

def _replace_admin_and_class_codes(text: str) -> str:
    """Speak district/ward shortcodes and classroom codes naturally."""
    lowered = text.casefold()
    if not any(marker in lowered for marker in ("q1", "p1", "lớp", "lop", "khối", "khoi")):
        return text

    def _admin(match: re.Match[str]) -> str:
        prefix = match.group(1).upper()
        number = number_to_words(int(match.group(2)))
        if prefix == "Q":
            return f"quận {number}"
        if prefix == "P":
            return f"phường {number}"
        return match.group(0)

    def _class(match: re.Match[str]) -> str:
        context = match.group(1)
        grade = number_to_words(int(match.group(2)))
        section = _read_letters(match.group(3))
        class_num = number_to_words(int(match.group(4)))
        context_word = {
            "lop": "lớp",
            "khoi": "khối",
        }.get(context.casefold(), context)
        return f"{context_word} {grade} {section} {class_num}"

    text = _ADMIN_SHORTCODE_RE.sub(_admin, text)
    return _CLASS_CODE_RE.sub(_class, text)

def _replace_license_plates(text: str) -> str:
    """Speak Vietnamese-style vehicle plates digit-by-digit."""
    if not re.search(r"\b\d{2}[A-Z]", text, re.IGNORECASE):
        return text

    def _sub(match: re.Match[str]) -> str:
        province = match.group(1)
        series_letters = match.group(2)
        series_digit = match.group(3)
        number_tail = match.group(4) + (match.group(5) or "")
        parts = [read_digits(province), _read_letters(series_letters)]
        if series_digit:
            parts.append(read_digits(series_digit))
        parts.append(read_digits(number_tail))
        return " ".join(part for part in parts if part)

    return _LICENSE_PLATE_RE.sub(_sub, text)

def _replace_stock_tickers(text: str) -> str:
    """Speak stock tickers only when exchange/ticker context is present."""
    lowered = text.casefold()
    if not any(
        marker in lowered
        for marker in ("hose", "hnx", "upcom", "cổ phiếu", "chứng khoán", "ticker", "mã ck", "mã ")
    ):
        return text

    def _exchange(match: re.Match[str]) -> str:
        exchange = match.group(1)
        ticker = match.group(2)
        if not ticker.isupper():
            return match.group(0)
        return f"{_read_letters(exchange)} {_read_letters(ticker)}"

    def _context(match: re.Match[str]) -> str:
        context = match.group(1)
        ticker = match.group(2)
        return f"{context} {_read_letters(ticker)}"

    text = _EXCHANGE_TICKER_RE.sub(_exchange, text)
    return _STOCK_TICKER_CONTEXT_RE.sub(_context, text)

def _replace_contextual_codes(text: str) -> str:
    """Speak case/order/file codes such as AB123 or BN12345 with context."""
    lowered = text.casefold()
    if not any(
        marker in lowered
        for marker in (
            "mã hồ sơ",
            "hồ sơ",
            "mã đơn hàng",
            "mã đơn",
            "đơn hàng",
            "mã vận đơn",
            "vận đơn",
            "ca bệnh",
            "bệnh nhân",
            "mã ca",
            "số hiệu",
            "mã số",
        )
    ):
        return text

    def _sub(match: re.Match[str]) -> str:
        context = match.group(1)
        prefix = match.group(2)
        digits = match.group(3)
        return f"{context} {_read_letters(prefix)} {read_digits(digits)}"

    return _CONTEXT_CODE_RE.sub(_sub, text)

def _replace_version_and_product_codes(text: str) -> str:
    """Speak software versions and common tech product model codes."""
    lowered = text.casefold()
    if not (
        re.search(r"\bv\d", lowered)
        or any(
            marker in lowered
            for marker in ("gpt", "ios", "android", "windows", "macos", "iphone", "ipad", "galaxy", "rtx", "gtx", "rx ")
        )
    ):
        return text

    def _version(match: re.Match[str]) -> str:
        return f"vê {_read_dotted_number(match.group(1))}"

    def _platform(match: re.Match[str]) -> str:
        platform = match.group(1).upper()
        version = match.group(2)
        return f"{_PLATFORM_WORDS.get(platform, _read_letters(platform))} {_read_dotted_number(version)}"

    def _gpt(match: re.Match[str]) -> str:
        version = _read_dotted_number(match.group(1))
        suffix = " ô" if match.group(2) else ""
        return f"gi pi ti {version}{suffix}"

    def _tech(match: re.Match[str]) -> str:
        prefix = match.group(1)
        digits = match.group(2)
        return f"{_read_letters(prefix)} {read_digits(digits)}"

    def _device(match: re.Match[str]) -> str:
        device = match.group(1).upper()
        model = match.group(2)
        suffix = match.group(3)
        model_match = re.fullmatch(r"([A-Z]?)(\d{1,3})", model, flags=re.IGNORECASE)
        if not model_match:
            model_words = model
        else:
            letter = model_match.group(1)
            digits = model_match.group(2)
            model_parts = []
            if letter:
                model_parts.append(_read_letters(letter))
            model_parts.append(number_to_words(int(digits)))
            model_words = " ".join(model_parts)
        suffix_words = ""
        if suffix:
            suffix_words = " " + _DEVICE_SUFFIX_WORDS.get(suffix.casefold(), suffix)
        return f"{_DEVICE_WORDS.get(device, device)} {model_words}{suffix_words}"

    text = _GPT_MODEL_RE.sub(_gpt, text)
    text = _VERSION_RE.sub(_version, text)
    text = _PLATFORM_VERSION_RE.sub(_platform, text)
    text = _TECH_MODEL_RE.sub(_tech, text)
    return _DEVICE_MODEL_RE.sub(_device, text)

def _replace_long_id_digits(text: str) -> str:
    """Speak long digit runs near ID/OTP/account context digit-by-digit.

    Gated on context keywords so genuine large numbers (prices, populations)
    stay grouped. Catches OTP, account, CMND/CCCD, card numbers.
    """
    context = re.compile(
        r"(?<!\w)(?:mã|OTP|o ti pi|tài khoản|số tài khoản|CMND|CCCD|"
        r"căn cước|thẻ|số thẻ|biên lai|mã số)(?!\w)",
        re.IGNORECASE,
    )
    if not context.search(text):
        return text
    return re.sub(r"\b\d{6,}\b", lambda m: read_digits(m.group(0)), text)


def _replace_currency(text: str) -> str:
    """Speak currency amounts: prefix symbols/codes and suffix codes become words."""
    amount_pattern = r"(\d[\d.,]*(?:\s+\d{3})*)"
    # Symbol prefixes: "$99" → "99 đô la".
    for symbol, word in _CURRENCY_PREFIX.items():
        text = re.sub(
            re.escape(symbol) + r"\s*" + amount_pattern,
            lambda m, w=word: f"{m.group(1)} {w}",
            text,
        )
    # Code suffixes after a number: "100 USD" / "100USD" → "100 đô la".
    # Longest codes first so "USDT" wins over "USD", "VNĐ" over a bare suffix.
    for code in sorted(_CURRENCY_CODES, key=len, reverse=True):
        word = _CURRENCY_CODES[code]
        text = re.sub(
            amount_pattern + r"\s*" + re.escape(code) + r"(?![\w])",
            lambda m, w=word: f"{m.group(1)} {w}",
            text,
            flags=re.IGNORECASE if code.isalpha() else 0,
        )
    return text


def _replace_times(text: str) -> str:
    """Speak clock times and time ranges (colon and 'h' formats)."""
    def _range(match: re.Match[str]) -> str:
        h1, h2 = int(match.group(1)), int(match.group(2))
        if h1 > _HOUR_MAX or h2 > _HOUR_MAX:
            return match.group(0)
        return f"{read_time(h1)} đến {read_time(h2)}"

    def _colon(match: re.Match[str]) -> str:
        hour = int(match.group(1))
        minute = int(match.group(2))
        second = int(match.group(3)) if match.group(3) else None
        if hour > _HOUR_MAX or minute > _MIN_SEC_MAX:
            return match.group(0)
        if second is not None and second > _MIN_SEC_MAX:
            return match.group(0)
        return read_time(hour, minute, second)

    def _hform(match: re.Match[str]) -> str:
        hour = int(match.group(1))
        minute_raw = match.group(2)
        if hour > _HOUR_MAX:
            return match.group(0)
        minute = int(minute_raw) if minute_raw else None
        if minute is not None and minute > _MIN_SEC_MAX:
            return match.group(0)
        return read_time(hour, minute)

    text = _TIME_RANGE_RE.sub(_range, text)
    text = _COLON_TIME_RE.sub(_colon, text)
    text = _H_TIME_RE.sub(_hform, text)
    return text


def _replace_ratios(text: str) -> str:
    """Speak remaining colon pairs as ratios 'a trên b' (after time pass)."""
    return _RATIO_COLON_RE.sub(
        lambda m: f"{number_to_words(int(m.group(1)))} trên {number_to_words(int(m.group(2)))}",
        text,
    )


def _replace_year_ranges(text: str) -> str:
    """Speak 'YYYY-YYYY' as 'từ năm X đến năm Y'."""
    def _sub(match: re.Match[str]) -> str:
        y1, y2 = int(match.group(1)), int(match.group(2))
        return f"từ năm {number_to_words(y1)} đến năm {number_to_words(y2)}"

    return _YEAR_RANGE_RE.sub(_sub, text)


def _replace_dates(text: str) -> str:
    """Speak ISO and dd-mm-yyyy dates (plausibility-guarded).

    A bare ``d/m`` or ``d-m`` without a year is only treated as a date when a
    date cue word (``ngày``/``hôm``/``vào``/``sáng``/``chiều``/...) precedes it;
    otherwise it is left for the fraction/score/number passes so ``1/2`` and
    ``3-1`` are not misread as dates.
    """
    def _iso(match: re.Match[str]) -> str:
        year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
        if not (1 <= day <= _DAY_MAX and 1 <= month <= _MONTH_MAX):
            return match.group(0)
        return read_date(day, month, year)

    def _dmy(match: re.Match[str]) -> str:
        day, month = int(match.group(1)), int(match.group(3))
        sep = match.group(2)
        year_raw = match.group(4)
        if not (1 <= day <= _DAY_MAX and 1 <= month <= _MONTH_MAX):
            return match.group(0)
        has_cue = bool(_DATE_CUE_RE.search(text[: match.start()]))
        # A slash pair with no year and no date cue was already handled as a
        # fraction; here only hyphen pairs or year/cue-confirmed dates remain.
        if year_raw is None and sep == "/" and not has_cue:
            return match.group(0)
        year = int(year_raw) if year_raw else None
        spoken = read_date(day, month, year)
        if re.search(r"\b(?:ngày|mùng|mồng)\s*$", text[: match.start()], re.IGNORECASE):
            return re.sub(r"^ngày\s+", "", spoken, flags=re.IGNORECASE)
        return spoken

    def _space_dmy(match: re.Match[str]) -> str:
        cue = match.group(1)
        day, month = int(match.group(2)), int(match.group(3))
        year_raw = match.group(4)
        if not (1 <= day <= _DAY_MAX and 1 <= month <= _MONTH_MAX):
            return match.group(0)
        year = int(year_raw) if year_raw else None
        spoken = read_date(day, month, year)
        if cue.casefold() in {"ngày", "mùng", "mồng"}:
            return spoken
        return f"{cue} {spoken}"

    text = _ISO_DATE_RE.sub(_iso, text)
    text = _SPACE_DATE_RE.sub(_space_dmy, text)
    text = _DATE_SEP_RE.sub(_dmy, text)
    return text


def _replace_scores(text: str) -> str:
    """Speak a score ('a-b' or 'a:b') when a sports keyword is present."""
    if not _SCORE_CONTEXT_RE.search(text):
        return text
    text = _SCORE_RE.sub(
        lambda m: read_score(int(m.group(1)), int(m.group(2))),
        text,
    )
    # Colon scores like "thắng 3:1" (time pass already consumed real H:MM).
    text = re.sub(
        r"\b(\d{1,3}):(\d{1,3})\b",
        lambda m: read_score(int(m.group(1)), int(m.group(2))),
        text,
    )
    return text


def _replace_fractions(text: str) -> str:
    """Speak 'a/b' as a fraction (or ratio with ratio context).

    Resolves the date conflict: an in-range ``d/m`` preceded by a date cue word
    (``ngày``/``vào``/...) is left for the date pass; otherwise ``a/b`` is read
    as a fraction ("một phần hai") or, with ratio context, "a trên b".
    """
    has_ratio_ctx = bool(_RATIO_CONTEXT_RE.search(text))

    def _sub(match: re.Match[str]) -> str:
        num, den = int(match.group(1)), int(match.group(2))
        looks_like_date = 1 <= num <= _DAY_MAX and 1 <= den <= _MONTH_MAX
        if looks_like_date and not has_ratio_ctx and _DATE_CUE_RE.search(
            text[: match.start()]
        ):
            return match.group(0)
        connector = "trên" if has_ratio_ctx else "phần"
        den_word = "tư" if (den == 4 and connector == "phần") else number_to_words(den)
        return f"{number_to_words(num)} {connector} {den_word}"

    return _FRACTION_RE.sub(_sub, text)


def _roman_to_int(roman: str) -> int:
    """Convert an uppercase Roman numeral to an integer (0 if invalid)."""
    values = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
    total = 0
    prev = 0
    for ch in reversed(roman):
        cur = values.get(ch, 0)
        if cur < prev:
            total -= cur
        else:
            total += cur
            prev = cur
    return total


def _replace_roman(text: str) -> str:
    """Speak Roman numerals as numbers, but only after a context word."""
    pattern = re.compile(
        r"(?<!\w)(" + "|".join(re.escape(c) for c in _ROMAN_CONTEXT) + r")\s+"
        r"(M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3}))\b",
        re.IGNORECASE,
    )

    def _sub(match: re.Match[str]) -> str:
        context_word = match.group(1)
        roman = match.group(2).upper()
        value = _roman_to_int(roman)
        if value <= 0:
            return match.group(0)
        return f"{context_word} {number_to_words(value)}"

    return pattern.sub(_sub, text)


def _replace_units(text: str) -> str:
    """Speak measurement units and symbols attached to numbers.

    Temperature/area/volume symbols (``°C``, ``m²``, ``m³``) are unambiguous and
    replaced unconditionally. Alphabetic units (km, kg, kW, lít, ...) and ``%``
    are only spoken when they immediately follow a number, so ordinary words
    that happen to contain those letters are never mangled. Multi-character units
    are handled before their shorter prefixes (km/h before km) so the longest
    match wins.
    """
    # Unambiguous symbol units: safe to replace anywhere.
    for symbol, word in (
        ("km²", " ki lô mét vuông"),
        ("m²", " mét vuông"),
        ("km³", " ki lô mét khối"),
        ("m³", " mét khối"),
        ("°C", " độ C"),
        ("°F", " độ F"),
        ("℃", " độ C"),
        ("℉", " độ F"),
    ):
        text = text.replace(symbol, word)

    # Number-anchored units: ``<digits><unit>`` → ``<digits> <spoken unit>``.
    # Longest keys first so "km/h" wins over "km", "kWh" over "kW"/"W", etc.
    anchored = (
        ("km/h", "ki lô mét trên giờ"),
        ("m/s", "mét trên giây"),
        ("Mbps", "mê ga bít trên giây"),
        ("Gbps", "gi ga bít trên giây"),
        ("fps", "khung hình trên giây"),
        ("kWh", "ki lô oát giờ"),
        ("MWh", "mê ga oát giờ"),
        ("km2", "ki lô mét vuông"),
        ("m2", "mét vuông"),
        ("km3", "ki lô mét khối"),
        ("m3", "mét khối"),
        ("km", "ki lô mét"),
        ("cm", "xen ti mét"),
        ("mm", "mi li mét"),
        ("dm", "đề xi mét"),
        ("kg", "ki lô gam"),
        ("mg", "mi li gam"),
        ("kW", "ki lô oát"),
        ("MW", "mê ga oát"),
        ("GW", "gi ga oát"),
        ("ml", "mi li lít"),
        ("kHz", "ki lô héc"),
        ("MHz", "mê ga héc"),
        ("GHz", "gi ga héc"),
        ("Hz", "héc"),
        ("GB", "gi ga bai"),
        ("MB", "mê ga bai"),
        ("TB", "tê ra bai"),
        ("KB", "ki lô bai"),
        ("ms", "mili giây"),
        ("ha", "héc ta"),
        ("kg", "ki lô gam"),
        ("g", "gam"),
        ("W", "oát"),
        ("L", "lít"),
    )
    for unit, word in anchored:
        text = re.sub(
            r"(\d)\s*" + re.escape(unit) + r"(?![\w°²³])",
            lambda m, w=word: f"{m.group(1)} {w}",
            text,
        )
    # Percent only after a number (avoids stray '%' in code/markup).
    text = re.sub(r"(\d)\s*%", r"\1 phần trăm", text)
    return text


def _replace_superscripts(text: str) -> str:
    """Speak math powers: 'x²' → 'x bình phương', '10⁵' → '10 mũ năm'."""
    def _sub(match: re.Match[str]) -> str:
        base = match.group(1)
        sup = match.group(2)
        if sup == "²":
            return f"{base} bình phương"
        if sup == "³":
            return f"{base} lập phương"
        digits = "".join(_SUPERSCRIPT_DIGITS.get(ch, "") for ch in sup)
        if digits.isdigit():
            return f"{base} mũ {number_to_words(int(digits))}"
        return base

    return _SUPERSCRIPT_RE.sub(_sub, text)


def _replace_negatives(text: str) -> str:
    """Speak a leading minus before a number as 'âm'."""
    return _NEGATIVE_RE.sub(lambda m: "âm " + _read_numeric(m.group(1)), text)


def _replace_numbers(text: str) -> str:
    """Speak remaining standalone numbers (integers, decimals, thousands)."""
    text = _SPACED_THOUSANDS_RE.sub(
        lambda m: _read_numeric(re.sub(r"\s+", "", m.group(0))),
        text,
    )
    return _NUMBER_RE.sub(lambda m: _read_numeric(m.group(0)), text)


def _replace_symbols(text: str) -> str:
    """Speak leftover math/special symbols."""
    for symbol, word in _SYMBOL_WORDS.items():
        text = text.replace(symbol, word)
    return text


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------

def normalize_vietnamese(text: str) -> str:
    """Normalize Vietnamese news text into a fully spoken form for TTS.

    Runs the ordered TN pipeline (see module docstring). Each pass consumes the
    tokens it recognizes; ambiguous shapes are resolved with plausibility guards
    and light context gating.

    Args:
        text: Raw Vietnamese text.

    Returns:
        The fully spoken-out text suitable for the offline voice.
    """
    if not text or not text.strip():
        return ""

    result = text
    result = _replace_emoji(result)
    result = _replace_news_domain_codes(result)
    result = expand_abbreviations(result)
    result = _replace_admin_and_class_codes(result)
    result = _replace_license_plates(result)
    result = _replace_stock_tickers(result)
    result = _replace_contextual_codes(result)
    result = _replace_version_and_product_codes(result)
    result = _replace_model_codes(result)
    result = _replace_sport_age_groups(result)
    result = _replace_flight_codes(result)
    result = _replace_roman(result)          # before acronym/English so XXI isn't spelled
    result = _replace_urls(result)
    result = _replace_emails(result)
    result = _replace_ip(result)
    result = _replace_files(result)
    result = _replace_hashtags(result)
    result = _replace_phones(result)
    result = _replace_long_id_digits(result)
    result = expand_english(result)
    result = _replace_currency(result)       # before acronyms so "USD"→"đô la"
    result = _expand_acronyms(result)
    result = _replace_times(result)          # time ranges + colon + h-format
    result = _replace_year_ranges(result)
    result = _replace_scores(result)         # context-gated 'a-b' (before dates)
    result = _replace_fractions(result)      # 'a/b' (before dates; date-aware)
    result = _replace_dates(result)          # ISO + dd-mm-yyyy (cue/year gated)
    result = _replace_ratios(result)         # remaining 'a:b'
    result = _replace_units(result)          # %, units, temperature (symbols→words)
    result = _replace_superscripts(result)   # powers (after units consume m²/m³)
    result = _replace_negatives(result)
    result = _replace_numbers(result)
    result = _replace_symbols(result)        # leftover math/special symbols
    # Collapse whitespace introduced by replacements.
    result = re.sub(r"\s+", " ", result).strip()
    return result
