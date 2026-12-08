from __future__ import annotations

import ipaddress
import logging
import re
import socket
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from app.integrations.media_downloader import MediaDownloader

logger = logging.getLogger(__name__)

_SKIP_IMAGE_TOKENS = (
    "logo",
    "favicon",
    "icon",
    "sprite",
    "spacer",
    "blank",
    "pixel",
    "tracker",
    "tracking",
    "badge",
    "avatar",
    "profile_default",
    "emoticon",
    "sticker",
    "btn_",
    "button",
    "1x1",
    "loading",
    "placeholder",
    "w80_blur",
    "_blur",
    "/ic_",
)
_BINARY_DOC_EXTS = (".pdf", ".zip", ".gz", ".mp4", ".mov", ".avi", ".mp3", ".pptx", ".xlsx", ".docx")
_DIRECT_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif")
_MIN_WIDTH = 200
_MIN_HEIGHT = 120
_MAX_HTML_BYTES = 512_000


def _is_safe_public_url(url: str) -> bool:
    """Block non-HTTP(S) schemes and private/loopback/link-local addresses (SSRF guard)."""
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    host = parsed.hostname.lower().strip(".")
    if host in {"localhost", "0.0.0.0"} or host.endswith((".local", ".internal", ".localhost")):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_global
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
            if not ip.is_global:
                return False
        except ValueError:
            return False
    return True


def _looks_like_junk_image(url: str) -> bool:
    lower = url.lower()
    if lower.startswith("data:") or ".svg" in lower.split("?")[0]:
        return True
    return any(tok in lower for tok in _SKIP_IMAGE_TOKENS)


class _ImageCandidateParser(HTMLParser):
    """Lightweight HTML parser extracting og:image, twitter:image, and body img candidates."""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.meta_images: list[str] = []
        self.body_images: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs}
        if tag == "meta":
            prop = (attr_map.get("property") or attr_map.get("name") or "").lower()
            content = attr_map.get("content") or ""
            if prop in {"og:image", "og:image:secure_url", "twitter:image", "twitter:image:src"} and content:
                resolved = urljoin(self.base_url, content)
                if resolved.startswith(("http://", "https://")) and not _looks_like_junk_image(resolved):
                    self.meta_images.append(resolved)
        elif tag == "link":
            rel = (attr_map.get("rel") or "").lower()
            href = attr_map.get("href") or ""
            if rel == "image_src" and href:
                resolved = urljoin(self.base_url, href)
                if resolved.startswith(("http://", "https://")) and not _looks_like_junk_image(resolved):
                    self.meta_images.append(resolved)
        elif tag == "img":
            # Skip explicitly tiny images declared via HTML attributes
            for dim_key, min_val in (("width", _MIN_WIDTH), ("height", _MIN_HEIGHT)):
                raw_dim = re.sub(r"[^0-9]", "", attr_map.get(dim_key) or "")
                if raw_dim and int(raw_dim) < min_val // 2:
                    return
            for key in ("src", "data-src", "data-lazy-src", "data-original", "data-url"):
                raw = attr_map.get(key) or ""
                if raw:
                    resolved = urljoin(self.base_url, raw)
                    if resolved.startswith(("http://", "https://")) and not _looks_like_junk_image(resolved):
                        self.body_images.append(resolved)
                    break


def extract_image_urls_from_html(html: str, base_url: str, *, limit: int = 4) -> list[str]:
    """Return deduplicated prioritized image URLs (og/twitter meta first, then body imgs)."""
    parser = _ImageCandidateParser(base_url)
    try:
        parser.feed(html[:_MAX_HTML_BYTES])
    except Exception:
        pass
    seen: set[str] = set()
    ordered: list[str] = []
    for url in [*parser.meta_images, *parser.body_images]:
        if url not in seen:
            seen.add(url)
            ordered.append(url)
        if len(ordered) >= limit:
            break
    return ordered


class WebDocumentImageExtractor:
    """Fetches reference web documents and archives qualifying representative images locally."""

    def __init__(self, downloader: MediaDownloader | None = None, *, timeout: float = 6.0) -> None:
        self.downloader = downloader or MediaDownloader()
        self.timeout = timeout

    @staticmethod
    def _normalize_page_url(page_url: str) -> str:
        """Rewrite desktop Naver Blog URLs to mobile URLs so real HTML/images are accessible."""
        parsed = urlparse(page_url)
        host = (parsed.hostname or "").lower()
        if host == "blog.naver.com" and re.match(r"^/[^/]+/\d+", parsed.path or ""):
            return parsed._replace(netloc="m.blog.naver.com").geturl()
        return page_url

    @staticmethod
    def _upgrade_image_url(img_url: str) -> str:
        """Upgrade low-res Naver blog thumbnail query (?type=w2) to crisp w800."""
        if "pstatic.net" in img_url and "type=w2" in img_url:
            return img_url.replace("type=w2", "type=w800")
        return img_url

    async def extract_and_download(
        self,
        *,
        project_id: str,
        page_url: str,
        max_images: int = 1,
    ) -> list[dict[str, Any]]:
        if not page_url or not _is_safe_public_url(page_url):
            return []

        page_url = self._normalize_page_url(page_url)
        path_lower = urlparse(page_url).path.lower()
        if path_lower.endswith(_BINARY_DOC_EXTS):
            return []

        # Direct image URL
        if path_lower.endswith(_DIRECT_IMAGE_EXTS):
            dl = await self.downloader.download_image(
                project_id=project_id, image_url=page_url, prefix="doc"
            )
            if dl and self._meets_size(dl):
                return [dl]
            return []

        candidate_urls = await self._fetch_candidate_urls(page_url)
        if not candidate_urls:
            return []

        archived: list[dict[str, Any]] = []
        for raw_img_url in candidate_urls:
            img_url = self._upgrade_image_url(raw_img_url)
            if not _is_safe_public_url(img_url):
                continue
            dl = await self.downloader.download_image(
                project_id=project_id,
                image_url=img_url,
                prefix="doc",
            )
            if not dl and img_url != raw_img_url:
                dl = await self.downloader.download_image(
                    project_id=project_id,
                    image_url=raw_img_url,
                    prefix="doc",
                )
            if not dl:
                continue
            if not self._meets_size(dl):
                # Discard tiny icons/badges that slipped past URL filters
                try:
                    lp = dl.get("local_path")
                    if lp:
                        Path(lp).unlink(missing_ok=True)
                except Exception:
                    pass
                continue
            archived.append(dl)
            if len(archived) >= max_images:
                break
        return archived

    @staticmethod
    def _meets_size(dl: dict[str, Any]) -> bool:
        return int(dl.get("width") or 0) >= _MIN_WIDTH and int(dl.get("height") or 0) >= _MIN_HEIGHT

    async def _fetch_candidate_urls(self, page_url: str) -> list[str]:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8",
        }
        try:
            transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0", retries=1)
            async with httpx.AsyncClient(
                transport=transport,
                headers=headers,
                timeout=self.timeout,
                follow_redirects=True,
            ) as client:
                resp = await client.get(page_url)
                if resp.status_code >= 400:
                    return []
                ctype = (resp.headers.get("content-type") or "").lower()
                if "html" not in ctype and "xml" not in ctype:
                    return []
                html = resp.text[:_MAX_HTML_BYTES]
                return extract_image_urls_from_html(html, str(resp.url), limit=4)
        except Exception as exc:
            logger.debug("Web image extraction skipped for %s: %s", page_url, exc)
            return []
