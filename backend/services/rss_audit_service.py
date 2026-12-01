"""Safe append-only audit events for RSS processing."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy.orm import Session

from models import RssItemAuditEvent


_SECRET_KEY_PARTS = (
    "passkey",
    "token",
    "password",
    "cookie",
    "authorization",
    "apikey",
    "secret",
)
_SECRET_TEXT_RE = re.compile(
    r"(?i)\b(passkey|access[_-]?token|token|password|cookie|authorization|api[_-]?key)"
    r"(\s*[:=]\s*)((?:Bearer\s+)?)([^\s,;&]+)"
)
_HTML_RE = re.compile(r"(?is)<!doctype\s+html|<html\b|<body\b")


def _safe_audit_text(value: str) -> str | None:
    if _HTML_RE.search(value):
        return None
    value = _SECRET_TEXT_RE.sub(r"\1\2\3***", value)
    parts = urlsplit(value)
    if parts.scheme and parts.netloc and parts.query:
        query = []
        for key, val in parse_qsl(parts.query, keep_blank_values=True):
            normalized = key.lower().replace("_", "").replace("-", "")
            query.append((key, "***" if any(part in normalized for part in _SECRET_KEY_PARTS) else val))
        value = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
    return value[:1024]


def sanitize_rss_audit_value(value: Any, *, key: str | None = None) -> Any:
    """Remove credentials and full HTML before persisting or returning event data."""
    if key:
        normalized = re.sub(r"[^a-z0-9]", "", key.lower())
        if any(part in normalized for part in _SECRET_KEY_PARTS):
            return None
        if normalized in {"html", "rawhtml", "responsebody", "pagehtml", "htmlbody"}:
            return None
    if isinstance(value, dict):
        return {
            str(child_key): cleaned
            for child_key, child_value in list(value.items())[:100]
            if (cleaned := sanitize_rss_audit_value(child_value, key=str(child_key))) is not None
        }
    if isinstance(value, (list, tuple)):
        return [
            cleaned
            for child in list(value)[:50]
            if (cleaned := sanitize_rss_audit_value(child)) is not None
        ]
    if isinstance(value, str):
        return _safe_audit_text(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _safe_audit_text(str(value))


def record_rss_item_event(
    db: Session,
    item: Any,
    event_type: str,
    *,
    from_status: str | None = None,
    to_status: str | None = None,
    reason: str | None = None,
    details: Any = None,
    feed_id: int | None = None,
) -> RssItemAuditEvent:
    """Add one sanitized event to the caller's transaction without committing it."""
    item_id = getattr(item, "id", None) if item is not None else None
    if item is not None:
        feed_id = feed_id or getattr(item, "feed_id", None)
    if feed_id is None:
        raise ValueError("feed_id is required for feed-level RSS events")
    event = RssItemAuditEvent(
        feed_id=int(feed_id),
        item_id=int(item_id) if item_id is not None else None,
        event_type=str(event_type or "event")[:64],
        from_status=str(from_status)[:64] if from_status is not None else None,
        to_status=str(to_status)[:64] if to_status is not None else None,
        reason=sanitize_rss_audit_value(reason) if reason is not None else None,
        details=sanitize_rss_audit_value(details),
        created_at=datetime.now(),
    )
    db.add(event)
    return event


def list_rss_item_events(db: Session, item_id: int) -> list[RssItemAuditEvent]:
    return (
        db.query(RssItemAuditEvent)
        .filter(RssItemAuditEvent.item_id == item_id)
        .order_by(RssItemAuditEvent.created_at.asc(), RssItemAuditEvent.id.asc())
        .all()
    )
