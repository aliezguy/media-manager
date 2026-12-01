"""RSS/Atom fetching and idempotent item persistence."""
from __future__ import annotations

import calendar
import hashlib
import json
import logging
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
import requests
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from config.settings import load_config
from database import SessionLocal
from models import RssFeed, RssItem, RssItemAuditEvent
from services.mp_service import check_mp_subscription, recognize_torrent_with_mp
from services.rss_detail_service import fetch_detail_metadata
from services import qb_service
from services.qb_service import add_torrent
from services.rss_audit_service import record_rss_item_event
from services.rss_filter_service import (
    check_version_policy,
    evaluate_item_with_global_rules,
    get_recheck_reason_code,
    merge_filter_rules,
    normalize_global_rules,
    normalize_filter_rules,
    rules_require_detail,
)
from services.rss_release_service import parse_release_info
from services.rss_release_group_service import (
    ReleaseGroupConflict,
    claim_release_group,
    confirm_uncertain_release_group,
    settle_release_group,
    version_and_group,
)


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
_RECOGNITION_STALE_MINUTES = 15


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
_SITE_FREE_DURATION_SECONDS = {
    # Audiences 新种子规则：发布后 24 小时免费。
    "audiences.me": 24 * 60 * 60,
}


def _site_free_duration_seconds(domain: str) -> int | None:
    configured = load_config().get("rss_free_duration_rules")
    if isinstance(configured, dict):
        value = configured.get(domain)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return int(value)
    return _SITE_FREE_DURATION_SECONDS.get(domain)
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
    warnings: list[str] = field(default_factory=list)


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
    """Choose a qB-usable URL in magnet, torrent enclosure, link order.

    Some trackers expose the torrent enclosure as ``download.php?...`` rather
    than a URL ending in ``.torrent``.  The enclosure type is the reliable
    signal in that case; falling back to the ordinary detail page makes qB
    receive HTML instead of a torrent.
    """
    links = _entry_links(entry)
    enclosures: list[tuple[str, str]] = []
    for enclosure in entry.get("enclosures", []) or []:
        if not hasattr(enclosure, "get"):
            continue
        url = _usable_url(enclosure.get("href") or enclosure.get("url"))
        if url:
            enclosures.append((url, str(enclosure.get("type") or "").casefold()))

    enclosure_urls = [url for url, _ in enclosures]
    candidates = [href for _, href in links] + enclosure_urls
    for candidate in candidates:
        if urlsplit(candidate).scheme.lower() == "magnet":
            return candidate
    for candidate, media_type in enclosures:
        if "torrent" in media_type or "bittorrent" in media_type:
            return candidate
    for candidate in enclosure_urls + [href for rel, href in links if rel == "enclosure"]:
        if urlsplit(candidate).path.lower().endswith(".torrent"):
            return candidate
    if enclosure_urls:
        return enclosure_urls[0]
    for rel, candidate in links:
        if rel != "enclosure":
            return candidate
    return links[0][1] if links else None


def _preferred_item_download_url(item: RssItem) -> str | None:
    """Prefer a stored torrent enclosure over a detail-page link for legacy rows."""
    raw_data = item.raw_data if isinstance(item.raw_data, dict) else {}
    if raw_data:
        preferred = normalize_download_url(
            {
                "link": raw_data.get("link"),
                "links": raw_data.get("links", []),
                "enclosures": raw_data.get("enclosures", []),
            }
        )
        if preferred:
            return preferred
    return _usable_url(item.download_url)


def _item_qb_category(item: RssItem, feed: RssFeed) -> str | None:
    """Choose the qB category from MP metadata, RSS tags, then feed fallback."""
    recognition = item.recognition_data if isinstance(item.recognition_data, dict) else {}
    candidates = [
        recognition.get("category"),
        recognition.get("media_category"),
    ]
    raw_data = item.raw_data if isinstance(item.raw_data, dict) else {}
    candidates.extend([raw_data.get("category")])
    raw_tags = raw_data.get("tags")
    if isinstance(raw_tags, list):
        for tag in raw_tags:
            if isinstance(tag, dict):
                candidates.extend([tag.get("term"), tag.get("label")])
            else:
                candidates.append(tag)
    candidates.append(feed.category)
    for candidate in candidates:
        value = str(candidate or "").strip()
        if value:
            return value
    return None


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
    raw_link = raw_data.get("link") if isinstance(raw_data, dict) else None
    published_at = (
        item.get("published_at")
        if isinstance(item, dict)
        else getattr(item, "published_at", None)
    )
    published_at = _parse_free_until(published_at) if not isinstance(published_at, datetime) else _as_aware(published_at)
    domain = (urlsplit(str(raw_link)).hostname or "").casefold().rstrip(".") if raw_link else ""
    rule_duration = _site_free_duration_seconds(domain)
    can_use_site_rule = (
        parsed_until is None
        and rule_duration is not None
        and published_at is not None
        and status != "not_free"
        and not stored.get("download_factor")
    )
    if can_use_site_rule:
        parsed_until = published_at + timedelta(seconds=rule_duration)
        status = "free"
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
            "site_rule"
            if can_use_site_rule
            else stored["source"]
            if stored.get("source") in {
                "field",
                "description",
                "tag",
                "title",
                "mp_detail",
                "site_rule",
            }
            else None
        ),
    }


def _free_info_for_evaluation(item: Any, raw_data: dict[str, Any]) -> dict[str, Any]:
    """Use current site-rule expiry when applying free-only RSS filters."""
    evaluation_raw_data = dict(raw_data)
    published_at = (
        item.get("published_at")
        if isinstance(item, dict)
        else getattr(item, "published_at", None)
    )
    evaluation_raw_data["free_info"] = free_info_for_item(
        {"raw_data": evaluation_raw_data, "published_at": published_at}
    )
    return evaluation_raw_data


