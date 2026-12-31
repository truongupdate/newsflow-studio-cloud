from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TranslationQualityCase:
    case_id: str
    source_language: str
    target_language: str
    source_text: str
    reference_meaning: str
    required_patterns: tuple[str, ...]
    forbidden_patterns: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TranslationCaseResult:
    case: TranslationQualityCase
    output: str
    passed: bool
    missing_patterns: tuple[str, ...]
    forbidden_hits: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TranslationQualityReport:
    score: int
    total: int
    case_results: tuple[TranslationCaseResult, ...]

    @property
    def passed(self) -> bool:
        return self.score == self.total

    @property
    def failed_cases(self) -> tuple[TranslationQualityCase, ...]:
        return tuple(result.case for result in self.case_results if not result.passed)


TRANSLATION_QUALITY_CASES: tuple[TranslationQualityCase, ...] = (
    TranslationQualityCase(
        case_id="zh_return_call",
        source_language="zh-CN",
        target_language="vi",
        source_text="\u4ed6\u660e\u660e\u7b54\u5e94\u6211\u4f1a\u56de\u6765\uff0c"
        "\u53ef\u73b0\u5728\u8fde\u7535\u8bdd\u90fd\u4e0d\u63a5\u3002",
        reference_meaning=("Ro rang anh ay da hua se quay lai, vay ma gio den dien thoai cung khong nghe."),
        required_patterns=(
            r"\b(hua|da hua)\b",
            r"\b(quay lai|tro lai|tro ve|ve lai)\b",
            r"\b(dien thoai|cuoc goi|goi dien)\b",
            r"\b(khong nghe|khong bat may|khong tra loi|khong nhan may|khong tham chi tra loi)\b",
        ),
        forbidden_patterns=(
            r"[\u3400-\u9fff]",
            r"\b(rang|la)\s+(toi|minh)\s+(se\s+)?(quay lai|tro lai|ve lai)\b",
        ),
    ),
    TranslationQualityCase(
        case_id="zh_help_denial",
        source_language="zh-CN",
        target_language="vi",
        source_text="\u4f60\u4e0d\u662f\u8bf4\u8981\u5e2e\u6211\u5417\uff1f"
        "\u73b0\u5728\u600e\u4e48\u4e0d\u8ba4\u8d26\u4e86\uff1f",
        reference_meaning="Chang phai anh noi se giup toi sao? Sao gio lai choi roi?",
        required_patterns=(
            r"\b(giup|giup toi|giup minh)\b",
            r"\b(chang phai|khong phai|da noi|noi la|chinh anh noi|ban khong noi|anh khong noi)\b",
            r"\b(choi|khong nhan|khong chiu trach nhiem|nuot loi|lat long|lat keo|phu nhan|khong giu loi)\b",
        ),
        forbidden_patterns=(r"[\u3400-\u9fff]",),
    ),
    TranslationQualityCase(
        case_id="en_had_my_back",
        source_language="en",
        target_language="vi",
        source_text="You said you had my back, but when things got ugly, you disappeared.",
        reference_meaning="Anh noi se dung ve phia toi, nhung khi moi chuyen te di thi anh bien mat.",
        required_patterns=(
            r"\b(dung ve phia|ung ho|ho tro|chong lung|bao ve|sat canh|o ben)\b",
            r"\b(te|toi te|xau|rac roi|cang|kho khan|chuyen xau di)\b",
            r"\b(bien mat|mat tam|bo di|khong thay dau|mat hut)\b",
        ),
        forbidden_patterns=(r"\bquay lai\b",),
    ),
    TranslationQualityCase(
        case_id="en_covering_brother",
        source_language="en",
        target_language="vi",
        source_text="She wasn't stealing the money; she was covering for her brother.",
        reference_meaning="Co ay khong trom tien, co ay dang bao che cho anh trai minh.",
        required_patterns=(
            r"\b(khong|chang|dau co)\b.{0,40}\b(trom|an cap|danh cap|lay cap|lay tien)\b|"
            r"\b(trom|an cap|danh cap|lay cap|lay tien)\b.{0,40}\b(khong|chang|dau co)\b",
            r"\b(bao che|che giau|nhan thay|do toi|ganh toi|che cho|bao ve)\b",
            r"\b(anh trai|em trai|nguoi anh|nguoi em|anh minh|em minh)\b",
        ),
        forbidden_patterns=(r"\btim kiem\b",),
    ),
    TranslationQualityCase(
        case_id="zh_game_lu_gambling",
        source_language="zh-CN",
        target_language="vi",
        source_text="\u5f53\u7136\u662f\u8001\u6837\u5b50\uff0c"
        "\u628a\u54b1\u7684\u5b50\u5f39\u90fd\u6253\u51fa\u53bb\u55bd\u3002"
        "\u6211\u5c31\u77e5\u9053\u4f60\u8fd9\u8d4c\u72d7\uff0c"
        "\u8fd9\u4e48\u559c\u6b22\u73a9\u9c81\u54e5\u554a\uff1f",
        reference_meaning=("Tat nhien la nhu cu, ban sach dan ra. Toi biet ngay cau thich do den va thich choi Lu Ge."),
        required_patterns=(
            r"\b(ban|xa|dung)\b.{0,30}\b(het|sach|sach sanh sanh|toan bo)\b.{0,30}\b(dan)\b|"
            r"\b(dan)\b.{0,30}\b(het|sach|sach sanh sanh|toan bo)\b",
            r"\b(nghien co bac|thich do den|ham do den|do den|con bac|con co bac|ten co bac)\b",
            r"\b(choi|dung|main|cam)\b.{0,20}\b(lu ge|anh lu|lu)\b",
        ),
        forbidden_patterns=(
            r"\bchoi voi\s+(lu ge|anh lu|lu)\b",
            r"\bnguoi hay danh cuoc\b",
            r"\b(con cho|lo ge|lo ghe|rogo|lo\s+ge|lo\s+ghe)\b",
        ),
    ),
    TranslationQualityCase(
        case_id="zh_game_glasses_beard",
        source_language="zh-CN",
        target_language="vi",
        source_text="\u5b8c\u4e86\u5417\uff1f\u4e0d\u662f\uff0c"
        "\u4f60\u770b\u8fd9\u4e4c\u9c81\u9c81\u957f\u7684\u3002\u554a\uff1f"
        "\u5c0f\u773c\u955c\u52a0\u7edc\u816e\u80e1\uff1f\u4e0d\u5bf9\u3002"
        "\u591a\u7d2f\u554a\uff01\u4f60\u5230\u5e95\u6253\u7684\u4ec0\u4e48\u5b50\u5f39\uff1f",
        reference_meaning=(
            "Co phai la xong roi khong? Khong, nhin Uluulu di. Kinh nho voi rau quai non. "
            "Khong dung. Phien qua. Cuoi cung cau ban loai dan gi?"
        ),
        required_patterns=(
            r"\b(kinh nho|cap kinh nho|deo kinh nho|mat kinh nho)\b",
            r"\b(rau quai non|bo rau quai non|rau quai ham|rau ria)\b",
            r"\b(ban|na|xa|dung)\b.{0,30}\b(dan|loai dan)\b|\b(dan|loai dan)\b.{0,30}\b(gi|nao)\b",
            r"\b(uluulu|ululu|u lu lu|wululu|wu lu lu)\b",
        ),
        forbidden_patterns=(
            r"\b(tiger|ho|con ho|lese tiger|small glasses)\b",
            r"\b(oc lu lu|oclu lu|oc lulu)\b",
            r"\bqua met moi\b",
        ),
    ),
)


