"""Small Proxy VN API wrapper used by Auto Publish proxy settings."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ProxyItem:
    id: str
    proxy_url: str
    source: str
    raw: dict[str, Any] = field(default_factory=dict)


class ProxyVnClient:
    """Thin, mockable client for Proxy VN static and rotating APIs."""

    STATIC_URL = "https://proxy.vn/apiv2/listproxy.php"
    ROTATING_URL = "https://proxyxoay.shop/api/get.php"

    def __init__(
        self,
        *,
        static_api_key: str = "",
        rotating_api_key: str = "",
        session: Any | None = None,
    ) -> None:
        self.static_api_key = static_api_key
        self.rotating_api_key = rotating_api_key
        if session is None:
            import requests

            session = requests.Session()
        self.session = session

    def list_static_proxies(self) -> list[ProxyItem]:
        payload = self._get_json(
            self.STATIC_URL,
            api_key=self.static_api_key,
            extra_params={"idproxy": "all"},
        )
        records = _records_from_payload(payload)
        return [item for record in records if (item := _item_from_record(record, "static")) is not None]

    def rotate_proxy(self) -> ProxyItem:
        payload = self._get_json(self.ROTATING_URL, api_key=self.rotating_api_key)
        item = _item_from_record(payload, "rotating")
        if item is None:
            raise ValueError("Proxy VN rotating response did not contain a proxy")
        return item

    def _get_json(
        self,
        url: str,
        *,
        api_key: str,
        extra_params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not str(api_key or "").strip():
            raise ValueError("Proxy VN API key is required")
        params = {"key": api_key}
        params.update(extra_params or {})
        response = self.session.get(url, params=params, timeout=30)
        response.raise_for_status()
        payload = response.json()
        return payload if isinstance(payload, dict) else {"data": payload}


def _records_from_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ("data", "items", "proxies", "result"):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        if isinstance(value, dict):
            return [value]
    return [payload]


def _item_from_record(record: dict[str, Any], source: str) -> ProxyItem | None:
    proxy = str(
        record.get("proxy_url")
        or record.get("proxyhttp")
        or record.get("proxy")
        or record.get("http")
        or ""
    ).strip()
    host = str(record.get("host") or record.get("ip") or "").strip()
    port = str(record.get("port") or "").strip()
    username = str(record.get("username") or record.get("user") or "").strip()
    password = str(record.get("password") or record.get("pass") or "").strip()
    if not proxy and host and port:
        proxy = f"{host}:{port}"
    if not proxy:
        return None
    proxy_url = _normalize_proxy_url(
        proxy,
        username=username,
        password=password,
        proxy_type=str(record.get("type") or "http"),
    )
    return ProxyItem(str(record.get("idproxy") or record.get("id") or record.get("key") or source), proxy_url, source, dict(record))


def _normalize_proxy_url(
    value: str,
    *,
    username: str = "",
    password: str = "",
    proxy_type: str = "http",
) -> str:
    proxy = value.strip().rstrip(":")
    if "://" not in proxy:
        parts = proxy.split(":")
        if len(parts) >= 4 and not username:
            host, port, username, password = parts[0], parts[1], parts[2], ":".join(parts[3:])
            proxy = f"{host}:{port}"
    if "://" not in proxy:
        scheme = "socks5" if str(proxy_type or "").lower() == "socks5" else "http"
        proxy = f"{scheme}://" + proxy
    if username and "@" not in proxy:
        scheme, rest = proxy.split("://", 1)
        auth = username if not password else f"{username}:{password}"
        proxy = f"{scheme}://{auth}@{rest}"
    return proxy
