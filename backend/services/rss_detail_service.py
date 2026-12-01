"""MoviePilot-backed RSS site detail lookup and safe detail-page parsing."""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

_DETAIL_TIMEZONE = ZoneInfo("Asia/Shanghai")
_DETAIL_CACHE_TTL = 25 * 60
_RESPONSE_EXCERPT_LIMIT = 500
_TIMESTAMP_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:T|\s+)\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?"
)
_SIZE_RE = re.compile(
    r"(?P<size>\d+(?:[.,]\d+)?\s*(?:B|KB|KiB|MB|MiB|GB|GiB|TB|TiB))",
    re.IGNORECASE,
)
_COUNT_RE = re.compile(r"(?<!\d)(?P<count>\d[\d,]*)(?!\d)")
_DISCOUNT_RE = re.compile(
    r"(?:优惠|折扣|discount|下载系数)[^%]{0,40}?(?P<percent>\d{1,3})\s*%",
    re.IGNORECASE,
)
_BRACKETED_FACTOR_RE = re.compile(
    r"\[\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>%|x)\s*\]",
    re.IGNORECASE,
)
_FACTOR_RE = re.compile(
    r"(?<![\w.])(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>%|x)(?!\w)",
    re.IGNORECASE,
)
_CHALLENGE_MARKERS = (
    "just a moment",
    "enable javascript and cookies",
    "cf-chl-",
    "cloudflare",
    "checking your browser",
)
_LOGIN_MARKERS = ("login.php", "请先登录", "登录后", "用户名", "密码")
_SECRET_TEXT_RE = re.compile(
    r"(?i)(\b(?:cookie|set-cookie|passkey|token|password|apikey|api_key|authorization)\b"
    r"\s*[:=]\s*)([^\s,;&<]+)"
)
_FREE_NODE_SELECTORS = (
    ".free",
    ".freeleech",
    "[class*='free']",
    "[class*='discount']",
)

_detail_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def _unknown_free_info(source: str = "mp_detail") -> dict[str, Any]:
    return {
        "status": "unknown",
        "free_until": None,
        "remaining_seconds": None,
        "discount_percent": None,
        "download_factor": None,
        "source": source,
    }


def _unknown_swarm_info(source: str | None = None) -> dict[str, Any]:
    return {
        "seeders": None,
        "leechers": None,
        "completed": None,
        "source": source,
    }


def _parse_detail_timestamp(value: str, reference: datetime) -> datetime | None:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        tzinfo = reference.tzinfo or _DETAIL_TIMEZONE
        parsed = parsed.replace(tzinfo=tzinfo)
    return parsed


def _detail_reference(now: datetime | None) -> datetime:
    if now is not None:
        return now if now.tzinfo is not None else now.replace(tzinfo=_DETAIL_TIMEZONE)
    return datetime.now(_DETAIL_TIMEZONE)


def _extract_free_until(scope: Any, reference: datetime) -> datetime | None:
    for element in scope.find_all(attrs={"title": True}):
        title = str(element.get("title") or "")
        match = _TIMESTAMP_RE.search(title)
        if match:
            parsed = _parse_detail_timestamp(match.group(0), reference)
            if parsed is not None:
                return parsed
    text = scope.get_text(" ", strip=True)
    match = _TIMESTAMP_RE.search(text)
    return _parse_detail_timestamp(match.group(0), reference) if match else None


def _response_excerpt(value: Any) -> str | None:
    """Return a short, redacted response excerpt for unknown/error diagnostics."""
    text = " ".join(str(value or "").split())
    if not text:
        return None
    text = _SECRET_TEXT_RE.sub(r"\1***", text)
    return text[:_RESPONSE_EXCERPT_LIMIT]


def _extract_download_factor(soup: BeautifulSoup, heading: Any) -> tuple[float | None, int | None]:
    """Extract tracker download coefficients such as ``[50%]`` or ``[2x]``.

    The factor is deliberately read from the release title area only.  This
    avoids interpreting ordinary percentages in descriptions, dates, or
    comments as a download coefficient.
    """
    candidates = list(soup.select(".torrent-detail-title-bar"))
    if heading is not None and heading not in candidates:
        candidates.append(heading)
    for node in candidates:
        text = node.get_text(" ", strip=True)
        match = _BRACKETED_FACTOR_RE.search(text) or _FACTOR_RE.search(text)
        if not match:
            continue
        value = float(match.group("value"))
        unit = match.group("unit").casefold()
        factor = value / 100 if unit == "%" else value
        percent = int(value) if unit == "%" and value.is_integer() else None
        return factor, percent
    return None, None