def cleanup_non_free_items(db: Session, feed_id: int | None = None) -> dict[str, int]:
    """Retain non-free RSS records and report those eligible for review."""
    query = db.query(RssItem)
    if feed_id is not None:
        query = query.filter(RssItem.feed_id == feed_id)

    retained = 0
    skipped = 0
    for item in query.all():
        if item.qb_hash or item.status in {"SUBMITTING", "SUBMITTED"}:
            skipped += 1
            continue
        if free_info_for_item(item)["status"] != "not_free":
            skipped += 1
            continue
        latest_event = (
            db.query(RssItemAuditEvent)
            .filter(RssItemAuditEvent.item_id == item.id)
            .order_by(RssItemAuditEvent.created_at.desc(), RssItemAuditEvent.id.desc())
            .first()
        )
        if latest_event is None or latest_event.event_type != "non_free_retained":
            record_rss_item_event(
                db,
                item,
                "non_free_retained",
                from_status=item.status,
                to_status=item.status,
                reason="已确认非免费；保留 RSS 历史记录",
                details=_audit_item_details(item),
            )
        retained += 1
    db.commit()
    logger.info(
        "RSS non-free audit | feed_id=%s retained=%s skipped=%s",
        feed_id,
        retained,
        skipped,
    )
    return {"deleted": 0, "retained": retained, "skipped": skipped}


def _audit_item_details(item: Any) -> dict[str, Any]:
    recognition = getattr(item, "recognition_data", None)
    recognition = recognition if isinstance(recognition, dict) else {}
    raw_data = getattr(item, "raw_data", None)
    raw_data = raw_data if isinstance(raw_data, dict) else {}
    free = free_info_for_item(item)
    swarm = swarm_info_for_item(item)
    release = release_info_for_item(item)
    published_at = getattr(item, "published_at", None)
    episodes = (
        recognition.get("episodes")
        or recognition.get("episode_numbers")
        or getattr(item, "episode_numbers", None)
        or []
    )
    if not isinstance(episodes, (list, tuple, set)):
        episodes = []
    episode_numbers = sorted({int(number) for number in episodes if str(number).isdigit()})
    detail_fetch = raw_data.get("detail_fetch")
    detail_fetch = detail_fetch if isinstance(detail_fetch, dict) else {}
    mp_subscription = raw_data.get("mp_subscription")
    mp_subscription = mp_subscription if isinstance(mp_subscription, dict) else {}
    next_recheck_at = getattr(item, "next_recheck_at", None)
    last_rechecked_at = getattr(item, "last_rechecked_at", None)
    return {
        "title": getattr(item, "title", None),
        "published_at": published_at.isoformat() if hasattr(published_at, "isoformat") else None,
        "tmdb_id": recognition.get("tmdb_id") or getattr(item, "tmdb_id", None),
        "season_number": (
            recognition.get("season", recognition.get("season_number"))
            or getattr(item, "season_number", None)
        ),
        "episode_numbers": episode_numbers,
        "decision": getattr(item, "decision", None),
        "decision_reason": getattr(item, "decision_reason", None),
        "recheck_reason": getattr(item, "recheck_reason", None),
        "next_recheck_at": next_recheck_at.isoformat() if next_recheck_at else None,
        "last_rechecked_at": last_rechecked_at.isoformat() if last_rechecked_at else None,
        "mp_subscription": {
            key: mp_subscription.get(key)
            for key in ("status", "reason", "checked_at")
        } if mp_subscription else None,
        "free_info": {
            key: free.get(key)
            for key in ("status", "free_until", "discount_percent", "download_factor", "source")
        },
        "swarm_info": {
            key: swarm.get(key) for key in ("seeders", "leechers", "completed", "source")
        },
        "release_info": {
            key: release.get(key) for key in ("resolution", "video_codec", "hdr", "quality")
        },
        "detail_fetch": {
            key: detail_fetch.get(key) for key in ("status", "reason", "http_status")
        },
    }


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
    before_details = _audit_item_details(item)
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
        after_details = _audit_item_details(item)
        if after_details != before_details:
            record_rss_item_event(
                db,
                item,
                "detail_skipped",
                from_status=item.status,
                to_status=item.status,
                reason="detail_missing_detail_url",
                details=after_details,
            )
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
    after_details = _audit_item_details(item)
    if after_details != before_details:
        detail_fetch = raw_data.get("detail_fetch")
        detail_fetch = detail_fetch if isinstance(detail_fetch, dict) else {}
        failed = detail_fetch.get("status") == "failed"
        record_rss_item_event(
            db,
            item,
            "detail_failed" if failed else "detail_refreshed",
            from_status=item.status,
            to_status=item.status,
            reason=detail_fetch.get("reason") or ("详情获取失败" if failed else None),
            details=after_details,
        )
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


def _sizes_match(left: int, right: int) -> bool:
    return abs(left - right) <= max(1024**2, int(right * 0.01))


def _find_confirmed_qb_hash(item: RssItem, feed: RssFeed, db: Session | None = None) -> tuple[str | None, str | None]:
    size_bytes = video_size_for_item(item)["bytes"]
    if not size_bytes:
        return None, "缺少 RSS 声明大小，无法核对 qB 任务"
    raw = item.raw_data if isinstance(item.raw_data, dict) else {}
    marker_tag = raw.get("qb_marker_tag")
    marked = qb_service.find_torrent_by_tag(feed.qb_config_id, marker_tag) if marker_tag else None
    if marker_tag:
        candidates = [marked] if marked else []
    else:
        candidates = []
        if db is not None:
            event = (
                db.query(RssItemAuditEvent)
                .filter(
                    RssItemAuditEvent.item_id == item.id,
                    RssItemAuditEvent.event_type == "submission_uncertain",
                )
                .order_by(RssItemAuditEvent.created_at)
                .first()
            )
            if event is not None:
                candidates = qb_service.find_torrents_by_added_time(
                    feed.qb_config_id, item.title, size_bytes, event.created_at
                )
        if not candidates:
            result = qb_service.find_torrents_for_reconciliation(
                feed.qb_config_id, item.title, size_bytes
            )
            if not result.get("available"):
                return None, _safe_error(result.get("error") or "qB 读取失败")
            candidates = result.get("candidates") or []
        if len(candidates) > 1:
            exact = [candidate for candidate in candidates if candidate.get("size") == size_bytes]
            if len(exact) == 1:
                candidates = exact
    if len(candidates) != 1:
        return None, f"未找到唯一匹配的 qB 任务（候选数：{len(candidates)}）"
    candidate = candidates[0]
    torrent_hash = str(candidate.get("hash") or "").strip()
    try:
        candidate_size = int(candidate.get("size"))
    except (TypeError, ValueError):
        candidate_size = 0
    if not torrent_hash or not candidate_size or not _sizes_match(candidate_size, size_bytes):
        return None, "qB 任务大小无法确认"
    files = qb_service.get_torrent_files(feed.qb_config_id, torrent_hash)
    if not isinstance(files, list) or not files:
        return None, "无法读取 qB 任务文件列表"
    file_sizes = []
    for file_info in files:
        try:
            file_size = int(file_info.get("size"))
        except (AttributeError, TypeError, ValueError):
            continue
        if file_size >= 0:
            file_sizes.append(file_size)
    total_file_size = sum(file_sizes)
    if not total_file_size or not _sizes_match(total_file_size, candidate_size):
        return None, "qB 文件大小与任务大小不匹配"
    return torrent_hash, None


