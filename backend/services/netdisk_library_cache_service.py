"""网盘库响应快照的 MySQL 持久化与刷新租约。"""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from config.settings import load_config
from models import NetdiskLibrarySnapshot

logger = logging.getLogger(__name__)

DEFAULT_TTL_SECONDS = 600
DEFAULT_LEASE_SECONDS = 300


@dataclass(frozen=True)
class SnapshotRead:
    payload: dict[str, Any] | None
    from_cache: bool
    stale: bool
    refreshing: bool
    updated_at: datetime | None
    last_error: str | None
    status: str | None


def _setting_seconds(name: str, default: int) -> int:
    try:
        value = load_config().get(name)
        parsed = int(value)
        return parsed if parsed >= 0 else default
    except (TypeError, ValueError, AttributeError):
        return default


def cache_ttl_seconds() -> int:
    return _setting_seconds("netdisk_library_cache_ttl_seconds", DEFAULT_TTL_SECONDS)


def refresh_lease_seconds() -> int:
    return _setting_seconds("netdisk_library_refresh_lease_seconds", DEFAULT_LEASE_SECONDS)


def make_cache_key(
    view_type: str,
    path: str,
    include_stats: bool,
    source_root: str,
    target_root: str,
) -> str:
    """Build a stable key without relying on path characters being safe delimiters."""
    def canonical_path(value: str) -> str:
        text = str(value or "").replace("\\", "/").rstrip("/")
        return text or "/"

    return json.dumps(
        [
            str(view_type),
            canonical_path(path),
            bool(include_stats),
            canonical_path(source_root),
            canonical_path(target_root),
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _now(value: datetime | None) -> datetime:
    return value or datetime.now()


def _decode_payload(row: NetdiskLibrarySnapshot) -> dict[str, Any] | None:
    # A row is created before its first successful scan so that it can own a
    # refresh lease.  That placeholder must never be served as a real payload.
    if not row.payload or row.last_success_at is None:
        return None
    try:
        value = json.loads(row.payload)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        logger.warning("网盘库缓存 JSON 无法解析 | key=%s error=%s", row.cache_key, exc)
        return None
    return value if isinstance(value, dict) else None


def _get_row(db: Session, cache_key: str) -> NetdiskLibrarySnapshot | None:
    return (
        db.query(NetdiskLibrarySnapshot)
        .filter(NetdiskLibrarySnapshot.cache_key == cache_key)
        .one_or_none()
    )


def _create_empty_row(db: Session, cache_key: str) -> NetdiskLibrarySnapshot:
    row = NetdiskLibrarySnapshot(
        cache_key=cache_key,
        view_type="unknown",
        path="",
        include_stats=False,
        payload="",
        status="stale",
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        existing = _get_row(db, cache_key)
        if existing is None:
            raise
        return existing
    return row


def read_snapshot(
    db: Session,
    cache_key: str,
    *,
    now: datetime | None = None,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
) -> SnapshotRead:
    current = _now(now)
    row = _get_row(db, cache_key)
    if row is None:
        return SnapshotRead(None, False, False, False, None, None, None)

    payload = _decode_payload(row)
    refreshing = row.status == "refreshing" and (
        row.refreshing_until is None or row.refreshing_until > current
    )
    stale = row.status in {"stale", "failed"} or not row.last_success_at
    if row.last_success_at is not None:
        stale = stale or (current - row.last_success_at).total_seconds() >= ttl_seconds
    return SnapshotRead(
        payload=payload,
        from_cache=payload is not None,
        stale=stale,
        refreshing=refreshing,
        updated_at=row.last_success_at,
        last_error=row.last_error,
        status=row.status,
    )


def try_claim_refresh(
    db: Session,
    cache_key: str,
    *,
    now: datetime,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> str | None:
    row = _get_row(db, cache_key)
    if row is None:
        row = _create_empty_row(db, cache_key)

    refresh_token = secrets.token_hex(16)
    statement = (
        update(NetdiskLibrarySnapshot)
        .where(NetdiskLibrarySnapshot.id == row.id)
        .where(
            or_(
                NetdiskLibrarySnapshot.status != "refreshing",
                NetdiskLibrarySnapshot.refreshing_until.is_(None),
                NetdiskLibrarySnapshot.refreshing_until <= now,
            )
        )
        .values(
            status="refreshing",
            last_attempt_at=now,
            refreshing_until=now + timedelta(seconds=lease_seconds),
            refresh_token=refresh_token,
            updated_at=now,
        )
    )
    result = db.execute(statement)
    db.commit()
    return refresh_token if result.rowcount else None


def _ensure_row_from_metadata(
    db: Session,
    cache_key: str,
    metadata: dict[str, Any],
) -> NetdiskLibrarySnapshot:
    row = _get_row(db, cache_key)
    if row is not None:
        return row
    row = _create_empty_row(db, cache_key)
    row.view_type = str(metadata.get("view_type") or "unknown")
    row.path = str(metadata.get("path") or "")
    row.include_stats = bool(metadata.get("include_stats", False))
    return row


def save_snapshot_success(
    db: Session,
    cache_key: str,
    *,
    metadata: dict[str, Any],
    payload: dict[str, Any],
    now: datetime,
    refresh_token: str | None = None,
) -> bool:
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    values = {
        "view_type": str(metadata.get("view_type") or "unknown"),
        "path": str(metadata.get("path") or ""),
        "include_stats": bool(metadata.get("include_stats", False)),
        "payload": encoded,
        "status": "success",
        "last_success_at": now,
        "last_attempt_at": now,
        "refreshing_until": None,
        "refresh_token": None,
        "last_error": None,
        "content_hash": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        "updated_at": now,
    }
    if refresh_token is not None:
        statement = (
            update(NetdiskLibrarySnapshot)
            .where(NetdiskLibrarySnapshot.cache_key == cache_key)
            .where(NetdiskLibrarySnapshot.status == "refreshing")
            .where(NetdiskLibrarySnapshot.refresh_token == refresh_token)
            .where(NetdiskLibrarySnapshot.refreshing_until > now)
            .values(**values)
        )
        result = db.execute(statement)
        db.commit()
        return bool(result.rowcount)

    row = _ensure_row_from_metadata(db, cache_key, metadata)
    if row is None:
        return False
    for field, value in values.items():
        setattr(row, field, value)
    db.commit()
    return True


def save_snapshot_failure(
    db: Session,
    cache_key: str,
    *,
    error: str,
    now: datetime,
    refresh_token: str | None = None,
) -> bool:
    if refresh_token is not None:
        statement = (
            update(NetdiskLibrarySnapshot)
            .where(NetdiskLibrarySnapshot.cache_key == cache_key)
            .where(NetdiskLibrarySnapshot.status == "refreshing")
            .where(NetdiskLibrarySnapshot.refresh_token == refresh_token)
            .where(NetdiskLibrarySnapshot.refreshing_until > now)
            .values(
                status="failed",
                last_attempt_at=now,
                refreshing_until=None,
                refresh_token=None,
                last_error=str(error),
                updated_at=now,
            )
        )
        result = db.execute(statement)
        db.commit()
        return bool(result.rowcount)

    row = _get_row(db, cache_key)
    if row is None:
        row = _create_empty_row(db, cache_key)
    if row is None:
        return False
    row.status = "failed"
    row.last_attempt_at = now
    row.refreshing_until = None
    row.refresh_token = None
    row.last_error = str(error)
    row.updated_at = now
    db.commit()
    return True


def invalidate_snapshots(
    db: Session,
    *,
    source_paths: list[str],
    source_root: str,
) -> int:
    normalized_paths = [str(path).rstrip("/") or "/" for path in source_paths]
    root = str(source_root).rstrip("/") or "/"
    changed = 0
    for row in db.query(NetdiskLibrarySnapshot).all():
        if row.view_type == "media":
            affected = True
        else:
            row_path = str(row.path or "").rstrip("/") or "/"
            affected = any(
                source == row_path
                or source.startswith(row_path.rstrip("/") + "/")
                or row_path.startswith(source.rstrip("/") + "/")
                for source in normalized_paths
            )
            affected = affected or row_path == root
        if not affected:
            continue
        row.status = "stale"
        row.refreshing_until = None
        row.refresh_token = None
        row.last_error = None
        changed += 1
    if changed:
        db.commit()
    return changed