_SWARM_LABELS = {
    "seeders": {
        "做种",
        "做种数",
        "做种人数",
        "seed",
        "seeds",
        "seeder",
        "seeders",
        "seedercount",
        "seederscount",
    },
    "leechers": {
        "下载",
        "下载数",
        "下载人数",
        "下载者",
        "leech",
        "leeches",
        "leecher",
        "leechers",
        "leechercount",
        "leecherscount",
    },
    "completed": {
        "完成",
        "完成数",
        "完成次数",
        "timescompleted",
        "completed",
        "completions",
    },
}
_SWARM_NODE_SELECTORS = {
    "seeders": ("#seeders", "#seeder-count", "[title='做种']", "[aria-label*='做种']"),
    "leechers": ("#leechers", "#leecher-count", "[title='下载']", "[aria-label*='下载']"),
    "completed": ("#completed", "[title='完成']", "[aria-label*='完成']"),
}


def _normalized_label(value: Any) -> str:
    return re.sub(r"[\s:：_\-/()（）]+", "", str(value or "").casefold())


def _parse_count(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        return int(value) if value >= 0 and value.is_integer() else None
    match = _COUNT_RE.search(str(value or "").replace(" ", ""))
    if not match:
        return None
    return int(match.group("count").replace(",", ""))


def _extract_swarm_info(soup: BeautifulSoup) -> dict[str, Any]:
    result = _unknown_swarm_info("mp_detail")
    for field, selectors in _SWARM_NODE_SELECTORS.items():
        for selector in selectors:
            node = soup.select_one(selector)
            if node is None:
                continue
            count = _parse_count(node.get_text(" ", strip=True))
            if count is not None:
                result[field] = count
                break
    label_map = {
        label: field
        for field, labels in _SWARM_LABELS.items()
        for label in labels
    }
    for row in soup.select("#detailsTable tr, tr"):
        cells = row.find_all(["th", "td"])
        if len(cells) < 2:
            continue
        for index, cell in enumerate(cells[:-1]):
            field = label_map.get(_normalized_label(cell.get_text(" ", strip=True)))
            if field is None:
                continue
            count = _parse_count(cells[index + 1].get_text(" ", strip=True))
            if count is not None and result[field] is None:
                result[field] = count
    if all(result[field] is None for field in ("seeders", "leechers", "completed")):
        result["source"] = None
    return result


def parse_detail_page(html: str, now: datetime | None = None) -> dict[str, Any]:
    """Parse safe, normalized metadata from a tracker detail page."""
    document = str(html or "")
    soup = BeautifulSoup(document, "html.parser")
    page_text = soup.get_text(" ", strip=True)
    folded_text = page_text.casefold()
    title_text = (soup.title.get_text(" ", strip=True) if soup.title else "").casefold()
    if any(marker in folded_text or marker in title_text for marker in _CHALLENGE_MARKERS):
        return {
            "recognized": False,
            "free_info": _unknown_free_info(),
            "swarm_info": _unknown_swarm_info(),
            "size_text": None,
            "detail_reason": "login_or_challenge",
        }

    reference = _detail_reference(now)
    heading = soup.find("h1", id="top") or soup.find("h1")
    detail_page_detected = bool(
        heading
        or "种子详情" in title_text
        or "torrent detail" in title_text
    )
    scope = heading or soup
    scope_text = scope.get_text(" ", strip=True)
    lower_scope_text = scope_text.casefold()
    download_factor, factor_percent = _extract_download_factor(soup, heading)
    free_nodes = []
    for selector in _FREE_NODE_SELECTORS:
        for node in soup.select(selector):
            if node not in free_nodes:
                free_nodes.append(node)
    free_marker = any(
        re.search(r"(?:免费|free\s*leech|100\s*%\s*free)", node.get_text(" ", strip=True), re.I)
        for node in free_nodes
    )
    marker_text = " ".join(node.get_text(" ", strip=True) for node in free_nodes)
    negative_marker = bool(
        re.search(
            r"(?:非免费|不免费|付费|\bnot\s+free\b|\bpaid\b)",
            f"{lower_scope_text} {marker_text.casefold()}",
        )
    )
    free_until = _extract_free_until(scope, reference) if free_marker else None
    if free_marker and free_until is None and free_nodes:
        free_until = _extract_free_until(free_nodes[0].parent or soup, reference)

    if free_marker and negative_marker:
        status = "unknown"
        detail_reason = "free_marker_conflict"
    elif free_marker:
        status = "free"
        detail_reason = None
    elif negative_marker:
        status = "not_free"
        detail_reason = "not_free_marker"
    elif download_factor is not None:
        status = "not_free"
        detail_reason = "download_factor"
    elif detail_page_detected:
        # 已确认是登录后的详情页，但没有任何促销标签时，站点默认按普通 1x 处理。
        # 登录页/挑战页在上面已经提前返回 unknown，不会落入这里。
        status = "not_free"
        download_factor = 1.0
        detail_reason = "default_download_factor"
    else:
        status = "unknown"
        detail_reason = "free_marker_missing"

    if free_until is not None:
        remaining = int((free_until - reference).total_seconds())
        remaining_seconds = max(0, remaining)
        if remaining <= 0:
            status = "not_free"
            detail_reason = "free_expired"
    else:
        remaining_seconds = None

    discount_match = _DISCOUNT_RE.search(scope_text) or _DISCOUNT_RE.search(page_text)
    discount_percent = int(discount_match.group("percent")) if discount_match else None
    if discount_percent is None and factor_percent is not None:
        discount_percent = factor_percent
    if discount_percent is None and detail_reason == "default_download_factor":
        discount_percent = 0
    if discount_percent is not None and not 0 <= discount_percent <= 100:
        discount_percent = None
    if free_marker and discount_percent is None:
        discount_percent = 100

    size_text = None
    size_match = re.search(r"(?:大小|size)\s*[:：]\s*" + _SIZE_RE.pattern, page_text, re.IGNORECASE)
    if size_match:
        size_text = size_match.group("size").replace(",", "").strip()
    swarm_info = _extract_swarm_info(soup)

    return {
        "recognized": bool(heading or free_marker or size_text or download_factor is not None),
        "free_info": {
            "status": status,
            "free_until": free_until.isoformat() if free_until else None,
            "remaining_seconds": remaining_seconds,
            "discount_percent": discount_percent,
            "download_factor": download_factor,
            "source": "mp_detail",
        },
        "swarm_info": swarm_info,
        "size_text": size_text,
        "detail_reason": (
            detail_reason
            if detail_reason != "free_marker_missing" or heading or free_marker or size_text
            else "detail_page_unavailable"
        ),
    }


def _detail_fetch(
    *,
    status: str,
    reason: str | None = None,
    http_status: int | None = None,
    site_id: Any = None,
    response_text: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {"status": status}
    if reason:
        result["reason"] = reason
        result["error"] = (
            reason if reason.startswith("detail_") else f"detail_{reason}"
        )
    if http_status is not None:
        result["http_status"] = http_status
    if site_id is not None:
        result["site_id"] = site_id
    if status != "ok":
        excerpt = _response_excerpt(response_text)
        if excerpt:
            result["response_excerpt"] = excerpt
    return result


def _is_login_or_challenge(response: requests.Response) -> bool:
    final_url = str(response.url or "").casefold()
    body = response.text[:8192].casefold()
    return any(marker in final_url or marker in body for marker in (*_LOGIN_MARKERS, *_CHALLENGE_MARKERS))


def _cached(url: str) -> dict[str, Any] | None:
    cached = _detail_cache.get(url)
    if not cached:
        return None
    cached_at, value = cached
    if time.monotonic() - cached_at >= _DETAIL_CACHE_TTL:
        _detail_cache.pop(url, None)
        return None
    return dict(value)


def _cache(url: str, value: dict[str, Any]) -> dict[str, Any]:
    detail_fetch = value.get("detail_fetch")
    if isinstance(detail_fetch, dict) and detail_fetch.get("status") == "failed":
        # 认证、网络和 HTTP 失败是可恢复的，不能把暂时失败缓存 25 分钟。
        _detail_cache.pop(url, None)
        return dict(value)
    _detail_cache[url] = (time.monotonic(), dict(value))
    return dict(value)


def clear_detail_cache() -> None:
    """Clear detail cache for tests and explicit operational refreshes."""
    _detail_cache.clear()


def fetch_detail_metadata(detail_url: str, force: bool = False) -> dict[str, Any]:
    """Fetch a tracker detail page with MoviePilot-managed site credentials."""
    from services.mp_service import (
        get_mp_site_credentials,
        invalidate_mp_site_cookie,
    )

    url = str(detail_url or "").strip()
    if not url or urlsplit(url).scheme not in {"http", "https"}:
        return {
            "recognized": False,
            "free_info": _unknown_free_info(),
            "swarm_info": _unknown_swarm_info(),
            "size_text": None,
            "detail_fetch": _detail_fetch(
                status="skipped", reason="invalid_detail_url"
            ),
        }
    cached = None if force else _cached(url)
    if cached is not None:
        return cached

    credentials = get_mp_site_credentials(url)
    if not credentials:
        return _cache(
            url,
            {
                "recognized": False,
                "free_info": _unknown_free_info(),
                "swarm_info": _unknown_swarm_info(),
                "size_text": None,
                "detail_fetch": _detail_fetch(
                    status="failed", reason="mp_site_credentials_missing"
                ),
            },
        )

    last_response: requests.Response | None = None
    for attempt in range(2):
        try:
            response = requests.get(
                url,
                headers={
                    "User-Agent": credentials.get("ua") or "Mozilla/5.0",
                    "Cookie": credentials["cookie"],
                },
                timeout=(5, 20),
                allow_redirects=True,
            )
            last_response = response
            if response.status_code in {401, 403} and attempt == 0:
                invalidate_mp_site_cookie(url, f"http_{response.status_code}")
                credentials = get_mp_site_credentials(url, force_refresh=True) or credentials
                continue
            if not 200 <= response.status_code < 300:
                return _cache(
                    url,
                    {
                        "recognized": False,
                        "free_info": _unknown_free_info(),
                        "swarm_info": _unknown_swarm_info(),
                        "size_text": None,
                        "detail_fetch": _detail_fetch(
                            status="failed",
                            reason="detail_http_error",
                            http_status=response.status_code,
                            response_text=response.text,
                        ),
                    },
                )
            if _is_login_or_challenge(response):
                if attempt == 0:
                    invalidate_mp_site_cookie(url, "login_or_challenge")
                    refreshed = get_mp_site_credentials(url, force_refresh=True)
                    if refreshed:
                        credentials = refreshed
                        continue
                return _cache(
                    url,
                    {
                        "recognized": False,
                        "free_info": _unknown_free_info(),
                        "swarm_info": _unknown_swarm_info(),
                        "size_text": None,
                        "detail_fetch": _detail_fetch(
                            status="failed",
                            reason="login_or_challenge",
                            http_status=response.status_code,
                            response_text=response.text,
                        ),
                    },
                )
            parsed = parse_detail_page(response.text)
            free_status = parsed["free_info"].get("status")
            detail_status = "ok" if free_status in {"free", "not_free"} else "unknown"
            parsed["detail_fetch"] = {
                **_detail_fetch(
                    status=detail_status,
                    reason=parsed.get("detail_reason"),
                    http_status=response.status_code,
                    site_id=credentials.get("site_id"),
                    response_text=response.text,
                ),
                "checked_at": datetime.now(timezone.utc).isoformat(),
            }
            return _cache(url, parsed)
        except requests.RequestException:
            if attempt == 1:
                break

    return _cache(
        url,
        {
            "recognized": False,
            "free_info": _unknown_free_info(),
            "swarm_info": _unknown_swarm_info(),
            "size_text": None,
            "detail_fetch": _detail_fetch(
                status="failed",
                reason="detail_request_error",
                http_status=last_response.status_code if last_response else None,
                response_text=last_response.text if last_response else None,
            ),
        },
    )