def evaluate_translation_outputs(
    outputs_by_case_id: Mapping[str, str],
    cases: tuple[TranslationQualityCase, ...] = TRANSLATION_QUALITY_CASES,
) -> TranslationQualityReport:
    results: list[TranslationCaseResult] = []
    for case in cases:
        output = str(outputs_by_case_id.get(case.case_id, "") or "")
        normalized = _normalize(output)
        missing = tuple(
            pattern
            for pattern in case.required_patterns
            if not re.search(pattern, normalized, flags=re.IGNORECASE | re.UNICODE)
        )
        forbidden = tuple(
            pattern
            for pattern in case.forbidden_patterns
            if re.search(pattern, normalized, flags=re.IGNORECASE | re.UNICODE)
        )
        results.append(
            TranslationCaseResult(
                case=case,
                output=output,
                passed=not missing and not forbidden,
                missing_patterns=missing,
                forbidden_hits=forbidden,
            )
        )
    score = sum(1 for result in results if result.passed)
    return TranslationQualityReport(score=score, total=len(results), case_results=tuple(results))


def _normalize(text: str) -> str:
    value = " ".join(str(text or "").split())
    value = value.replace("đ", "d").replace("Đ", "D")
    value = unicodedata.normalize("NFKD", value)
    value = "".join(character for character in value if not unicodedata.combining(character))
    return value.strip().casefold()