def reconcile_uncertain_submission(db: Session, item: RssItem) -> RssItem:
    """Read qB state only; a unique title/size/files match is required for success."""
    if item.status != "SUBMISSION_UNCERTAIN" or str(item.qb_hash or "").strip():
        raise SubmissionConflict("该条目不处于待核实状态")
    feed = db.get(RssFeed, item.feed_id)
    if feed is None:
        reason = "RSS 订阅不存在，无法核实 qB 任务"
    else:
        qb_hash, reason = _find_confirmed_qb_hash(item, feed, db)
        if qb_hash:
            item.status = "SUBMITTED"
            item.qb_hash = qb_hash
            item.submitted_at = item.submitted_at or datetime.now()
            item.last_error = None
            item.last_rechecked_at = datetime.now()
            confirm_uncertain_release_group(db, item)
            version_key, release_group = version_and_group(item.title or "")
            record_rss_item_event(
                db,
                item,
                "reconciled",
                from_status="SUBMISSION_UNCERTAIN",
                to_status="SUBMITTED",
                details={
                    "qb_config_id": feed.qb_config_id,
                    "hash_present": True,
                    "size_bytes": video_size_for_item(item)["bytes"],
                    "version_key": version_key,
                    "release_group": release_group,
                },
            )
            db.commit()
            db.refresh(item)
            return item
    item.last_error = reason
    item.last_rechecked_at = datetime.now()
    record_rss_item_event(
        db,
        item,
        "reconciliation_checked",
        from_status="SUBMISSION_UNCERTAIN",
        to_status="SUBMISSION_UNCERTAIN",
        reason=reason,
        details={"qb_config_id": feed.qb_config_id if feed else None},
    )
    db.commit()
    db.refresh(item)
    return item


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
        effective_free_info = free_info_for_item(item)
        if effective_free_info.get("source") != "site_rule":
            raise SubmissionValidationError("添加下载前免费状态确认失败")


def require_free_item(item: Any, now: datetime | None = None, rules: Any = None) -> None:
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
    if rules is not None:
        normalized = normalize_filter_rules(rules)
        base = normalized["free_guard_base_minutes"]
        per_gib = normalized["free_guard_minutes_per_gib"]
        if base or per_gib:
            size_bytes = video_size_for_item(item)["bytes"]
            if not size_bytes or info["remaining_seconds"] is None:
                raise SubmissionValidationError("缺少种子大小或免费截止时间，无法确认安全下载窗口")
            required_seconds = 60 * (base + size_bytes / 1024**3 * per_gib)
            if info["remaining_seconds"] < required_seconds:
                raise SubmissionValidationError("免费剩余时间不足以下载该大小的种子")


def _reject_expired_free_approval(db: Session, item: RssItem) -> bool:
    """Persist an expired approval so later polls do not retry its submission."""
    if item.decision != "approve" or item.qb_hash or item.submitted_at or item.status in {
        "RECOGNIZING", "SUBMITTING", "SUBMITTED", "CLEANED", "SUBMISSION_UNCERTAIN"
    }:
        return False
    free = free_info_for_item(item)
    if free["status"] != "not_free" or not free["free_until"]:
        return False

    now = datetime.now()
    updated = (
        db.query(RssItem)
        .filter(
            RssItem.id == item.id,
            RssItem.status == item.status,
            RssItem.decision == "approve",
            or_(RssItem.qb_hash.is_(None), RssItem.qb_hash == ""),
            RssItem.submitted_at.is_(None),
        )
        .update(
            {
                RssItem.decision: "reject",
                RssItem.decision_reason: "免费已过期",
                RssItem.recheck_reason: None,
                RssItem.next_recheck_at: None,
                RssItem.last_rechecked_at: now,
                RssItem.updated_at: now,
            },
            synchronize_session=False,
        )
    )
    if updated != 1:
        db.rollback()
        return False
    db.refresh(item)
    record_rss_item_event(
        db,
        item,
        "submit_blocked",
        from_status=item.status,
        to_status=item.status,
        reason="免费已过期",
        details={**_audit_item_details(item), "previous_decision": "approve", "decision": "reject"},
    )
    db.commit()
    logger.info("RSS expired approval rejected | feed_id=%s item_id=%s", item.feed_id, item.id)
    return True


class RecognitionConflict(Exception):
    """The RSS item submission audit state forbids recognition changes."""


def _mp_subscription_result(
    recognition: Any,
    rules: Any,
    global_rules: Any = None,
) -> dict[str, Any] | None:
    """Return a cached MP subscription result when the feed enables the guard."""
    effective = merge_filter_rules(global_rules or {}, rules)
    if not effective["exclude_mp_subscribed"]:
        return None
    recognition_data = recognition if isinstance(recognition, dict) else {}
    try:
        media_type = str(recognition_data.get("media_type") or "").casefold()
        season = recognition_data.get("season")
        if (
            media_type in {"电视剧", "电视", "剧集", "tv", "series", "show"}
            and season is None
        ):
            result = {
                "status": "unknown",
                "subscription_id": None,
                "reason": "缺少有效季数",
            }
        else:
            result = check_mp_subscription(recognition_data.get("tmdb_id"), season)
    except Exception as exc:  # pragma: no cover - defensive boundary around MP
        logger.warning("RSS MoviePilot subscription check failed: %s", _safe_error(exc))
        result = {
            "status": "unknown",
            "subscription_id": None,
            "reason": f"MoviePilot 订阅查询失败：{_safe_error(exc)}",
        }
    return {
        "status": str(result.get("status") or "unknown"),
        "subscription_id": result.get("subscription_id"),
        "reason": str(result.get("reason") or "MoviePilot 订阅状态未知"),
        "checked_at": datetime.now().isoformat(timespec="seconds"),
    }


