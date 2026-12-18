"""Bounded public-document downloads shared by web sources and model images."""
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import httpx

from app.errors import AppError


def public_url(url):
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError()
        if parsed.port not in {None, 80, 443}:
            raise ValueError()
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
            raise ValueError()
    except (ValueError, OSError) as error:
        raise AppError(422, "PUBLIC_URL_REQUIRED", "只能读取可公开访问的 HTTP/HTTPS 网页") from error
    return url


def download_public(url, *, max_bytes=8_000_000):
    try:
        with httpx.Client(timeout=30, follow_redirects=False, trust_env=False) as client:
            for _ in range(6):
                public_url(url)
                with client.stream("GET", url, headers={"User-Agent": "PatentCompass/1.0 (research source reader)"}) as response:
                    if response.is_redirect:
                        url = urljoin(url, response.headers.get("location", ""))
                        continue
                    response.raise_for_status()
                    chunks, size = [], 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            raise AppError(422, "SOURCE_TOO_LARGE", "资料超过允许读取的大小")
                        chunks.append(chunk)
                    return b"".join(chunks), response.headers.get("content-type", ""), url
    except httpx.HTTPError as error:
        raise AppError(502, "SOURCE_FETCH_FAILED", "无法读取网页正文，请更换来源或稍后重试") from error
    raise AppError(422, "SOURCE_REDIRECT_LIMIT", "网页跳转次数过多，无法取得正文")
