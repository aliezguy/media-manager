"""RSS/Atom fetching and idempotent item persistence."""
from __future__ import annotations

import calendar
import hashlib
import json
import logging
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Lock
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
import requests
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from database import SessionLocal
from models import RssFeed, RssItem
from services.mp_service import recognize_torrent_with_mp
from services.rss_detail_service import fetch_detail_metadata
from services.qb_service import add_torrent
from services.rss_filter_service import (
    evaluate_item,
    has_configured_rules,
    normalize_filter_rules,
)
from services.rss_release_service import parse_release_info


_ERROR_LIMIT = 4096
_SENSITIVE_KEY = r"(?:passkey|token|password|api[-_]?key)"
_QUERY_SECRET_RE = re.compile(rf"(?i)({_SENSITIVE_KEY})(\s*=\s*)([^&\s]+)")
_JSON_SECRET_RE = re.compile(
    rf'''(?i)(["']{_SENSITIVE_KEY}["']\s*:\s*["'])(.*?)(["'])'''
)
_AUTH_SECRET_RE = re.compile(
    r"(?i)\b(access_token|authorization)\b(\s*[:=]\s*)((?:Bearer\s+)?)([^\s,;&]+)"
)
_STANDALONE_BEARER_RE = re.compile(
    r"(?m)(^|[:=]\s*)(?i:Bearer)(\s+)"
    r"(?=[^\s,;&]*[0-9._~+/=-])([^\s,;&]+)(?=\s*$|[,;&])"
)
logger = logging.getLogger(__name__)


class FeedPollInProgress(RuntimeError):
    """A feed already has an active manual or scheduled poll."""


_feed_poll_locks: dict[int, Lock] = {}
_feed_poll_locks_guard = Lock()


@contextmanager
def feed_poll_guard(feed_id: int):
    """Serialize RSS polls per feed within the current backend process."""
    with _feed_poll_locks_guard:
        lock = _feed_poll_locks.setdefault(int(feed_id), Lock())
    if not lock.acquire(blocking=False):
        raise FeedPollInProgress(f"RSS feed {feed_id} poll is already running")
    try:
        yield
    finally:
        lock.release()


_FREE_STATUS_FIELDS = (
    "freeleech",
    "free",
    "discount",
    "download_factor",
)
_FREE_EXPIRY_FIELDS = ("free_until", "expires", "expiration", "promotion_end")
_FREE_TEXT_FIELDS = ("description", "summary", "title", "tags", "category")
_SIZE_FIELDS = ("size", "filesize", "file_size", "content_length", "length", "bytes")
_SWARM_FIELD_ALIASES = {
    "seeders": ("seeders", "seeder", "seeds", "seed_count", "seeders_count", "num_seeders"),
    "leechers": ("leechers", "leecher", "leech", "leechers_count", "num_leechers"),
    "completed": ("completed", "completions", "times_completed", "timescomplete", "complete_count"),
}
_FREE_KEYS = {"free", "freeleech", "免费", "100%free", "100%freeleech"}
_NOT_FREE_KEYS = {
    "false",
    "no",
    "off",
    "0",
    "0%",
    "paid",
    "notfree",
    "not free",
    "非免费",
    "付费",
}


@dataclass
class FetchResult:
    entries: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)


def redact_url(value: str) -> str:
    """Mask known credentials in URLs and JSON-like diagnostic text."""
    text = str(value or "")
    text = _QUERY_SECRET_RE.sub(lambda match: f"{match.group(1)}{match.group(2)}***", text)
    text = _JSON_SECRET_RE.sub(
        lambda match: f"{match.group(1)}***{match.group(3)}", text
    )
    text = _AUTH_SECRET_RE.sub(r"\1\2\3***", text)
    return _STANDALONE_BEARER_RE.sub(r"\1Bearer\2***", text)


def _usable_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate:
        return None
    try:
        scheme = urlsplit(candidate).scheme.lower()
    except ValueError:
        return None
    return candidate if scheme in {"magnet", "http", "https"} else None


def _entry_links(entry: Any) -> list[tuple[str, str]]:
    links: list[tuple[str, str]] = []
    for link in entry.get("links", []) or []:
        if not hasattr(link, "get"):
            continue
        href = _usable_url(link.get("href") or link.get("url"))
        if href:
            links.append((str(link.get("rel") or "alternate").lower(), href))
    direct = _usable_url(entry.get("link"))
    if direct and all(href != direct for _, href in links):
        links.append(("alternate", direct))
    return links


def normalize_download_url(entry: Any) -> str | None:
    """Choose a qB-usable URL in magnet, torrent enclosure, link order."""
    links = _entry_links(entry)
    enclosures: list[str] = []
    for enclosure in entry.get("enclosures", []) or []:
        if not hasattr(enclosure, "get"):
            continue
        url = _usable_url(enclosure.get("href") or enclosure.get("url"))
        if url:
            enclosures.append(url)

    candidates = [href for _, href in links] + enclosures
    for candidate in candidates:
        if urlsplit(candidate).scheme.lower() == "magnet":
            return candidate
    for candidate in enclosures + [href for rel, href in links if rel == "enclosure"]:
        if urlsplit(candidate).path.lower().endswith(".torrent"):
            return candidate
    for rel, candidate in links:
        if rel != "enclosure":
            return candidate
    return links[0][1] if links else None