def _persist_mp_subscription_result(
    db: Session,
    item: RssItem,
    result: dict[str, Any],
) -> None:
    """Persist the safe MP subscription audit result on the RSS item."""
    previous_decision = item.decision
    previous_reason = item.decision_reason
    raw_data = dict(item.raw_data) if isinstance(item.raw_data, dict) else {}
    raw_data["mp_subscription"] = result
    item.raw_data = raw_data
    now = datetime.now()
    item.updated_at = now
    if result["status"] == "subscribed":
        item.decision = "reject"
        item.decision_reason = "MoviePilot 已有订阅"
    elif result["status"] != "not_subscribed":
        item.decision = "pending"
        item.decision_reason = "MoviePilot 订阅状态未知，暂不自动投递"
    item.recheck_reason = (
        "mp_subscription_unknown"
        if result["status"] not in {"subscribed", "not_subscribed"}
        else None
    )
    item.next_recheck_at = (
        now + timedelta(minutes=30)
        if item.recheck_reason
        else None
    )
    audit_details = _audit_item_details(item)
    audit_details.update(
        {
            "check_point": "before_qb_submit",
            "previous_decision": previous_decision,
            "previous_reason": previous_reason,
        }
    )
    record_rss_item_event(
        db,
        item,
        "mp_subscription_checked",
        from_status=item.status,
        to_status=item.status,
        reason=result.get("reason") or result.get("status"),
        details=audit_details,
    )
    db.commit()
    db.refresh(item)


def _apply_mp_subscription_exclusion(
    db: Session,
    item: RssItem,
    feed: RssFeed,
    global_rules: Any = None,
) -> dict[str, Any] | None:
    """Check and persist the MP guard immediately before a qB submission."""
    result = _mp_subscription_result(
        item.recognition_data,
        feed.filter_rules,
        global_rules,
    )
    if result is None:
        return None
    _persist_mp_subscription_result(db, item, result)
    return result


def _cached_mp_recognition(db: Session, item: RssItem) -> tuple[dict[str, Any], int] | None:
    """Reuse a successful MP result only for the exact same release title."""
    title = str(item.title or "")
    if not title:
        return None
    matches = (
        db.query(RssItem.id, RssItem.title, RssItem.recognition_data)
        .filter(
            RssItem.title == title,
            RssItem.id != item.id,
            RssItem.recognition_data.isnot(None),
        )
        .order_by(RssItem.id.desc())
        .all()
    )
    for source_id, source_title, recognition in matches:
        if (
            source_title == title
            and isinstance(recognition, dict)
            and recognition.get("source") == "mp"
            and recognition.get("success") is True
            and recognition.get("media_type")
        ):
            return dict(recognition), source_id
    return None


