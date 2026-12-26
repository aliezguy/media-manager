from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import sessionmaker

from database import Base
from models import NetdiskLibrarySnapshot
from services.netdisk_library_cache_service import (
    make_cache_key,
    read_snapshot,
    save_snapshot_failure,
    save_snapshot_success,
    try_claim_refresh,
)


NOW = datetime(2026, 9, 28, 12, 0, 0)


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


def test_snapshot_round_trips_unicode_payload(db_session):
    key = make_cache_key(
        "media",
        "/12345678/网盘库",
        True,
        "/12345678/网盘库",
        "/12345678/emby库",
    )
    payload = {"items": [{"name": "兰香如故", "category": "国产剧"}]}

    save_snapshot_success(
        db_session,
        key,
        metadata={"view_type": "media", "path": "/12345678/网盘库"},
        payload=payload,
        now=NOW,
    )
    result = read_snapshot(db_session, key, now=NOW, ttl_seconds=600)

    assert result.payload == payload
    assert result.from_cache is True
    assert result.stale is False
    assert result.last_error is None


def test_claim_refresh_allows_one_active_lease(db_session):
    key = "media|root|1"
    save_snapshot_success(
        db_session,
        key,
        metadata={"view_type": "media", "path": "/"},
        payload={"items": []},
        now=NOW,
    )

    first_token = try_claim_refresh(db_session, key, now=NOW, lease_seconds=300)
    assert first_token
    assert try_claim_refresh(db_session, key, now=NOW, lease_seconds=300) is None
    assert try_claim_refresh(
        db_session,
        key,
        now=NOW + timedelta(seconds=301),
        lease_seconds=300,
    )


def test_failure_keeps_existing_payload(db_session):
    key = "directory|root|1"
    save_snapshot_success(
        db_session,
        key,
        metadata={"view_type": "directory", "path": "/root"},
        payload={"items": [1]},
        now=NOW,
    )
    save_snapshot_failure(
        db_session,
        key,
        error="CD2 timeout",
        now=NOW + timedelta(seconds=1),
    )

    result = read_snapshot(db_session, key, now=NOW + timedelta(seconds=2), ttl_seconds=0)

    assert result.payload == {"items": [1]}
    assert result.last_error == "CD2 timeout"
    assert result.status == "failed"


def test_first_failure_does_not_create_servable_payload(db_session):
    key = "directory|first-failure|1"
    try_claim_refresh(db_session, key, now=NOW, lease_seconds=300)

    save_snapshot_failure(
        db_session,
        key,
        error="CD2 timeout",
        now=NOW + timedelta(seconds=1),
    )

    result = read_snapshot(db_session, key, now=NOW + timedelta(seconds=2))

    assert result.payload is None
    assert result.from_cache is False
    assert result.status == "failed"


def test_invalidated_refresh_cannot_overwrite_newer_state(db_session):
    key = "directory|invalidated|1"
    save_snapshot_success(
        db_session,
        key,
        metadata={"view_type": "directory", "path": "/root"},
        payload={"items": [{"name": "旧数据"}]},
        now=NOW,
    )
    refresh_token = try_claim_refresh(
        db_session,
        key,
        now=NOW + timedelta(seconds=1),
        lease_seconds=300,
    )
    assert refresh_token

    from services.netdisk_library_cache_service import invalidate_snapshots

    invalidate_snapshots(
        db_session,
        source_paths=["/root/new"],
        source_root="/root",
    )

    saved = save_snapshot_success(
        db_session,
        key,
        metadata={"view_type": "directory", "path": "/root"},
        payload={"items": [{"name": "过期刷新结果"}]},
        now=NOW + timedelta(seconds=2),
        refresh_token=refresh_token,
    )

    result = read_snapshot(db_session, key, now=NOW + timedelta(seconds=2))

    assert saved is False
    assert result.payload == {"items": [{"name": "旧数据"}]}
    assert result.status == "stale"


def test_mysql_payload_uses_longtext_variant():
    column = NetdiskLibrarySnapshot.__table__.c.payload

    assert column.type.dialect_impl(mysql.dialect()).__class__.__name__ == "LONGTEXT"