def _normalize_fingerprint_url(value: str | None) -> str:
    if not value:
        return ""
    parsed = urlsplit(value.strip())
    if parsed.scheme.lower() == "magnet":
        query = urlencode(sorted(parse_qsl(parsed.query, keep_blank_values=True)))
        return urlunsplit(("magnet", "", parsed.path, query, ""))
    query = urlencode(sorted(parse_qsl(parsed.query, keep_blank_values=True)))
    hostname = (parsed.hostname or "").lower()
    if parsed.port:
        hostname = f"{hostname}:{parsed.port}"
    return urlunsplit((parsed.scheme.lower(), hostname, parsed.path, query, ""))


def build_fingerprint(
    guid: str | None,
    download_url: str | None,
    title: str | None,
    published_at: datetime | None,
) -> str:
    """Build a stable SHA-256 identity, preferring an explicit feed GUID."""
    normalized_guid = str(guid or "").strip()
    if normalized_guid:
        source = f"guid\n{normalized_guid}"
    else:
        normalized_title = " ".join(str(title or "").split()).casefold()
        published = published_at.isoformat() if published_at else ""
        source = "\n".join(
            ("fallback", _normalize_fingerprint_url(download_url), normalized_title, published)
        )
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def _published_at(entry: Any) -> datetime | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    try:
        return datetime.fromtimestamp(calendar.timegm(parsed), timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError, OverflowError):
        return None


def _normalized_key(value: Any) -> str:
    return re.sub(r"[_\-\s]", "", str(value or "").casefold())


def _entry_values(entry: Any) -> dict[str, Any]:
    if not hasattr(entry, "items"):
        return {}
    return {_normalized_key(key): value for key, value in entry.items()}