def recognize_item(
    db: Session,
    item: RssItem,
    rules: Any = None,
    global_rules: Any = None,
    recognizer=None,
) -> tuple[bool, dict[str, Any] | None]:
    """Recognize and evaluate one item while persisting an auditable failure."""
    item_id = item.id
    previous_status = item.status
    expected_version = item.recognition_version or 0
    claim_version = expected_version + 1
    recognition_started_at = datetime.now()
    claimed = (
        db.query(RssItem)
        .filter(
            RssItem.id == item_id,
            RssItem.recognition_version == expected_version,
            or_(RssItem.qb_hash.is_(None), RssItem.qb_hash == ""),
            RssItem.status.notin_(("RECOGNIZING", "SUBMITTING", "SUBMITTED")),
            RssItem.status != "SUBMISSION_UNCERTAIN",
        )
        .update(
            {
                RssItem.status: "RECOGNIZING",
                RssItem.last_error: None,
                RssItem.recognition_version: claim_version,
                RssItem.recognition_started_at: recognition_started_at,
                RssItem.updated_at: recognition_started_at,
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
        if rules_require_detail(global_rules) or rules_require_detail(rules):
            swarm = swarm_info_for_item(item)
            free = free_info_for_item(item)
            if swarm.get("seeders") is None or (
                normalize_filter_rules(rules)["free_only"] and free["status"] == "unknown"
            ):
                enrich_item_with_detail(db, item)
                db.refresh(item)
        cached = _cached_mp_recognition(db, item) if previous_status != "RECOGNIZED" else None
        recognition = cached[0] if cached else (recognizer or recognize_torrent_with_mp)(item.title or "")
        if recognition is None:
            raise ValueError("MoviePilot recognition returned no result")
        if cached:
            logger.info(
                "RSS MP recognition cache hit | item_id=%s source_item_id=%s",
                item.id,
                cached[1],
            )
        raw_data = dict(item.raw_data) if isinstance(item.raw_data, dict) else {}
        mp_subscription = _mp_subscription_result(
            recognition,
            rules,
            global_rules,
        )
        if mp_subscription is not None:
            raw_data["mp_subscription"] = mp_subscription
        values: dict[Any, Any] = {
            RssItem.recognition_data: recognition,
            RssItem.raw_data: raw_data,
            RssItem.status: "RECOGNIZED",
            RssItem.last_error: None,
            RssItem.recognition_started_at: None,
            RssItem.updated_at: datetime.now(),
        }
        preview_item = {
            "title": item.title,
            "raw_data": _free_info_for_evaluation(item, raw_data),
            "recognition_data": recognition,
        }
        decision = evaluate_item_with_global_rules(
            preview_item,
            global_rules,
            rules,
        )
        reason_code = get_recheck_reason_code(
            preview_item, decision, global_rules, rules
        )
        now = datetime.now()
        values[RssItem.decision] = decision["decision"]
        values[RssItem.decision_reason] = decision["reason"]
        values[RssItem.recheck_reason] = reason_code
        values[RssItem.next_recheck_at] = (
            now + timedelta(minutes=30) if reason_code else None
        )
        _set_item_media_locator(values, recognition)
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
        decision_value = values.get(RssItem.decision, item.decision)
        reason_value = values.get(RssItem.decision_reason, item.decision_reason)
        event_details = _audit_item_details(item)
        event_details.update(
            {
                "recognition_source": "cache" if cached else "mp",
                "cache_source_item_id": cached[1] if cached else None,
                "tmdb_id": values[RssItem.tmdb_id],
                "season_number": values[RssItem.season_number],
                "episode_numbers": values[RssItem.episode_numbers] or [],
                "decision": decision_value,
                "decision_reason": reason_value,
                "recheck_reason": reason_code,
                "next_recheck_at": (
                    values[RssItem.next_recheck_at].isoformat()
                    if values[RssItem.next_recheck_at]
                    else None
                ),
                "mp_subscription": (
                    {
                        key: raw_data["mp_subscription"].get(key)
                        for key in ("status", "reason", "checked_at")
                    }
                    if isinstance(raw_data.get("mp_subscription"), dict)
                    else None
                ),
            }
        )
        record_rss_item_event(
            db,
            item,
            "recognized",
            from_status=previous_status,
            to_status="RECOGNIZED",
            reason=reason_value,
            details=event_details,
        )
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
                    RssItem.recognition_started_at: None,
                    RssItem.updated_at: datetime.now(),
                },
                synchronize_session=False,
            )
        )
        if finalized != 1:
            db.rollback()
            raise RecognitionConflict("RSS 条目状态已变化，识别失败未覆盖现有状态") from exc
        record_rss_item_event(
            db,
            item,
            "recognition_failed",
            from_status=previous_status,
            to_status="RECOGNITION_FAILED",
            reason=error["message"],
            details={"title": item.title, "error": error["message"]},
        )
        db.commit()
        logger.warning(
            "RSS recognition failed | feed_id=%s item_id=%s error=%s",
            error["feed_id"],
            error["item_id"],
            error["message"],
        )
        return False, error


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _set_item_media_locator(values: dict[Any, Any], recognition: Any) -> None:
    """Persist stable TMDB/season/episode fields without guessing missing values."""
    if not isinstance(recognition, dict):
        return
    raw = recognition.get("raw")
    meta_info = raw.get("meta_info") if isinstance(raw, dict) else None
    meta_info = meta_info if isinstance(meta_info, dict) else {}
    tmdb_id = _positive_int(
        recognition.get("tmdb_id")
        or recognition.get("tmdbid")
        or meta_info.get("tmdb_id")
        or meta_info.get("tmdbid")
    )
    season_number = _positive_int(
        recognition.get("season")
        if recognition.get("season") is not None
        else recognition.get("season_number")
        if recognition.get("season_number") is not None
        else meta_info.get("season")
    )
    raw_episodes = (
        recognition.get("episodes")
        or recognition.get("episode_numbers")
        or meta_info.get("episodes")
        or []
    )
    if not isinstance(raw_episodes, (list, tuple, set)):
        raw_episodes = [raw_episodes]
    episode_numbers = sorted(
        {
            episode
            for value in raw_episodes
            if (episode := _positive_int(value)) is not None
        }
    )
    values[RssItem.tmdb_id] = tmdb_id
    values[RssItem.season_number] = season_number
    values[RssItem.episode_numbers] = episode_numbers or None


def recheck_rss_item(
    db: Session,
    item: RssItem,
    *,
    force_detail: bool = True,
) -> RssItem:
    """Refresh mutable tracker evidence and reevaluate without submitting to qB."""
    if str(item.qb_hash or "").strip() or item.status in {
        "RECOGNIZING",
        "SUBMITTING",
        "SUBMITTED",
        "CLEANED",
        "SUBMISSION_UNCERTAIN",
    }:
        raise RecognitionConflict("RSS 条目已提交、正在处理或等待 qB 对账")
    if not isinstance(item.recognition_data, dict) or not item.recognition_data:
        raise SubmissionValidationError("请先识别媒体信息，再执行复查")

    previous_decision = item.decision
    previous_reason = item.decision_reason
    feed = db.get(RssFeed, item.feed_id)
    feed_rules = feed.filter_rules if feed else None
    global_rules = normalize_global_rules(
        load_config().get("rss_global_rules", {})
    )
    enrich_item_with_detail(db, item, force=force_detail)
    db.refresh(item)

    raw_data = dict(item.raw_data) if isinstance(item.raw_data, dict) else {}
    detail_fetch = raw_data.get("detail_fetch")
    detail_fetch = detail_fetch if isinstance(detail_fetch, dict) else {}
    detail_http_status = detail_fetch.get("http_status")
    detail_available = detail_fetch.get("status") in {"ok", "unknown"} and (
        detail_http_status is None
        or isinstance(detail_http_status, int)
        and 200 <= detail_http_status < 300
    )
    if not detail_available:
        # A failed detail request cannot make an old swarm count look current.
        raw_data["swarm_info"] = {
            "seeders": None,
            "leechers": None,
            "completed": None,
            "source": None,
        }
        if normalize_filter_rules(feed_rules)["free_only"]:
            raw_data["free_info"] = extract_free_info({})
        item.raw_data = raw_data

    mp_subscription = _mp_subscription_result(
        item.recognition_data,
        feed_rules,
        global_rules,
    )
    if mp_subscription is not None:
        raw_data["mp_subscription"] = mp_subscription
        item.raw_data = raw_data

    preview_item = {
        "title": item.title,
        "raw_data": _free_info_for_evaluation(item, raw_data),
        "recognition_data": item.recognition_data,
    }
    decision = evaluate_item_with_global_rules(
        preview_item, global_rules, feed_rules
    )
    reason_code = get_recheck_reason_code(
        preview_item, decision, global_rules, feed_rules
    )
    now = datetime.now()
    item.decision = decision["decision"]
    item.decision_reason = decision["reason"]
    item.recheck_reason = reason_code
    item.next_recheck_at = now + timedelta(minutes=30) if reason_code else None
    item.last_rechecked_at = now
    locator_values: dict[Any, Any] = {}
    _set_item_media_locator(locator_values, item.recognition_data)
    item.tmdb_id = locator_values.get(RssItem.tmdb_id)
    item.season_number = locator_values.get(RssItem.season_number)
    item.episode_numbers = locator_values.get(RssItem.episode_numbers)
    item.updated_at = now
    record_rss_item_event(
        db,
        item,
        "rechecked",
        from_status=item.status,
        to_status=item.status,
        reason=decision["reason"],
        details={
            **_audit_item_details(item),
            "previous_decision": previous_decision,
            "decision": item.decision,
            "previous_reason": previous_reason,
            "decision_reason": item.decision_reason,
            "recheck_reason": item.recheck_reason,
            "next_recheck_at": item.next_recheck_at.isoformat() if item.next_recheck_at else None,
            "detail_status": detail_fetch.get("status"),
        },
    )
    db.commit()
    db.refresh(item)
    return item



