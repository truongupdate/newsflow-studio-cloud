from __future__ import annotations


class AppError(Exception):
    """Lỗi gốc được hiển thị cho người dùng bằng thông báo thân thiện."""

    title = "Lỗi ứng dụng"

    def __init__(self, message: str, *, details: str | None = None):
        super().__init__(message)
        self.message = message
        self.details = details


class ValidationError(AppError):
    title = "Lỗi kiểm tra dữ liệu"


class OperationCancelledError(AppError):
    """Người dùng chủ động hủy tác vụ (không phải lỗi thật).

    Dùng để phân biệt "bị hủy" với "ffmpeg/tiến trình lỗi" ở các lớp gọi
    (vd: batch_queue đánh dấu CANCELLED thay vì FAILED). Kế thừa AppError để
    các handler hiển thị lỗi sẵn có vẫn hiện thông báo thân thiện.
    """

    title = "Đã hủy tác vụ"


class ProviderError(AppError):
    title = "Lỗi provider"


# Bảng gợi ý khắc phục cho các lỗi phổ biến. Mỗi mục là (các từ khóa nhận diện
# trong message kỹ thuật, gợi ý tiếng Việt cho người dùng). Khớp không phân biệt
# hoa thường; mục nào khớp đầu tiên sẽ được dùng.
_ERROR_HINTS: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("ffmpeg", "ffprobe", "winerror 2", "the system cannot find the file"),
        "Kiểm tra đã cài FFmpeg và đường dẫn ffmpeg/ffprobe trong phần Cài đặt.",
    ),
    (
        ("faster-whisper", "faster_whisper", "whispermodel"),
        "Cài faster-whisper: python -m pip install faster-whisper.",
    ),
    (
        ("melotts", "melo"),
        "Cài MeloTTS: python -m pip install MeloTTS, hoặc đổi sang TTS khác (Edge/Piper).",
    ),
    (
        ("edge-tts", "edge_tts"),
        "Cài edge-tts: python -m pip install edge-tts, và đảm bảo có kết nối mạng.",
    ),
    (
        ("pyttsx3",),
        "Cài pyttsx3: python -m pip install pyttsx3.",
    ),
    (
        ("429", "rate limit", "quota", "too many requests", "insufficient_quota"),
        "API đang bị giới hạn hoặc hết quota. Chờ vài phút, giảm tốc độ gửi, hoặc nâng hạn mức/đổi API key.",
    ),
    (
        ("api key", "api_key", "unauthorized", "401", "403", "invalid key", "authentication"),
        "API key sai hoặc thiếu quyền. Kiểm tra lại API key trong phần Cài đặt.",
    ),
    (
        ("no audio", "không có luồng audio", "audio stream", "require audio"),
        "Video không có luồng audio. Hãy chọn video có tiếng hoặc cung cấp file audio riêng.",
    ),
    (
        ("moov atom", "invalid data", "corrupt", "could not find codec", "không đọc được", "hỏng"),
        "File video có thể bị hỏng hoặc sai định dạng. Thử tải/encode lại bằng FFmpeg.",
    ),
    (
        ("timeout", "timed out", "quá thời gian"),
        "Thao tác quá thời gian chờ. Kiểm tra mạng hoặc thử lại với input nhỏ hơn.",
    ),
    (
        ("connection", "network", "getaddrinfo", "max retries", "connection refused"),
        "Lỗi kết nối mạng. Kiểm tra Internet/endpoint rồi thử lại.",
    ),
)


def hint_for_error(error: object) -> str:
    """Suy ra gợi ý khắc phục tiếng Việt từ một exception hoặc chuỗi lỗi.

    Trả về chuỗi rỗng nếu không nhận diện được lỗi phổ biến nào.
    """
    text = str(error or "").casefold()
    if not text:
        return ""
    for keywords, hint in _ERROR_HINTS:
        if any(keyword in text for keyword in keywords):
            return hint
    return ""