def _as_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _parse_free_until(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return _as_aware(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        parsed = None
        for format_text in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                parsed = datetime.strptime(text, format_text)
                break
            except ValueError:
                continue
        if parsed is None:
            return None
    return _as_aware(parsed)


def _free_until_from_text(value: Any) -> datetime | None:
    text = " ".join(_text_values(value))
    match = re.search(
        r"\b\d{4}-\d{2}-\d{2}(?:T|\s+)\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?",
        text,
    )
    return _parse_free_until(match.group(0)) if match else None


def _text_values(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        result: list[str] = []
        for item in value:
            result.extend(_text_values(item))
        return result
    if hasattr(value, "get"):
        result = []
        for key in ("term", "name", "label", "value"):
            if value.get(key) is not None:
                result.extend(_text_values(value.get(key)))
        return result
    return [str(value)]


_SIZE_TEXT_RE = re.compile(
    r"(?i)(?<![\w.])(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>b|kb|kib|mb|mib|gb|gib|tb|tib)(?!\w)"
)
_SIZE_MULTIPLIERS = {
    "b": 1,
    "kb": 1000,
    "mb": 1000**2,
    "gb": 1000**3,
    "tb": 1000**4,
    "kib": 1024,
    "mib": 1024**2,
    "gib": 1024**3,
    "tib": 1024**4,
}


def _parse_size_bytes(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if value >= 0 else None
    if not isinstance(value, str):
        return None
    text = value.strip().replace(",", "")
    if not text:
        return None
    if text.isdigit():
        return int(text)
    match = _SIZE_TEXT_RE.fullmatch(text)
    if not match:
        return None
    return int(float(match.group("value")) * _SIZE_MULTIPLIERS[match.group("unit").casefold()])


def _parse_count(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        return int(value) if value >= 0 and value.is_integer() else None
    text = str(value or "").strip().replace(",", "")
    return int(text) if text.isdigit() else None


def extract_swarm_info(entry: Any) -> dict[str, Any]:
    """Extract optional seeder/leecher/completion counts advertised by RSS."""
    values = _entry_values(entry)
    result = {"seeders": None, "leechers": None, "completed": None, "source": None}
    for field, aliases in _SWARM_FIELD_ALIASES.items():
        for alias in aliases:
            value = values.get(_normalized_key(alias))
            count = _parse_count(value)
            if count is not None:
                result[field] = count
                result["source"] = "rss"
                break
    return result


def _video_size(entry: Any) -> tuple[int | None, str | None]:
    """Extract an advertised video size without inferring it from resolution."""
    enclosures = entry.get("enclosures", []) or []
    for enclosure in enclosures:
        if not hasattr(enclosure, "get"):
            continue
        for field in _SIZE_FIELDS:
            value = enclosure.get(field)
            size_bytes = _parse_size_bytes(value)
            if size_bytes is not None:
                text = str(value).strip() if isinstance(value, str) and _SIZE_TEXT_RE.fullmatch(value.strip()) else None
                return size_bytes, text

    values = _entry_values(entry)
    for field in _SIZE_FIELDS:
        key = _normalized_key(field)
        value = values.get(key)
        size_bytes = _parse_size_bytes(value)
        if size_bytes is not None:
            text = str(value).strip() if isinstance(value, str) and _SIZE_TEXT_RE.fullmatch(value.strip()) else None
            return size_bytes, text

    for field in ("description", "summary", "title"):
        for text in _text_values(values.get(_normalized_key(field))):
            match = _SIZE_TEXT_RE.search(text)
            if match:
                return (
                    _parse_size_bytes(match.group(0)),
                    match.group(0).strip(),
                )
    return None, None


def _free_text_signal(value: Any) -> str | None:
    parts = [text.strip() for text in _text_values(value) if text.strip()]
    if not parts:
        return None
    positive = False
    negative = False
    for text in parts:
        folded = text.casefold()
        negative_patterns = (
            r"\b(?:not|non)[\s_-]*free(?:[\s_-]*leech)?\b",
            r"\bfree[\s_-]*leech\s*[:=]\s*(?:false|no|0)\b",
            r"(?:非|不|不是)\s*(?:免费|free[\s_-]*leech)",
            r"免费(?:状态)?\s*(?:是|为|[:=：])?\s*(?:否|false|no|0)",
            r"\bpaid\b",
        )
        negative_match = any(
            re.search(pattern, folded)
            for pattern in negative_patterns
        )
        negative = negative or negative_match or "非免费" in text or "付费" in text

        # Remove a negated marker before checking positive markers. This keeps
        # ``freeleech=false`` from matching the bare ``freeleech`` pattern,
        # while still treating contradictory text as unknown.
        positive_text = folded
        for pattern in negative_patterns:
            positive_text = re.sub(pattern, " ", positive_text)
        positive = positive or (
            "免费" in positive_text
            or re.search(r"\bfree\s*[-_ ]?leech\b", positive_text) is not None
            or re.search(r"\b100\s*%\s*free\b", positive_text) is not None
            or re.search(r"\bfree\s+(?:until|through)\b", positive_text) is not None
            or positive_text.strip() == "free"
        )
    if positive and negative:
        return "unknown"
    if positive:
        return "free"
    if negative:
        return "not_free"
    return None


def _structured_free_signal(value: Any, field: str) -> tuple[str, int | None] | None:
    if isinstance(value, bool):
        return ("free" if value else "not_free", 100 if value else 0)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value == 100:
            return "free", 100
        if value == 0:
            return "not_free", 0
        if field == "discount":
            return "not_free", int(value) if 0 <= value <= 100 else None
        return None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    folded = text.casefold()
    compact = re.sub(r"[\s_-]+", "", folded)
    if compact in _FREE_KEYS or compact in {"true", "yes", "on", "1", "100", "100%"}:
        return "free", 100
    if compact in _NOT_FREE_KEYS:
        return "not_free", 0
    try:
        numeric = float(compact.rstrip("%"))
    except ValueError:
        return None
    if numeric == 100:
        return "free", 100
    if numeric == 0:
        return "not_free", 0
    if field == "discount" and 0 < numeric < 100:
        return "not_free", int(numeric)
    return None


def _download_factor_signal(value: Any) -> tuple[float, int | None] | None:
    """Normalize tracker coefficients such as ``50%``, ``1x`` and ``2X``."""
    if isinstance(value, bool) or value is None:
        return None
    text = str(value).strip()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(%|x)?", text, re.IGNORECASE)
    if not match:
        return None
    number = float(match.group(1))
    unit = (match.group(2) or "").casefold()
    if unit == "%" or (not unit and number > 1):
        factor = number / 100
        percent = int(number) if number.is_integer() else None
    else:
        factor = number
        percent = None
    return factor, percent


def extract_free_info(entry: Any, now: datetime | None = None) -> dict[str, Any]:
    """Extract explicit freeleech metadata without guessing missing signals."""
    values = _entry_values(entry)
    status_signals: list[tuple[str, str, int | None]] = []
    download_factor = None
    for field in _FREE_STATUS_FIELDS:
        key = _normalized_key(field)
        if key not in values:
            continue
        if key == "downloadfactor":
            factor_signal = _download_factor_signal(values[key])
            if factor_signal is not None:
                download_factor, factor_percent = factor_signal
                status_signals.append(("not_free", "field", factor_percent))
            continue
        signal = _structured_free_signal(values[key], key)
        if signal:
            status_signals.append((signal[0], "field", signal[1]))

    for field in _FREE_TEXT_FIELDS:
        key = _normalized_key(field)
        if key not in values:
            continue
        signal = _free_text_signal(values[key])
        if signal:
            source = {
                "summary": "description",
                "tags": "tag",
                "category": "tag",
            }.get(key, field)
            status_signals.append(
                (signal, source, 100 if signal == "free" else None)
            )

    statuses = {signal[0] for signal in status_signals}
    if len(statuses) == 1 and "unknown" not in statuses:
        status = statuses.pop()
    elif statuses:
        status = "unknown"
    else:
        status = "unknown"

    free_until = None
    for field in _FREE_EXPIRY_FIELDS:
        key = _normalized_key(field)
        if key in values:
            free_until = _parse_free_until(values[key])
            if free_until is not None:
                break
    if free_until is None:
        for field in _FREE_TEXT_FIELDS:
            key = _normalized_key(field)
            if key not in values or _free_text_signal(values[key]) != "free":
                continue
            free_until = _free_until_from_text(values[key])
            if free_until is not None:
                break
    free_until_text = free_until.isoformat() if free_until else None
    remaining_seconds = None
    if free_until is not None:
        reference = _as_aware(now or datetime.now(timezone.utc))
        remaining = (free_until - reference).total_seconds()
        remaining_seconds = max(0, int(remaining))
        if remaining <= 0:
            status = "not_free"
        elif status == "unknown":
            status = "free"

    source = status_signals[0][1] if status_signals else ("field" if free_until else None)
    discount_percent = None
    for signal_status, _signal_source, discount in status_signals:
        if discount is not None:
            discount_percent = discount
            break
    return {
        "status": status,
        "free_until": free_until_text,
        "remaining_seconds": remaining_seconds,
        "discount_percent": discount_percent,
        "download_factor": download_factor,
        "source": source,
    }


def free_info_for_item(item: Any, now: datetime | None = None) -> dict[str, Any]:
    """Return safe, current freeleech metadata for a persisted RSS item."""
    raw_data = (
        item.get("raw_data")
        if isinstance(item, dict)
        else getattr(item, "raw_data", None)
    )
    stored = raw_data.get("free_info") if isinstance(raw_data, dict) else None
    if not isinstance(stored, dict):
        return {
            "status": "unknown",
            "free_until": None,
            "remaining_seconds": None,
            "discount_percent": None,
            "download_factor": None,
            "source": None,
        }

    status = stored.get("status")
    if status not in {"free", "not_free", "unknown"}:
        status = "unknown"
    free_until = stored.get("free_until")
    parsed_until = _parse_free_until(free_until)
    free_until_text = parsed_until.isoformat() if parsed_until else None
    remaining_seconds = None
    if parsed_until is not None:
        reference = _as_aware(now or datetime.now(timezone.utc))
        remaining = (parsed_until - reference).total_seconds()
        remaining_seconds = max(0, int(remaining))
        if remaining <= 0 and status in {"free", "unknown"}:
            status = "not_free"
        elif remaining > 0 and status == "unknown":
            status = "free"

    return {
        "status": status,
        "free_until": free_until_text,
        "remaining_seconds": remaining_seconds,
        "discount_percent": (
            int(stored["discount_percent"])
            if isinstance(stored.get("discount_percent"), (int, float))
            and not isinstance(stored.get("discount_percent"), bool)
            and 0 <= stored["discount_percent"] <= 100
            and float(stored["discount_percent"]).is_integer()
            else None
        ),
        "download_factor": (
            float(stored["download_factor"])
            if isinstance(stored.get("download_factor"), (int, float))
            and not isinstance(stored.get("download_factor"), bool)
            and stored["download_factor"] >= 0
            else None
        ),
        "source": (
            stored["source"]
            if stored.get("source") in {
                "field",
                "description",
                "tag",
                "title",
                "mp_detail",
            }
            else None
        ),
    }


def cleanup_non_free_items(db: Session, feed_id: int | None = None) -> dict[str, int]:
    """Delete only non-free RSS records that are not part of a download."""
    query = db.query(RssItem)
    if feed_id is not None:
        query = query.filter(RssItem.feed_id == feed_id)

    deleted = 0
    skipped = 0
    for item in query.all():
        if item.qb_hash or item.status in {"SUBMITTING", "SUBMITTED"}:
            skipped += 1
            continue
        if free_info_for_item(item)["status"] != "not_free":
            skipped += 1
            continue
        db.delete(item)
        deleted += 1
    db.commit()
    logger.info(
        "RSS non-free cleanup | feed_id=%s deleted=%s skipped=%s",
        feed_id,
        deleted,
        skipped,
    )
    return {"deleted": deleted, "skipped": skipped}


def video_size_for_item(item: Any) -> dict[str, Any]:
    """Return advertised RSS size metadata, if the feed provided it."""
    raw_data = (
        item.get("raw_data")
        if isinstance(item, dict)
        else getattr(item, "raw_data", None)
    )
    if not isinstance(raw_data, dict):
        return {"bytes": None, "text": None}
    size_bytes = _parse_size_bytes(raw_data.get("size_bytes"))
    size_text = raw_data.get("size_text")
    return {
        "bytes": size_bytes,
        "text": str(size_text).strip() if isinstance(size_text, str) and size_text.strip() else None,
    }


def swarm_info_for_item(item: Any) -> dict[str, Any]:
    """Return safe tracker swarm counts stored on an RSS item."""
    raw_data = (
        item.get("raw_data")
        if isinstance(item, dict)
        else getattr(item, "raw_data", None)
    )
    stored = raw_data.get("swarm_info") if isinstance(raw_data, dict) else None
    result = {"seeders": None, "leechers": None, "completed": None, "source": None}
    if not isinstance(stored, dict):
        return result
    for field in ("seeders", "leechers", "completed"):
        value = _parse_count(stored.get(field))
        if value is not None:
            result[field] = value
    if stored.get("source") in {"rss", "mp_detail", "qb"}:
        result["source"] = stored["source"]
    return result


def release_info_for_item(item: Any) -> dict[str, Any]:
    """Return parsed release/version tags, including for legacy RSS rows."""
    raw_data = (
        item.get("raw_data")
        if isinstance(item, dict)
        else getattr(item, "raw_data", None)
    )
    title = item.get("title") if isinstance(item, dict) else getattr(item, "title", None)
    stored = raw_data.get("release_info") if isinstance(raw_data, dict) else None
    return stored if isinstance(stored, dict) else parse_release_info(title)


def _raw_entry(entry: Any) -> dict[str, Any]:
    enclosures = []
    for enclosure in entry.get("enclosures", []) or []:
        if hasattr(enclosure, "get"):
            enclosures.append(
                {
                    "url": enclosure.get("href") or enclosure.get("url"),
                    "type": enclosure.get("type"),
                    "length": enclosure.get("length"),
                }
            )
    size_bytes, size_text = _video_size(entry)
    raw_data = {
        "guid": entry.get("id") or entry.get("guid"),
        "title": entry.get("title"),
        "published": entry.get("published") or entry.get("updated"),
        "link": entry.get("link"),
        "enclosures": enclosures,
        "size_bytes": size_bytes,
        "size_text": size_text,
        "release_info": parse_release_info(entry.get("title")),
        "swarm_info": extract_swarm_info(entry),
    }
    source_values = _entry_values(entry)
    for field in (
        "description",
        "summary",
        "tags",
        "category",
        *_FREE_STATUS_FIELDS,
        *_FREE_EXPIRY_FIELDS,
    ):
        key = _normalized_key(field)
        if key in source_values:
            raw_data[field] = source_values[key]
    raw_data["free_info"] = extract_free_info(entry)
    return raw_data


def _merge_detail_result(raw_data: dict[str, Any], detail: dict[str, Any]) -> None:
    detail_free_info = detail.get("free_info")
    if isinstance(detail_free_info, dict):
        raw_data["free_info"] = detail_free_info
    detail_swarm_info = detail.get("swarm_info")
    if isinstance(detail_swarm_info, dict):
        current_swarm_info = raw_data.get("swarm_info")
        if not isinstance(current_swarm_info, dict):
            current_swarm_info = extract_swarm_info({})
        merged_swarm_info = dict(current_swarm_info)
        for field in ("seeders", "leechers", "completed"):
            if _parse_count(detail_swarm_info.get(field)) is not None:
                merged_swarm_info[field] = _parse_count(detail_swarm_info[field])
        if any(merged_swarm_info[field] is not None for field in ("seeders", "leechers", "completed")):
            merged_swarm_info["source"] = detail_swarm_info.get("source") or merged_swarm_info.get("source")
        raw_data["swarm_info"] = merged_swarm_info
    size_text = detail.get("size_text")
    if (
        raw_data.get("size_bytes") is None
        and not raw_data.get("size_text")
        and isinstance(size_text, str)
    ):
        raw_data["size_bytes"] = _parse_size_bytes(size_text)
        raw_data["size_text"] = size_text
    detail_fetch = detail.get("detail_fetch")
    if isinstance(detail_fetch, dict):
        raw_data["detail_fetch"] = detail_fetch


def enrich_entries_with_detail(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fill unknown RSS metadata from a cached MoviePilot-authenticated detail page."""
    for entry in entries:
        raw_data = entry.get("raw_data")
        if not isinstance(raw_data, dict):
            continue
        free_info = raw_data.get("free_info")
        if not isinstance(free_info, dict):
            continue
        current_info = free_info_for_item({"raw_data": raw_data})
        current_swarm_info = swarm_info_for_item({"raw_data": raw_data})
        has_swarm_info = any(
            current_swarm_info[field] is not None
            for field in ("seeders", "leechers", "completed")
        )
        if current_info["status"] != "unknown" and has_swarm_info:
            continue
        detail_url = raw_data.get("link")
        if not isinstance(detail_url, str) or not detail_url.strip():
            continue
        try:
            detail = fetch_detail_metadata(detail_url)
        except Exception as exc:
            logger.warning(
                "RSS detail enrichment failed | detail_host=%s error=%s",
                urlsplit(detail_url).hostname or "unknown",
                _safe_error(exc),
            )
            continue
        _merge_detail_result(raw_data, detail)
    return entries


def enrich_item_with_detail(db: Session, item: RssItem, force: bool = False) -> bool:
    """Enrich and commit one persisted item so partial progress survives interruptions."""
    raw_data = dict(item.raw_data) if isinstance(item.raw_data, dict) else {}
    free_info = raw_data.get("free_info")
    detail_url = raw_data.get("link")
    if not isinstance(free_info, dict):
        free_info = extract_free_info({})
        raw_data["free_info"] = free_info
    current_swarm_info = swarm_info_for_item({"raw_data": raw_data})
    has_swarm_info = any(
        current_swarm_info[field] is not None
        for field in ("seeders", "leechers", "completed")
    )
    if (
        not force
        and free_info_for_item({"raw_data": raw_data})["status"] != "unknown"
        and has_swarm_info
    ):
        return False
    if not isinstance(detail_url, str) or not detail_url.strip():
        raw_data["detail_fetch"] = {
            "status": "skipped",
            "reason": "missing_detail_url",
            "error": "detail_missing_detail_url",
        }
        item.raw_data = raw_data
        item.updated_at = datetime.now()
        db.commit()
        db.refresh(item)
        logger.info(
            "RSS detail enrichment | feed_id=%s item_id=%s status=skipped reason=missing_detail_url",
            item.feed_id,
            item.id,
        )
        return True
    try:
        detail = fetch_detail_metadata(detail_url, force=True) if force else fetch_detail_metadata(detail_url)
        _merge_detail_result(raw_data, detail)
    except Exception as exc:
        logger.warning(
            "RSS detail enrichment failed | feed_id=%s item_id=%s detail_host=%s error=%s",
            item.feed_id,
            item.id,
            urlsplit(detail_url).hostname or "unknown",
            _safe_error(exc),
        )
        raw_data["detail_fetch"] = {
            "status": "failed",
            "reason": "detail_enrichment_exception",
            "error": "detail_enrichment_exception",
        }
    item.raw_data = raw_data
    item.updated_at = datetime.now()
    db.commit()
    db.refresh(item)
    detail_fetch = raw_data.get("detail_fetch")
    logger.info(
        "RSS detail enrichment | feed_id=%s item_id=%s status=%s free_status=%s download_factor=%s seeders=%s leechers=%s completed=%s http=%s reason=%s response_excerpt=%s",
        item.feed_id,
        item.id,
        detail_fetch.get("status") if isinstance(detail_fetch, dict) else "unknown",
        (raw_data.get("free_info") or {}).get("status") if isinstance(raw_data.get("free_info"), dict) else "unknown",
        (raw_data.get("free_info") or {}).get("download_factor") if isinstance(raw_data.get("free_info"), dict) else None,
        (raw_data.get("swarm_info") or {}).get("seeders") if isinstance(raw_data.get("swarm_info"), dict) else None,
        (raw_data.get("swarm_info") or {}).get("leechers") if isinstance(raw_data.get("swarm_info"), dict) else None,
        (raw_data.get("swarm_info") or {}).get("completed") if isinstance(raw_data.get("swarm_info"), dict) else None,
        detail_fetch.get("http_status") if isinstance(detail_fetch, dict) else None,
        detail_fetch.get("reason") if isinstance(detail_fetch, dict) else None,
        detail_fetch.get("response_excerpt") if isinstance(detail_fetch, dict) else None,
    )
    return True


def parse_feed_document(content: bytes) -> list[dict[str, Any]]:
    """Parse RSS or Atom bytes into a common entry representation."""
    parsed = feedparser.parse(content)
    if parsed.bozo and not parsed.entries:
        raise ValueError(f"RSS parse error: {redact_url(str(parsed.bozo_exception))}")

    result: list[dict[str, Any]] = []
    for entry in parsed.entries:
        title = " ".join(str(entry.get("title") or "").split()) or None
        download_url = normalize_download_url(entry)
        item = {
            "guid": str(entry.get("id") or entry.get("guid") or "").strip() or None,
            "title": title,
            "published_at": _published_at(entry),
            "download_url": download_url,
            "raw_data": _raw_entry(entry),
        }
        if not title:
            item["skip_reason"] = redact_url(
                f"missing title for {download_url or item['guid'] or 'unknown entry'}"
            )
        elif not download_url:
            item["skip_reason"] = redact_url(f"missing usable link for {title}")
        result.append(item)
    return result


def _safe_error(value: Any) -> str:
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    return redact_url(str(value or ""))[:_ERROR_LIMIT]


class SubmissionConflict(Exception):
    """The RSS item cannot be submitted without risking duplicate work."""


class SubmissionValidationError(Exception):
    """The RSS item or feed is missing required submission data."""


def _confirm_free_status_before_submit(db: Session, item: RssItem) -> None:
    """Refresh tracker detail metadata immediately before a free-only submit."""
    raw_data = dict(item.raw_data) if isinstance(item.raw_data, dict) else {}
    detail_url = raw_data.get("link")
    if not isinstance(detail_url, str) or not detail_url.strip():
        # Older/manual records may not have a detail URL. Keep the existing
        # guard in that case; normal RSS records always carry ``raw_data.link``.
        return
    try:
        detail = fetch_detail_metadata(detail_url)
    except Exception as exc:
        raise SubmissionValidationError("添加下载前免费状态确认失败") from exc
    if not isinstance(detail, dict):
        raise SubmissionValidationError("添加下载前免费状态确认失败")
    _merge_detail_result(raw_data, detail)
    item.raw_data = raw_data
    item.updated_at = datetime.now()
    db.commit()
    db.refresh(item)
    detail_fetch = detail.get("detail_fetch")
    if not isinstance(detail_fetch, dict) or detail_fetch.get("status") != "ok":
        raise SubmissionValidationError("添加下载前免费状态确认失败")


def require_free_item(item: Any, now: datetime | None = None) -> None:
    """Reject an item unless its explicit freeleech status is currently free."""
    raw_data = (
        item.get("raw_data")
        if isinstance(item, dict)
        else getattr(item, "raw_data", None)
    )
    stored = raw_data.get("free_info") if isinstance(raw_data, dict) else None
    stored_status = stored.get("status") if isinstance(stored, dict) else None
    info = free_info_for_item(item, now=now)
    if stored_status == "free" and info["status"] == "not_free" and info["free_until"]:
        raise SubmissionValidationError("免费已过期")
    if info["status"] == "unknown":
        raise SubmissionValidationError("免费状态未知")
    if info["status"] != "free":
        raise SubmissionValidationError("资源非免费")


class RecognitionConflict(Exception):
    """The RSS item submission audit state forbids recognition changes."""


def recognize_item(
    db: Session,
    item: RssItem,
    rules: Any = None,
    recognizer=None,
) -> tuple[bool, dict[str, Any] | None]:
    """Recognize and evaluate one item while persisting an auditable failure."""
    item_id = item.id
    expected_version = item.recognition_version or 0
    claim_version = expected_version + 1
    claimed = (
        db.query(RssItem)
        .filter(
            RssItem.id == item_id,
            RssItem.recognition_version == expected_version,
            or_(RssItem.qb_hash.is_(None), RssItem.qb_hash == ""),
            RssItem.status.notin_(("RECOGNIZING", "SUBMITTING", "SUBMITTED")),
        )
        .update(
            {
                RssItem.status: "RECOGNIZING",
                RssItem.last_error: None,
                RssItem.recognition_version: claim_version,
            },
            synchronize_session=False,
        )
    )
    if claimed != 1:
        db.rollback()
        raise RecognitionConflict("RSS 条目状态已变化、已提交或正在处理")
    db.commit()
    db.expire_all()
    item = db.get(RssItem, item_id)
    if item is None:
        raise RecognitionConflict("RSS 条目不存在")
    try:
        recognition = (recognizer or recognize_torrent_with_mp)(item.title or "")
        if recognition is None:
            raise ValueError("MoviePilot recognition returned no result")
        values: dict[Any, Any] = {
            RssItem.recognition_data: recognition,
            RssItem.status: "RECOGNIZED",
            RssItem.last_error: None,
            RssItem.updated_at: datetime.now(),
        }
        if has_configured_rules(rules):
            preview_item = {
                "title": item.title,
                "raw_data": item.raw_data,
                "recognition_data": recognition,
            }
            decision = evaluate_item(preview_item, rules)
            values[RssItem.decision] = decision["decision"]
            values[RssItem.decision_reason] = decision["reason"]
        finalized = (
            db.query(RssItem)
            .filter(
                RssItem.id == item_id,
                RssItem.status == "RECOGNIZING",
                RssItem.recognition_version == claim_version,
                or_(RssItem.qb_hash.is_(None), RssItem.qb_hash == ""),
            )
            .update(values, synchronize_session=False)
        )
        if finalized != 1:
            db.rollback()
            raise RecognitionConflict("RSS 条目状态已变化，识别结果未写入")
        db.commit()
        return True, None
    except RecognitionConflict:
        raise
    except Exception as exc:
        db.rollback()
        error = {
            "feed_id": item.feed_id,
            "item_id": item_id,
            "message": _safe_error(exc),
        }
        finalized = (
            db.query(RssItem)
            .filter(
                RssItem.id == item_id,
                RssItem.status == "RECOGNIZING",
                RssItem.recognition_version == claim_version,
                or_(RssItem.qb_hash.is_(None), RssItem.qb_hash == ""),
            )
            .update(
                {
                    RssItem.status: "RECOGNITION_FAILED",
                    RssItem.recognition_data: None,
                    RssItem.decision: "pending",
                    RssItem.decision_reason: "媒体识别失败，等待重新识别",
                    RssItem.last_error: json.dumps(error, ensure_ascii=False),
                    RssItem.updated_at: datetime.now(),
                },
                synchronize_session=False,
            )
        )
        if finalized != 1:
            db.rollback()
            raise RecognitionConflict("RSS 条目状态已变化，识别失败未覆盖现有状态") from exc
        db.commit()
        logger.warning(
            "RSS recognition failed | feed_id=%s item_id=%s error=%s",
            error["feed_id"],
            error["item_id"],
            error["message"],
        )
        return False, error


def submit_item(db: Session, item: RssItem, feed: RssFeed) -> RssItem:
    """Submit one approved item and persist only a confirmed qB hash as success."""
    if not _usable_url(item.download_url):
        raise SubmissionValidationError("RSS 条目缺少可用下载地址")
    if not feed.qb_config_id:
        raise SubmissionValidationError("RSS 订阅未配置 qB 实例")
    if not str(feed.save_path or "").strip():
        raise SubmissionValidationError("RSS 订阅未配置 qB 保存路径")
    free_only = normalize_filter_rules(feed.filter_rules)["free_only"]
    eligible = (
        db.query(RssItem.id)
        .filter(
            RssItem.id == item.id,
            RssItem.decision == "approve",
            or_(RssItem.qb_hash.is_(None), RssItem.qb_hash == ""),
            RssItem.status.notin_(("RECOGNIZING", "SUBMITTING", "SUBMITTED")),
        )
        .first()
    )
    if eligible is None:
        raise SubmissionConflict("RSS 条目未批准、已提交或正在处理")
    if free_only:
        _confirm_free_status_before_submit(db, item)
        require_free_item(item)

    item_id = item.id
    claimed = (
        db.query(RssItem)
        .filter(
            RssItem.id == item_id,
            RssItem.decision == "approve",
            or_(RssItem.qb_hash.is_(None), RssItem.qb_hash == ""),
            RssItem.status.notin_(("RECOGNIZING", "SUBMITTING", "SUBMITTED")),
        )
        .update(
            {RssItem.status: "SUBMITTING", RssItem.last_error: None},
            synchronize_session=False,
        )
    )
    if claimed != 1:
        db.rollback()
        raise SubmissionConflict("RSS 条目未批准、已提交或正在处理")
    db.commit()
    db.expire_all()
    item = db.get(RssItem, item_id)
    if item is None:
        raise SubmissionValidationError("RSS 条目不存在")
    if free_only:
        try:
            require_free_item(item)
        except SubmissionValidationError as exc:
            db.rollback()
            persisted = db.get(RssItem, item_id)
            if persisted is not None and persisted.status == "SUBMITTING":
                persisted.status = "SUBMIT_FAILED"
                persisted.qb_hash = None
                persisted.submitted_at = None
                persisted.last_error = _safe_error(exc)
                db.commit()
            raise
    try:
        result = add_torrent(
            config_id=feed.qb_config_id,
            download_url=item.download_url,
            save_path=feed.save_path,
            category=feed.category,
            tags=feed.tags,
            marker_tag=f"rss-item-{item.id}",
            title=item.title,
        )
    except Exception as exc:
        result = {
            "status": "failed",
            "qb_hash": None,
            "http_status": None,
            "error": _safe_error(exc),
        }

    db.rollback()
    persisted = db.get(RssItem, item_id)
    if persisted is None:
        raise SubmissionValidationError("RSS 条目不存在")
    qb_hash = str(result.get("qb_hash") or "").strip() or None
    if result.get("status") == "submitted" and qb_hash:
        persisted.status = "SUBMITTED"
        persisted.qb_hash = qb_hash
        persisted.submitted_at = datetime.now()
        persisted.last_error = None
        db.commit()
        db.refresh(persisted)
        return persisted

    if result.get("status") == "submitted" and not qb_hash:
        error = "qB 返回空 hash，未能确认结果"
    else:
        error = _safe_error(result.get("error") or "qB 提交失败")
    persisted.status = "SUBMIT_FAILED"
    persisted.qb_hash = None
    persisted.submitted_at = None
    persisted.last_error = error
    db.commit()
    db.refresh(persisted)
    if result.get("status") == "duplicate":
        raise SubmissionConflict(error)
    return persisted


def fetch_feed(feed: RssFeed, db: Session) -> FetchResult:
    """Fetch one feed, persist fetch metadata, and return valid/skipped entries."""
    headers = {}
    if feed.etag:
        headers["If-None-Match"] = feed.etag
    if feed.last_modified:
        headers["If-Modified-Since"] = feed.last_modified

    feed.last_fetched_at = datetime.now()
    try:
        response = requests.get(feed.url, headers=headers, timeout=(5, 30))
        feed.last_http_status = response.status_code
        if response.headers.get("ETag"):
            feed.etag = response.headers["ETag"]
        if response.headers.get("Last-Modified"):
            feed.last_modified = response.headers["Last-Modified"]

        if response.status_code == 304:
            feed.last_error = None
            db.commit()
            return FetchResult()
        if not 200 <= response.status_code < 300:
            feed.last_error = _safe_error(
                f"HTTP {response.status_code}: {response.text}"
            )
            db.commit()
            return FetchResult()

        parsed_entries = parse_feed_document(response.content)
        valid = []
        skipped = []
        for entry in parsed_entries:
            reason = entry.pop("skip_reason", None)
            if reason:
                skipped.append({"reason": _safe_error(reason)})
            else:
                valid.append(entry)
        feed.last_error = None
        db.commit()
        return FetchResult(entries=valid, skipped=skipped)
    except requests.RequestException as exc:
        feed.last_http_status = None
        feed.last_error = _safe_error(exc)
    except Exception as exc:
        feed.last_error = _safe_error(exc)
    db.commit()
    return FetchResult()


def upsert_entries(
    db: Session, feed: RssFeed, entries: list[dict[str, Any]]
) -> list[RssItem]:
    """Insert entries or refresh RSS metadata while preserving audit fields."""
    items: list[RssItem] = []
    for entry in entries:
        guid = str(entry.get("guid") or "").strip() or None
        fingerprint = build_fingerprint(
            guid,
            entry.get("download_url"),
            entry.get("title"),
            entry.get("published_at"),
        )
        item = None
        if guid:
            item = db.query(RssItem).filter(
                and_(RssItem.feed_id == feed.id, RssItem.guid == guid)
            ).first()
        if item is None:
            item = db.query(RssItem).filter(
                and_(RssItem.feed_id == feed.id, RssItem.fingerprint == fingerprint)
            ).first()
        if item is None:
            item = RssItem(
                feed_id=feed.id,
                guid=guid,
                fingerprint=fingerprint,
                title=entry.get("title"),
                download_url=entry.get("download_url"),
                published_at=entry.get("published_at"),
                raw_data=entry.get("raw_data"),
            )
            db.add(item)
            db.flush()
        else:
            item.guid = guid
            item.fingerprint = fingerprint
            item.title = entry.get("title")
            item.download_url = entry.get("download_url")
            item.published_at = entry.get("published_at")
            if "raw_data" in entry:
                item.raw_data = entry.get("raw_data")
        items.append(item)
    return items


def poll_feed(feed: RssFeed, db: Session) -> FetchResult:
    with feed_poll_guard(feed.id):
        return _poll_feed(feed, db)


def _poll_feed(feed: RssFeed, db: Session) -> FetchResult:
    """Fetch, recognize, evaluate, and optionally submit newly discovered items."""
    fetched = fetch_feed(feed, db)
    existing_ids = {
        row_id
        for (row_id,) in db.query(RssItem.id).filter(RssItem.feed_id == feed.id).all()
    }
    items = upsert_entries(db, feed, fetched.entries)
    db.commit()
    all_items = (
        db.query(RssItem)
        .filter(RssItem.feed_id == feed.id)
        .order_by(RssItem.id.desc())
        .all()
    )
    for persisted_item in all_items:
        enrich_item_with_detail(db, persisted_item)
    for item in (item for item in items if item.id not in existing_ids):
        success, _error = recognize_item(db, item, feed.filter_rules)
        if (
            success
            and feed.auto_submit
            and normalize_filter_rules(feed.filter_rules)["mode"] == "auto"
            and item.decision == "approve"
        ):
            try:
                if normalize_filter_rules(feed.filter_rules)["free_only"]:
                    require_free_item(item)
                submit_item(db, item, feed)
            except (SubmissionConflict, SubmissionValidationError) as exc:
                logger.warning(
                    "RSS auto-submit skipped | feed_id=%s item_id=%s error=%s",
                    feed.id,
                    item.id,
                    _safe_error(exc),
                )
    return fetched


def poll_all_feeds() -> None:
    """Poll enabled RSS feeds serially using one database session."""
    db = SessionLocal()
    try:
        feeds = (
            db.query(RssFeed)
            .filter(RssFeed.enabled == True)
            .order_by(RssFeed.id)
            .all()
        )
        for feed in feeds:
            try:
                poll_feed(feed, db)
            except FeedPollInProgress:
                logger.info("RSS scheduled poll skipped: feed_id=%s already running", feed.id)
            except Exception:
                db.rollback()
                logger.exception("RSS scheduled poll failed: feed_id=%s", feed.id)
    finally:
        db.close()