def submit_item(db: Session, item: RssItem, feed: RssFeed) -> RssItem:
    """Submit one approved item and persist only a confirmed qB hash as success."""
    download_url = _preferred_item_download_url(item)
    if not download_url:
        raise SubmissionValidationError("RSS 条目缺少可用下载地址")
    if not feed.qb_config_id:
        raise SubmissionValidationError("RSS 订阅未配置 qB 实例")
    if not str(feed.save_path or "").strip():
        raise SubmissionValidationError("RSS 订阅未配置 qB 保存路径")
    category = _item_qb_category(item, feed)
    free_only = normalize_filter_rules(feed.filter_rules)["free_only"]
    eligible = (
        db.query(RssItem.id)
        .filter(
            RssItem.id == item.id,
            RssItem.decision == "approve",
            or_(RssItem.qb_hash.is_(None), RssItem.qb_hash == ""),
            RssItem.status.notin_(("RECOGNIZING", "SUBMITTING", "SUBMITTED")),
            RssItem.status != "SUBMISSION_UNCERTAIN",
        )
        .first()
    )
    if eligible is None:
        raise SubmissionConflict("RSS 条目未批准、已提交或正在处理")
    global_rules = normalize_global_rules(load_config().get("rss_global_rules", {}))
    version_check = check_version_policy(item, global_rules, feed.filter_rules)
    if version_check is not None and version_check[0] == "reject":
        decision, reason = version_check
        item.decision = decision
        item.decision_reason = reason
        item.recheck_reason = None
        item.next_recheck_at = None
        item.updated_at = datetime.now()
        record_rss_item_event(
            db,
            item,
            "submit_blocked",
            from_status=item.status,
            to_status=item.status,
            reason=reason,
            details={**_audit_item_details(item), "decision": decision},
        )
        db.commit()
        raise SubmissionConflict(reason)
    mp_result = _apply_mp_subscription_exclusion(
        db,
        item,
        feed,
        global_rules=global_rules,
    )
    if mp_result is not None and mp_result["status"] != "not_subscribed":
        raise SubmissionConflict(mp_result["reason"])
    if free_only:
        _confirm_free_status_before_submit(db, item)
        require_free_item(item, rules=feed.filter_rules)

    if global_rules["enabled"] and global_rules["same_release_group_after_first"]:
        try:
            claim_release_group(db, item)
        except ReleaseGroupConflict as exc:
            if exc.permanent or exc.review:
                item.decision = "reject" if exc.permanent else "pending"
                item.decision_reason = str(exc)
                item.updated_at = datetime.now()
                record_rss_item_event(
                    db, item, "group_blocked", from_status=item.status,
                    to_status=item.status, reason=str(exc),
                    details={**_audit_item_details(item), "decision": item.decision},
                )
                db.commit()
            raise SubmissionConflict(str(exc)) from exc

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
        settle_release_group(db, item, "FAILED")
        db.commit()
        raise SubmissionConflict("RSS 条目未批准、已提交或正在处理")
    db.commit()
    db.expire_all()
    item = db.get(RssItem, item_id)
    if item is None:
        raise SubmissionValidationError("RSS 条目不存在")
    if free_only:
        try:
            require_free_item(item, rules=feed.filter_rules)
        except SubmissionValidationError as exc:
            db.rollback()
            persisted = db.get(RssItem, item_id)
            if persisted is not None and persisted.status == "SUBMITTING":
                persisted.status = "SUBMIT_FAILED"
                persisted.qb_hash = None
                persisted.submitted_at = None
                persisted.last_error = _safe_error(exc)
                settle_release_group(db, persisted, "FAILED")
                record_rss_item_event(
                    db,
                    persisted,
                    "submit_failed",
                    from_status="SUBMITTING",
                    to_status="SUBMIT_FAILED",
                    reason=_safe_error(exc),
                    details={
                        **_audit_item_details(persisted),
                        "error": _safe_error(exc),
                    },
                )
                db.commit()
            raise
    marker_tag = f"rss-item-{item.id}"
    item.raw_data = {**(item.raw_data if isinstance(item.raw_data, dict) else {}), "qb_marker_tag": marker_tag}
    db.commit()
    db.refresh(item)
    try:
        result = add_torrent(
            config_id=feed.qb_config_id,
            download_url=download_url,
            save_path=feed.save_path,
            category=category,
            tags=None,
            marker_tag=marker_tag,
            title=item.title,
        )
    except Exception as exc:
        result = {
            "status": "failed",
            "qb_hash": None,
            "http_status": None,
            "error": _safe_error(exc),
        }

    logger.info(
        "RSS qB submit | feed_id=%s item_id=%s qb_config_id=%s category=%s "
        "save_path=%s url_kind=%s status=%s http=%s hash_present=%s error=%s",
        feed.id,
        item.id,
        feed.qb_config_id,
        category or "",
        feed.save_path or "<qB分类默认>",
        "magnet" if download_url.startswith("magnet:") else "http",
        result.get("status"),
        result.get("http_status"),
        bool(result.get("qb_hash")),
        _safe_error(result.get("error")) if result.get("error") else None,
    )

    db.rollback()
    persisted = db.get(RssItem, item_id)
    if persisted is None:
        raise SubmissionValidationError("RSS 条目不存在")
    qb_hash = str(result.get("qb_hash") or "").strip() or None
    if result.get("status") == "uncertain" or (
        result.get("status") == "submitted" and not qb_hash
    ):
        try:
            qb_hash, reconciliation_error = _find_confirmed_qb_hash(persisted, feed, db)
        except Exception as exc:
            qb_hash = None
            reconciliation_error = _safe_error(exc)
        if not qb_hash:
            error = reconciliation_error or "qB 提交结果不确定，暂未找到唯一匹配任务"
            persisted.status = "SUBMISSION_UNCERTAIN"
            persisted.qb_hash = None
            persisted.submitted_at = None
            persisted.last_error = error
            persisted.last_rechecked_at = datetime.now()
            settle_release_group(db, persisted, "UNCERTAIN")
            record_rss_item_event(
                db,
                persisted,
                "submission_uncertain",
                from_status="SUBMITTING",
                to_status="SUBMISSION_UNCERTAIN",
                reason=error,
                details={
                    **_audit_item_details(persisted),
                    "qb_config_id": feed.qb_config_id,
                    "http_status": result.get("http_status"),
                    "hash_present": False,
                },
            )
            db.commit()
            db.refresh(persisted)
            return persisted
        result = {
            **result,
            "status": "submitted",
            "qb_hash": qb_hash,
        }
    if result.get("status") == "submitted" and qb_hash:
        persisted.status = "SUBMITTED"
        persisted.qb_hash = qb_hash
        persisted.submitted_at = datetime.now()
        persisted.last_error = None
        settle_release_group(db, persisted, "SUBMITTED")
        version_key, release_group = version_and_group(persisted.title or "")
        record_rss_item_event(
            db,
            persisted,
            "submitted",
            from_status="SUBMITTING",
            to_status="SUBMITTED",
            details={
                **_audit_item_details(persisted),
                "qb_config_id": feed.qb_config_id,
                "category": category,
                "http_status": result.get("http_status"),
                "hash_present": True,
                "version_key": version_key,
                "release_group": release_group,
            },
        )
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
    settle_release_group(db, persisted, "FAILED")
    record_rss_item_event(
        db,
        persisted,
        "submit_failed",
        from_status="SUBMITTING",
        to_status="SUBMIT_FAILED",
        reason=error,
        details={
            **_audit_item_details(persisted),
            "qb_config_id": feed.qb_config_id,
            "http_status": result.get("http_status"),
            "hash_present": bool(qb_hash),
            "error": error,
        },
    )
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
        warnings: list[str] = []
        try:
            query = dict(parse_qsl(urlsplit(feed.url).query, keep_blank_values=True))
            rows_limit = _parse_count(query.get("rows"))
        except ValueError:
            rows_limit = None
        if rows_limit and len(valid) >= rows_limit:
            warning = (
                f"RSS 返回条目已达到 rows={rows_limit}，订阅窗口可能被截断"
            )
            warnings.append(warning)
            details = {"rows_limit": rows_limit, "valid_entries": len(valid)}
            last_event = (
                db.query(RssItemAuditEvent)
                .filter(
                    RssItemAuditEvent.feed_id == feed.id,
                    RssItemAuditEvent.item_id.is_(None),
                    RssItemAuditEvent.event_type == "feed_limit_reached",
                )
                .order_by(RssItemAuditEvent.id.desc())
                .first()
            )
            if not last_event or last_event.details != details:
                record_rss_item_event(
                    db,
                    None,
                    "feed_limit_reached",
                    reason=warning,
                    details=details,
                    feed_id=feed.id,
                )
            logger.warning(
                "RSS feed may be truncated | feed_id=%s rows_limit=%s valid_entries=%s",
                feed.id,
                rows_limit,
                len(valid),
            )
        feed.last_error = None
        db.commit()
        return FetchResult(entries=valid, skipped=skipped, warnings=warnings)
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
            record_rss_item_event(
                db,
                item,
                "discovered",
                to_status=item.status,
                details=_audit_item_details(item),
            )
        else:
            previous_details = _audit_item_details(item)
            item.guid = guid
            item.fingerprint = fingerprint
            item.title = entry.get("title")
            item.download_url = entry.get("download_url")
            item.published_at = entry.get("published_at")
            if "raw_data" in entry:
                refreshed_raw_data = entry.get("raw_data")
                existing_raw_data = item.raw_data
                if (
                    isinstance(existing_raw_data, dict)
                    and "mp_subscription" in existing_raw_data
                ):
                    refreshed_raw_data = (
                        dict(refreshed_raw_data)
                        if isinstance(refreshed_raw_data, dict)
                        else {}
                    )
                    refreshed_raw_data["mp_subscription"] = existing_raw_data[
                        "mp_subscription"
                    ]
                item.raw_data = refreshed_raw_data
            updated_details = _audit_item_details(item)
            if updated_details != previous_details:
                record_rss_item_event(
                    db,
                    item,
                    "source_refreshed",
                    from_status=item.status,
                    to_status=item.status,
                    details=updated_details,
                )
        items.append(item)
    return items


