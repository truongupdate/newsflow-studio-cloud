"""Catalog of selectable per-category RSS feeds for Vietnamese outlets.

File: app/services/feed_catalog.py
Purpose: Provide the News Feed settings UI with a verified, real catalog of the
    categories ("chuyên mục") each Vietnamese outlet publishes as an RSS feed,
    so the operator can choose exactly which sites and topics to crawl. Every
    feed URL in this catalog was confirmed to resolve to a non-empty RSS feed
    against the live sites; fabricated/broken endpoints are intentionally
    excluded.
Author: NewsFlow AI Team — Ingestion stream
Date: 2026-06-01
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app_newsflow_legacy.core.constants import NewsCategory

__all__ = [
    "FEED_CATALOG",
    "CatalogSource",
    "FeedCategory",
    "catalog_source",
    "category_for_slug",
    "category_label",
]

# Maps category slugs (across all outlets) to the coarse NewsCategory enum.
# Driven by the operator's feed choice, this is far more reliable than per-page
# detection for outlets (e.g. VnExpress) that expose no section metadata.
_SLUG_TO_CATEGORY: dict[str, NewsCategory] = {
    # Showbiz / entertainment / culture
    "giai-tri": NewsCategory.SHOWBIZ,
    "van-hoa": NewsCategory.CULTURE,
    "star": NewsCategory.SHOWBIZ,
    "cine": NewsCategory.SHOWBIZ,
    "musik": NewsCategory.SHOWBIZ,
    "beauty-fashion": NewsCategory.SHOWBIZ,
    "d-buzz": NewsCategory.LIFESTYLE,
    # Sports
    "the-thao": NewsCategory.SPORTS,
    "sport": NewsCategory.SPORTS,
    # Business / economy / real estate
    "kinh-doanh": NewsCategory.BUSINESS,
    "kinh-te": NewsCategory.BUSINESS,
    "money14": NewsCategory.BUSINESS,
    "bat-dong-san": NewsCategory.REAL_ESTATE,
    # Technology / science / digital
    "cong-nghe": NewsCategory.TECHNOLOGY,
    "so-hoa": NewsCategory.TECHNOLOGY,
    "suc-manh-so": NewsCategory.TECHNOLOGY,
    "tek-life": NewsCategory.TECHNOLOGY,
    "tech-fun": NewsCategory.TECHNOLOGY,
    "khoa-hoc": NewsCategory.SCIENCE,
    # Current affairs / world / law
    "thoi-su": NewsCategory.POLITICS,
    "su-kien": NewsCategory.POLITICS,
    "xa-hoi": NewsCategory.POLITICS,
    "chinh-tri": NewsCategory.POLITICS,
    "the-gioi": NewsCategory.WORLD,
    "the-gioi-do-day": NewsCategory.WORLD,
    "phap-luat": NewsCategory.LAW,
    # Education / health / life / travel
    "giao-duc": NewsCategory.EDUCATION,
    "hoc-duong": NewsCategory.EDUCATION,
    "suc-khoe": NewsCategory.HEALTH,
    "doi-song": NewsCategory.LIFESTYLE,
    "hot-trend": NewsCategory.LIFESTYLE,
    "nhip-song-moi": NewsCategory.LIFESTYLE,
    "soha-shorts": NewsCategory.LIFESTYLE,
    "du-lich": NewsCategory.TRAVEL,
    "an-choi-di": NewsCategory.TRAVEL,
    # Vehicles
    "xe": NewsCategory.AUTO,
    "oto-xe-may": NewsCategory.AUTO,
    "o-to-xe-may": NewsCategory.AUTO,
    # Youth / opinion
    "gioi-tre": NewsCategory.YOUTH,
    "nong-tren-mang": NewsCategory.YOUTH,
    "the-gioi-mang": NewsCategory.YOUTH,
    "cong-dong-mang": NewsCategory.YOUTH,
    "truy-vet-mang-xa-hoi": NewsCategory.YOUTH,
    "y-kien": NewsCategory.OPINION,
}


def category_for_slug(slug: str) -> NewsCategory:
    """Map a catalogue category slug to a :class:`NewsCategory`.

    Args:
        slug: The category slug (e.g. ``"giai-tri"``).

    Returns:
        The mapped :class:`NewsCategory`, or :attr:`NewsCategory.OTHER` when the
        slug has no specific mapping (e.g. ``"tin-moi-nhat"``/``"home"`` —
        front-page feeds that mix every section).
    """
    return _SLUG_TO_CATEGORY.get(slug, NewsCategory.OTHER)


@dataclass(frozen=True)
class FeedCategory:
    """A single selectable category feed for a source.

    Attributes:
        slug: Stable identifier for the category within its source (used as the
            persisted selection key and to build the RSS URL).
        label: Human-readable Vietnamese category name shown in the UI.
        rss_url: The verified RSS feed URL for this category.
    """

    slug: str
    label: str
    rss_url: str


@dataclass(frozen=True)
class CatalogSource:
    """A news outlet and the set of category feeds it offers.

    Attributes:
        key: Stable source identifier (matches the outlet ``name`` used by the
            crawler's default sources).
        name: Human-readable outlet name.
        homepage: Outlet homepage URL.
        categories: The outlet's selectable category feeds.
    """

    key: str
    name: str
    homepage: str
    categories: tuple[FeedCategory, ...] = field(default_factory=tuple)

    def category(self, slug: str) -> FeedCategory | None:
        """Return the category with ``slug``, or None when absent."""
        return next((c for c in self.categories if c.slug == slug), None)


def _vnexpress() -> CatalogSource:
    base = "https://vnexpress.net/rss"
    items = [
        ("tin-moi-nhat", "Tin mới nhất"),
        ("thoi-su", "Thời sự"),
        ("the-gioi", "Thế giới"),
        ("kinh-doanh", "Kinh doanh"),
        ("khoa-hoc", "Khoa học"),
        ("giai-tri", "Giải trí"),
        ("the-thao", "Thể thao"),
        ("phap-luat", "Pháp luật"),
        ("giao-duc", "Giáo dục"),
        ("suc-khoe", "Sức khỏe"),
        ("doi-song", "Đời sống"),
        ("du-lich", "Du lịch"),
        ("so-hoa", "Số hóa"),
        ("oto-xe-may", "Xe"),
        ("y-kien", "Ý kiến"),
    ]
    return CatalogSource(
        key="VnExpress",
        name="VnExpress",
        homepage="https://vnexpress.net",
        categories=tuple(
            FeedCategory(slug, label, f"{base}/{slug}.rss") for slug, label in items
        ),
    )


def _tuoitre() -> CatalogSource:
    base = "https://tuoitre.vn/rss"
    items = [
        ("tin-moi-nhat", "Tin mới nhất"),
        ("thoi-su", "Thời sự"),
        ("the-gioi", "Thế giới"),
        ("phap-luat", "Pháp luật"),
        ("kinh-doanh", "Kinh doanh"),
        ("cong-nghe", "Công nghệ"),
        ("xe", "Xe"),
        ("du-lich", "Du lịch"),
        ("van-hoa", "Văn hóa"),
        ("giai-tri", "Giải trí"),
        ("the-thao", "Thể thao"),
        ("giao-duc", "Giáo dục"),
        ("nha-dat", "Nhà đất"),
        ("suc-khoe", "Sức khỏe"),
    ]
    return CatalogSource(
        key="Tuổi Trẻ",
        name="Tuổi Trẻ",
        homepage="https://tuoitre.vn",
        categories=tuple(
            FeedCategory(slug, label, f"{base}/{slug}.rss") for slug, label in items
        ),
    )


def _thanhnien() -> CatalogSource:
    base = "https://thanhnien.vn/rss"
    items = [
        ("home", "Trang chủ"),
        ("thoi-su", "Thời sự"),
        ("the-gioi", "Thế giới"),
        ("kinh-te", "Kinh tế"),
        ("doi-song", "Đời sống"),
        ("suc-khoe", "Sức khỏe"),
        ("gioi-tre", "Giới trẻ"),
        ("giao-duc", "Giáo dục"),
        ("du-lich", "Du lịch"),
        ("van-hoa", "Văn hóa"),
        ("giai-tri", "Giải trí"),
        ("the-thao", "Thể thao"),
        ("xe", "Xe"),
    ]
    categories = [
        FeedCategory(slug, label, f"{base}/{slug}.rss") for slug, label in items
    ]
    categories.extend(
        [
            FeedCategory(
                "the-gioi-mang",
                "Thế giới mạng",
                "https://thanhnien.vn/rss/gioi-tre/the-gioi-mang.rss",
            ),
            FeedCategory("video", "Video", "https://thanhnien.vn/rss/video.rss"),
        ]
    )
    return CatalogSource(
        key="Thanh Niên",
        name="Thanh Niên",
        homepage="https://thanhnien.vn",
        categories=tuple(categories),
    )


def _dantri() -> CatalogSource:
    base = "https://dantri.com.vn/rss"
    items = [
        ("home", "Trang chủ"),
        ("su-kien", "Sự kiện"),
        ("the-gioi", "Thế giới"),
        ("xa-hoi", "Xã hội"),
        ("kinh-doanh", "Kinh doanh"),
        ("bat-dong-san", "Bất động sản"),
        ("the-thao", "Thể thao"),
        ("giao-duc", "Giáo dục"),
        ("giai-tri", "Giải trí"),
        ("suc-khoe", "Sức khỏe"),
        ("suc-manh-so", "Sức mạnh số"),
        ("o-to-xe-may", "Ô tô - Xe máy"),
        ("phap-luat", "Pháp luật"),
        ("du-lich", "Du lịch"),
        ("d-buzz", "D-Buzz"),
    ]
    return CatalogSource(
        key="Dân Trí",
        name="Dân Trí",
        homepage="https://dantri.com.vn",
        categories=tuple(
            FeedCategory(slug, label, f"{base}/{slug}.rss") for slug, label in items
        ),
    )


def _vietnamnet() -> CatalogSource:
    base = "https://vietnamnet.vn/rss"
    items = [
        ("thoi-su", "Thời sự"),
        ("kinh-doanh", "Kinh doanh"),
        ("the-thao", "Thể thao"),
        ("giai-tri", "Giải trí"),
        ("the-gioi", "Thế giới"),
        ("giao-duc", "Giáo dục"),
        ("suc-khoe", "Sức khỏe"),
        ("doi-song", "Đời sống"),
        ("cong-nghe", "Công nghệ"),
        ("phap-luat", "Pháp luật"),
        ("oto-xe-may", "Ô tô xe máy"),
        ("bat-dong-san", "Bất động sản"),
        ("du-lich", "Du lịch"),
    ]
    return CatalogSource(
        key="Vietnamnet",
        name="Vietnamnet",
        homepage="https://vietnamnet.vn",
        categories=tuple(
            FeedCategory(slug, label, f"{base}/{slug}.rss") for slug, label in items
        ),
    )


def _kenh14() -> CatalogSource:
    items = [
        ("home", "Trang chủ", "https://kenh14.vn/rss/home.rss"),
        ("star", "Star", "https://kenh14.vn/star.rss"),
        ("cine", "Ciné", "https://kenh14.vn/cine.rss"),
        ("musik", "Musik", "https://kenh14.vn/musik.rss"),
        ("beauty-fashion", "Beauty & Fashion", "https://kenh14.vn/beauty-fashion.rss"),
        ("doi-song", "Đời sống", "https://kenh14.vn/doi-song.rss"),
        ("hot-trend", "Hot trend", "https://kenh14.vn/rss/doi-song/hot-trend.rss"),
        ("money14", "Money.14", "https://kenh14.vn/money14.rss"),
        ("an-choi-di", "Ăn - Chơi - Đi", "https://kenh14.vn/an-choi-di.rss"),
        ("xa-hoi", "Xã hội", "https://kenh14.vn/xa-hoi.rss"),
        (
            "nong-tren-mang",
            "Nóng trên mạng",
            "https://kenh14.vn/rss/xa-hoi/nong-tren-mang.rss",
        ),
        ("suc-khoe", "Sức khỏe", "https://kenh14.vn/suc-khoe.rss"),
        ("tek-life", "Tek-life", "https://kenh14.vn/tek-life.rss"),
        ("hoc-duong", "Học đường", "https://kenh14.vn/hoc-duong.rss"),
        ("sport", "Sport", "https://kenh14.vn/sport.rss"),
        ("the-gioi-do-day", "Thế giới đó đây", "https://kenh14.vn/the-gioi-do-day.rss"),
    ]
    return CatalogSource(
        key="Kênh 14",
        name="Kênh 14",
        homepage="https://kenh14.vn",
        categories=tuple(FeedCategory(slug, label, rss_url) for slug, label, rss_url in items),
    )


def _znews() -> CatalogSource:
    base = "https://znews.vn/rss"
    items = [
        ("thoi-su", "Thời sự"),
        ("xa-hoi", "Xã hội"),
        ("the-gioi", "Thế giới"),
        ("cong-nghe", "Công nghệ"),
        ("giai-tri", "Giải trí"),
        ("the-thao", "Thể thao"),
        ("suc-khoe", "Sức khỏe"),
        ("doi-song", "Đời sống"),
        ("giao-duc", "Giáo dục"),
        ("phap-luat", "Pháp luật"),
        ("du-lich", "Du lịch"),
    ]
    return CatalogSource(
        key="Znews",
        name="Znews",
        homepage="https://znews.vn",
        categories=tuple(
            FeedCategory(slug, label, f"{base}/{slug}.rss") for slug, label in items
        ),
    )


def _soha() -> CatalogSource:
    items = [
        ("nhip-song-moi", "Nhịp sống mới", "https://soha.vn/rss/nhip-song-moi.rss"),
        ("soha-shorts", "Soha Shorts", "https://soha.vn/rss/soha-shorts.rss"),
        ("tech-fun", "Tech fun", "https://soha.vn/rss/cong-nghe/tech-fun.rss"),
    ]
    return CatalogSource(
        key="Soha",
        name="Soha",
        homepage="https://soha.vn",
        categories=tuple(FeedCategory(slug, label, rss_url) for slug, label, rss_url in items),
    )


def _nguoiduatin() -> CatalogSource:
    items = [
        (
            "cong-dong-mang",
            "Cộng đồng mạng",
            "https://www.nguoiduatin.vn/rss/doi-song/cong-dong-mang.rss",
        ),
        ("video", "Video", "https://www.nguoiduatin.vn/rss/video.rss"),
    ]
    return CatalogSource(
        key="Người Đưa Tin",
        name="Người Đưa Tin",
        homepage="https://www.nguoiduatin.vn",
        categories=tuple(FeedCategory(slug, label, rss_url) for slug, label, rss_url in items),
    )


def _tienphong() -> CatalogSource:
    items = [
        ("cong-dong-mang", "Cộng đồng mạng", "https://tienphong.vn/rss/cong-dong-mang-26.rss"),
        ("video", "Video", "https://tienphong.vn/rss/video-clip-115.rss"),
    ]
    return CatalogSource(
        key="Tiền Phong",
        name="Tiền Phong",
        homepage="https://tienphong.vn",
        categories=tuple(FeedCategory(slug, label, rss_url) for slug, label, rss_url in items),
    )


def _nguoilaodong() -> CatalogSource:
    items = [
        (
            "truy-vet-mang-xa-hoi",
            "Truy vết mạng xã hội",
            "https://nld.com.vn/rss/truy-vet-mang-xa-hoi.rss",
        ),
        ("video", "Video", "https://nld.com.vn/rss/video.rss"),
    ]
    return CatalogSource(
        key="Người Lao Động",
        name="Người Lao Động",
        homepage="https://nld.com.vn",
        categories=tuple(FeedCategory(slug, label, rss_url) for slug, label, rss_url in items),
    )


# The verified catalog, ordered as shown in the News Feed settings dialog.
FEED_CATALOG: tuple[CatalogSource, ...] = (
    _vnexpress(),
    _tuoitre(),
    _thanhnien(),
    _dantri(),
    _vietnamnet(),
    _kenh14(),
    _znews(),
    _soha(),
    _nguoiduatin(),
    _tienphong(),
    _nguoilaodong(),
)


def catalog_source(key: str) -> CatalogSource | None:
    """Return the catalog source for ``key``, or None when unknown.

    Args:
        key: The source identifier (e.g. ``"VnExpress"``).

    Returns:
        The matching :class:`CatalogSource`, or None.
    """
    return next((s for s in FEED_CATALOG if s.key == key), None)


def category_label(source_key: str, slug: str) -> str:
    """Return the human-readable label for a source's category slug.

    Args:
        source_key: The source identifier.
        slug: The category slug.

    Returns:
        The category label, or the slug itself when not found.
    """
    source = catalog_source(source_key)
    if source is not None:
        category = source.category(slug)
        if category is not None:
            return category.label
    return slug