def poll_feed(feed: RssFeed, db: Session) -> FetchResult:
    with feed_poll_guard(feed.id):
        return _poll_feed(feed, db)


def _should_process_existing_item(item: RssItem) -> bool:
    """Return whether an RSS item may be re-evaluated or auto-submitted."""
    if str(item.qb_hash or "").strip():
        return False
    if item.status in {
        "RECOGNIZING",
        "SUBMITTING",
        "SUBMITTED",
        "CLEANED",
        "SUBMISSION_UNCERTAIN",
    }:
        return False
    if item.decision == "approve":
        return True
    if item.recheck_reason:
        return _is_due_dynamic_recheck(item)
    if _is_mp_subscription_unknown(item):
        return _is_due_dynamic_recheck(item)
    return item.decision == "pending" and not getattr(item, "recognition_data", None)


def _is_mp_subscription_unknown(item: Any) -> bool:
    return (
        getattr(item, "decision", None) == "pending"
        and "MoviePilot 订阅状态未知"
        in str(getattr(item, "decision_reason", "") or "")
    )


def _is_due_dynamic_recheck(item: RssItem, now: datetime | None = None) -> bool:
    is_mp_unknown = _is_mp_subscription_unknown(item)
    recheck_reason = getattr(item, "recheck_reason", None)
    due_at = getattr(item, "next_recheck_at", None)
    if due_at is None:
        return is_mp_unknown
    if not recheck_reason and not is_mp_unknown:
        return False
    reference = now or datetime.now()
    if due_at.tzinfo is not None and reference.tzinfo is None:
        reference = reference.replace(tzinfo=due_at.tzinfo)
    elif due_at.tzinfo is None and reference.tzinfo is not None:
        due_at = due_at.replace(tzinfo=reference.tzinfo)
    return due_at <= reference


def _is_due_uncertain_reconciliation(item: RssItem) -> bool:
    checked_at = item.last_rechecked_at
    if checked_at is None:
        return True
    return checked_at + timedelta(minutes=30) <= datetime.now(checked_at.tzinfo)


def _requeue_stale_recognitions(
    db: Session,
    feed_id: int,
    now: datetime | None = None,
) -> set[int]:
    """Return abandoned recognition claims to the RSS poll queue."""
    now = now or datetime.now()
    timeout = timedelta(minutes=_RECOGNITION_STALE_MINUTES)
    candidates = (
        db.query(RssItem)
        .filter(
            RssItem.feed_id == feed_id,
            RssItem.status == "RECOGNIZING",
            or_(RssItem.qb_hash.is_(None), RssItem.qb_hash == ""),
            RssItem.submitted_at.is_(None),
        )
        .all()
    )
    requeued: set[int] = set()
    for item in candidates:
        started_at = item.recognition_started_at or item.updated_at
        if started_at is None:
            continue
        reference = now
        if started_at.tzinfo is not None and reference.tzinfo is None:
            reference = reference.replace(tzinfo=started_at.tzinfo)
        elif started_at.tzinfo is None and reference.tzinfo is not None:
            started_at = started_at.replace(tzinfo=reference.tzinfo)
        if started_at + timeout > reference:
            continue

        version = item.recognition_version or 0
        updated = (
            db.query(RssItem)
            .filter(
                RssItem.id == item.id,
                RssItem.status == "RECOGNIZING",
                RssItem.recognition_version == version,
                or_(RssItem.qb_hash.is_(None), RssItem.qb_hash == ""),
                RssItem.submitted_at.is_(None),
            )
            .update(
                {
                    RssItem.status: "DISCOVERED",
                    RssItem.recognition_version: version + 1,
                    RssItem.recognition_started_at: None,
                    RssItem.last_error: "识别超时，已重新排队",
                    RssItem.updated_at: now,
                },
                synchronize_session=False,
            )
        )
        if updated != 1:
            continue
        record_rss_item_event(
            db,
            item,
            "recognition_requeued",
            from_status="RECOGNIZING",
            to_status="DISCOVERED",
            reason="识别超过 15 分钟，已重新排队",
            details={
                "recognition_version": version,
                "recognition_started_at": started_at.isoformat(),
            },
        )
        requeued.add(item.id)

    if requeued:
        db.commit()
        logger.warning(
            "RSS stale recognition requeued | feed_id=%s item_ids=%s timeout_minutes=%s",
            feed_id,
            sorted(requeued),
            _RECOGNITION_STALE_MINUTES,
        )
    return requeued


def _poll_feed(feed: RssFeed, db: Session) -> FetchResult:
    """Fetch, recognize, evaluate, and optionally submit pending RSS items."""
    global_rules = normalize_global_rules(load_config().get("rss_global_rules", {}))
    fetched = fetch_feed(feed, db)
    existing_ids = {
        row_id
        for (row_id,) in db.query(RssItem.id).filter(RssItem.feed_id == feed.id).all()
    }
    items = upsert_entries(db, feed, fetched.entries)
    db.commit()
    requeued_recognition_ids = _requeue_stale_recognitions(db, feed.id)
    all_items = (
        db.query(RssItem)
        .filter(RssItem.feed_id == feed.id)
        .order_by(RssItem.id.desc())
        .all()
    )
    new_items = [item for item in items if item.id not in existing_ids]
    new_item_ids = {item.id for item in new_items}
    auto_submit_enabled = (
        feed.auto_submit and normalize_filter_rules(feed.filter_rules)["mode"] == "auto"
    )
    process_items = new_items + [item for item in all_items if item.id not in new_item_ids]
    for item in process_items:
        if item.status == "SUBMISSION_UNCERTAIN":
            if _is_due_uncertain_reconciliation(item):
                reconcile_uncertain_submission(db, item)
            continue
        is_new = item.id in new_item_ids
        is_requeued = item.id in requeued_recognition_ids
        due_recheck = not is_new and _is_due_dynamic_recheck(item)
        if is_new or is_requeued:
            if item.status in {"RECOGNIZING", "SUBMITTING", "SUBMITTED", "CLEANED"}:
                continue
            enrich_item_with_detail(db, item)
            success, _error = recognize_item(
                db, item, feed.filter_rules, global_rules=global_rules
            )
            if success:
                db.refresh(item)
        else:
            if not _should_process_existing_item(item):
                continue
            if due_recheck:
                recheck_rss_item(db, item)
                db.refresh(item)
                success = True
            elif (
                auto_submit_enabled
                and item.decision == "pending"
                and not item.recognition_data
            ):
                enrich_item_with_detail(db, item)
                success, _error = recognize_item(
                    db, item, feed.filter_rules, global_rules=global_rules
                )
                if success:
                    db.refresh(item)
            elif auto_submit_enabled and item.decision == "approve":
                success = True
            else:
                continue
        if (
            success
            and auto_submit_enabled
            and item.decision == "approve"
        ):
            try:
                if normalize_filter_rules(feed.filter_rules)["free_only"]:
                    if _reject_expired_free_approval(db, item):
                        continue
                    require_free_item(item, rules=feed.filter_rules)
                submit_item(db, item, feed)
            except (SubmissionConflict, SubmissionValidationError) as exc:
                logger.warning(
                    "RSS auto-submit skipped | feed_id=%s item_id=%s error=%s",
                    feed.id,
                    item.id,
                    _safe_error(exc),
                )
        elif success and auto_submit_enabled:
            logger.info(
                "RSS auto-submit blocked by rule | feed_id=%s item_id=%s decision=%s reason=%s",
                feed.id,
                item.id,
                item.decision,
                _safe_error(item.decision_reason),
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
