from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from database import Base
from models import RssFeed, RssItem, RssReleaseGroupLock
from services import episode_completeness_service as service


@pytest.fixture
def db_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def _tmdb_episodes(monkeypatch, episodes):
    monkeypatch.setattr(
        service.tmdb_service,
        "get_tmdb_season_episodes",
        lambda tmdb_id, season: {
            "available": True,
            "episodes": [
                {"episode_number": number, "name": f"第 {number} 集", "air_date": "2026-01-01"}
                for number in episodes
            ],
            "updated_at": "2026-10-10T00:00:00+00:00",
            "error": None,
        },
    )


def _library(monkeypatch, source_versions=None, *, target_versions=None, cache_stale=False, target_available=True):
    source_versions = source_versions or {}
    summaries = []
    for season, versions in source_versions.items():
        summaries.append({"season_number": season, "versions": versions})
    monkeypatch.setattr(
        service.netdisk_library_service,
        "list_netdisk_media_library",
        lambda **_kwargs: {
            "cache": {
                "status": "success" if not cache_stale else "failed",
                "stale": cache_stale,
                "updated_at": "2026-10-10T00:00:00",
                "last_error": "CD2 unavailable" if cache_stale else None,
            },
            "items": [{
                "fullPathName": "/netdisk/Show {tmdb=274054}",
                "targetPath": "/emby/Show {tmdb=274054}",
                "media": {"tmdb_id": 274054, "season_summaries": summaries},
            }],
        },
    )
    target_versions = target_versions or {}
    target_summaries = [
        {"season_number": season, "versions": versions}
        for season, versions in target_versions.items()
    ]
    monkeypatch.setattr(
        service.netdisk_library_service,
        "read_emby_target_season_summaries",
        lambda _path: {
            "available": target_available,
            "season_summaries": target_summaries if target_available else [],
            "updated_at": "2026-10-10T00:00:00" if target_available else None,
            "error": None if target_available else "Emby target unavailable",
        },
    )


def _add_item(db, feed, *, title, episodes, status="RECOGNIZED", decision="pending", qb_hash=None):
    item = RssItem(
        feed_id=feed.id,
        guid=title,
        fingerprint=(title.encode().hex() * 8)[:64],
        title=title,
        tmdb_id=274054,
        season_number=1,
        episode_numbers=episodes,
        status=status,
        decision=decision,
        qb_hash=qb_hash,
        created_at=datetime(2026, 10, 9),
        updated_at=datetime(2026, 10, 10),
    )
    db.add(item)
    db.flush()
    return item


def test_completeness_combines_rss_qb_netdisk_and_emby_evidence(monkeypatch, db_session):
    feed = RssFeed(name="测试", url="https://example.invalid/rss", qb_config_id="qb-test")
    db_session.add(feed)
    db_session.flush()
    _add_item(db_session, feed, title="Show.S01E01", episodes=[1])
    _add_item(db_session, feed, title="Show.S01E02", episodes=[2], status="SUBMITTED", decision="approve", qb_hash="abc123")
    db_session.commit()

    _tmdb_episodes(monkeypatch, [1, 2, 3, 4])
    _library(monkeypatch, {
        1: [
            {"label": "DV", "episode_numbers": [3]},
            {"label": "HDR", "episode_numbers": [3]},
        ]
    }, target_versions={})
    monkeypatch.setattr(
        service.qb_service,
        "get_torrent_episode_data",
        lambda *_args: {
            "available": True,
            "torrent": {"name": "Show.S01E02", "progress": 1.0, "state": "completed"},
            "files": [{"name": "Show.S01E02.mkv", "progress": 1.0}],
            "error": None,
        },
    )

    result = service.episode_completeness(db_session, 274054, 1)

    episodes = {episode["episode_number"]: episode for episode in result["seasons"][0]["episodes"]}
    assert result["status"] == "incomplete"
    assert episodes[1]["state"] == "candidate_pending_review"
    assert episodes[2]["state"] == "qb_completed"
    assert episodes[3]["state"] == "netdisk_waiting_move"
    assert episodes[4]["state"] == "missing"
    assert "本地历史未发现候选" in episodes[4]["reason"]
    assert result["seasons"][0]["missing_episode_numbers"] == [4]


def test_locked_group_gap_is_visible_even_when_other_group_has_episode(monkeypatch, db_session):
    feed = RssFeed(name="测试", url="https://example.invalid/rss", qb_config_id="qb-test")
    db_session.add(feed)
    db_session.flush()
    first = _add_item(db_session, feed, title="Show.S01E01.2160p.DV-ADWeb", episodes=[1], status="CLEANED", qb_hash="AD-HASH")
    _add_item(db_session, feed, title="Show.S01E02.2160p.DV-HHWEB", episodes=[2])
    db_session.add(RssReleaseGroupLock(
        tmdb_id=274054, season_number=1, version_key="DV",
        release_group="ADWeb", item_id=first.id, state="SUBMITTED",
    ))
    db_session.commit()
    _tmdb_episodes(monkeypatch, [1, 2])
    _library(monkeypatch, {1: [{
        "label": "DV", "episode_numbers": [1, 2], "group_scan_complete": True,
        "groups": [
            {"name": "ADWeb", "episode_numbers": [1]},
            {"name": "HHWEB", "episode_numbers": [2]},
        ],
    }]})
    monkeypatch.setattr(service.qb_service, "get_torrent_episode_data", lambda *_args: {
        "available": True, "torrent": None, "files": [], "error": None,
    })

    season = service.episode_completeness(db_session, 274054, 1)["seasons"][0]

    assert season["missing_episode_numbers"] == []
    assert season["group_tracks"][0]["release_group"] == "ADWeb"
    assert season["group_tracks"][0]["missing_episode_numbers"] == [2]
    assert [row["state"] for row in season["group_tracks"][0]["episodes"]] == [
        "netdisk_waiting_move", "missing",
    ]


def test_web_dl_normal_label_counts_for_locked_normal_group(monkeypatch, db_session):
    db_session.add(RssReleaseGroupLock(
        tmdb_id=274054, season_number=1, version_key="NORMAL",
        release_group="ADWeb", item_id=1, state="SUBMITTED",
    ))
    db_session.commit()
    _tmdb_episodes(monkeypatch, [1])
    _library(monkeypatch, {1: [{
        "label": "普通版", "episode_numbers": [1], "group_scan_complete": True,
        "groups": [{"name": "ADWeb", "episode_numbers": [1]}],
    }]})

    track = service.episode_completeness(db_session, 274054, 1)["seasons"][0]["group_tracks"][0]

    assert track["missing_episode_numbers"] == []
    assert track["episodes"][0]["state"] == "netdisk_waiting_move"


def test_locked_group_does_not_claim_missing_from_legacy_group_summary(monkeypatch, db_session):
    first = RssReleaseGroupLock(
        tmdb_id=274054, season_number=1, version_key="DV",
        release_group="ADWeb", item_id=1, state="SUBMITTED",
    )
    db_session.add(first)
    db_session.commit()
    _tmdb_episodes(monkeypatch, [1])
    _library(monkeypatch, {1: [{"label": "DV", "episode_numbers": [1]}]})

    track = service.episode_completeness(db_session, 274054, 1)["seasons"][0]["group_tracks"][0]

    assert track["status"] == "unknown"
    assert track["missing_episode_numbers"] == []


def test_unavailable_qb_or_library_sources_never_confirm_missing(monkeypatch, db_session):
    feed = RssFeed(name="测试", url="https://example.invalid/rss", qb_config_id="qb-test")
    db_session.add(feed)
    db_session.flush()
    _add_item(db_session, feed, title="Show.S01E01", episodes=[1], status="SUBMITTED", qb_hash="abc123")
    db_session.commit()

    _tmdb_episodes(monkeypatch, [1, 2])
    _library(monkeypatch, cache_stale=True, target_available=False)
    monkeypatch.setattr(
        service.qb_service,
        "get_torrent_episode_data",
        lambda *_args: {"available": False, "torrent": None, "files": [], "error": "qB offline"},
    )

    result = service.episode_completeness(db_session, 274054, 1)

    assert result["status"] == "unknown"
    assert [episode["state"] for episode in result["seasons"][0]["episodes"]] == [
        "unknown",
        "unknown",
    ]
    assert result["seasons"][0]["missing_episode_numbers"] == []
    assert result["seasons"][0]["sources"]["qb"]["available"] is False
    assert result["seasons"][0]["sources"]["netdisk"]["available"] is False


def test_duplicate_tmdb_folders_merge_source_and_target_episodes(monkeypatch, db_session):
    _tmdb_episodes(monkeypatch, [1, 2, 3])
    monkeypatch.setattr(
        service.netdisk_library_service,
        "list_netdisk_media_library",
        lambda **_kwargs: {
            "cache": {"status": "success", "stale": False, "updated_at": "2026-10-10T00:00:00", "last_error": None},
            "items": [
                {
                    "fullPathName": "/netdisk/a",
                    "targetPath": "/emby/a",
                    "media": {"tmdb_id": 274054, "season_summaries": [{"season_number": 1, "versions": [{"label": "DV", "episode_numbers": [1]}]}]},
                },
                {
                    "fullPathName": "/netdisk/b",
                    "targetPath": "/emby/b",
                    "media": {"tmdb_id": 274054, "season_summaries": [{"season_number": 1, "versions": [{"label": "HDR", "episode_numbers": [2]}]}]},
                },
            ],
        },
    )
    monkeypatch.setattr(
        service.netdisk_library_service,
        "read_emby_target_season_summaries",
        lambda path: {
            "available": True,
            "season_summaries": [{"season_number": 1, "versions": [{"label": "未标注", "episode_numbers": [3] if path.endswith("/b") else []}]}],
            "updated_at": "2026-10-10T00:00:00",
            "error": None,
        },
    )

    result = service.episode_completeness(db_session, 274054, 1)

    assert result["status"] == "complete"
    assert [episode["state"] for episode in result["seasons"][0]["episodes"]] == [
        "netdisk_waiting_move",
        "netdisk_waiting_move",
        "in_emby",
    ]


def test_qb_season_pack_expands_file_ranges_and_keeps_one_episode_per_number(monkeypatch, db_session):
    feed = RssFeed(name="测试", url="https://example.invalid/rss", qb_config_id="qb-test")
    db_session.add(feed)
    db_session.flush()
    _add_item(db_session, feed, title="Show.S01E01-E03", episodes=[1, 2, 3], status="SUBMITTED", qb_hash="pack123")
    db_session.commit()

    _tmdb_episodes(monkeypatch, [1, 2, 3, 4])
    _library(monkeypatch)
    monkeypatch.setattr(
        service.qb_service,
        "get_torrent_episode_data",
        lambda *_args: {
            "available": True,
            "torrent": {"name": "Show Season 1 pack", "progress": 0.5, "state": "downloading"},
            "files": [{"name": "Show.S01E01-E03.mkv", "progress": 0.5}],
            "error": None,
        },
    )

    result = service.episode_completeness(db_session, 274054, 1)

    episodes = result["seasons"][0]["episodes"]
    assert [episode["state"] for episode in episodes] == [
        "qb_downloading",
        "qb_downloading",
        "qb_downloading",
        "missing",
    ]
    assert result["seasons"][0]["expected_episode_count"] == 4


def test_tmdb_failure_returns_unknown_instead_of_empty_missing_list(monkeypatch, db_session):
    monkeypatch.setattr(
        service.tmdb_service,
        "get_tmdb_season_episodes",
        lambda *_args: {"available": False, "episodes": [], "updated_at": None, "error": "TMDB unavailable"},
    )
    _library(monkeypatch)

    result = service.episode_completeness(db_session, 274054, 1)

    assert result["status"] == "unknown"
    assert result["seasons"][0]["status"] == "unknown"
    assert result["seasons"][0]["missing_episode_numbers"] == []


def test_legacy_rss_locator_is_read_from_recognition_payload(db_session):
    feed = RssFeed(name="旧订阅", url="https://example.invalid/rss")
    db_session.add(feed)
    db_session.flush()
    item = RssItem(
        feed_id=feed.id,
        guid="legacy-episode",
        fingerprint="f" * 64,
        title="Show.S01E02.1080p.WEB-DL",
        tmdb_id=None,
        season_number=None,
        episode_numbers=None,
        recognition_data={"raw": {"meta_info": {"tmdb_id": 274054, "season": 1}}},
        status="RECOGNIZED",
        decision="reject",
        decision_reason="做种人数不足",
    )
    db_session.add(item)
    db_session.commit()

    rss_evidence, _, _, _ = service._read_rss_evidence(db_session, 274054, {1})

    assert rss_evidence[(1, 2)][0]["item_id"] == item.id
    assert rss_evidence[(1, 2)][0]["decision"] == "reject"


def test_unparsed_season_pack_is_unknown_not_confirmed_missing(monkeypatch, db_session):
    feed = RssFeed(name="季包 RSS", url="https://example.invalid/rss")
    db_session.add(feed)
    db_session.flush()
    _add_item(
        db_session,
        feed,
        title="Show Season 1 Complete Pack",
        episodes=[],
        status="RECOGNIZED",
        decision="pending",
    )
    db_session.commit()
    _tmdb_episodes(monkeypatch, [1, 2, 3])
    _library(monkeypatch)

    result = service.episode_completeness(db_session, 274054, 1)

    assert result["status"] == "unknown"
    assert result["seasons"][0]["missing_episode_numbers"] == []
    assert all(episode["state"] == "unknown" for episode in result["seasons"][0]["episodes"])
    assert result["seasons"][0]["unmapped_candidates"][0]["source"] == "rss"


def test_unparsed_qb_season_pack_does_not_guess_episodes(monkeypatch, db_session):
    feed = RssFeed(name="季包 RSS", url="https://example.invalid/rss", qb_config_id="qb-test")
    db_session.add(feed)
    db_session.flush()
    _add_item(
        db_session,
        feed,
        title="Show Season 1 Complete Pack",
        episodes=[],
        status="SUBMITTED",
        decision="approve",
        qb_hash="pack123",
    )
    db_session.commit()
    _tmdb_episodes(monkeypatch, [1, 2, 3])
    _library(monkeypatch)
    monkeypatch.setattr(
        service.qb_service,
        "get_torrent_episode_data",
        lambda *_args: {
            "available": True,
            "torrent": {"name": "Show Season 1 pack", "progress": 1.0, "state": "completed"},
            "files": [{"name": "segment-a.mkv", "progress": 1.0}],
            "error": None,
        },
    )

    result = service.episode_completeness(db_session, 274054, 1)

    assert result["status"] == "unknown"
    assert result["seasons"][0]["missing_episode_numbers"] == []
    assert all(episode["state"] == "unknown" for episode in result["seasons"][0]["episodes"])
    assert any(candidate["source"] == "qb" for candidate in result["seasons"][0]["unmapped_candidates"])


def test_tmdb_all_season_mode_excludes_specials(monkeypatch, db_session):
    calls = []
    monkeypatch.setattr(
        service.tmdb_service,
        "get_tmdb_info",
        lambda *_args: {"seasons": [
            {"season_number": 0},
            {"season_number": 1},
            {"season_number": 2},
        ]},
    )
    monkeypatch.setattr(
        service.tmdb_service,
        "get_tmdb_season_episodes",
        lambda _tmdb, season: calls.append(season) or {
            "available": True,
            "episodes": [{"episode_number": 1, "name": f"S{season}E01", "air_date": "2026-01-01"}],
            "updated_at": "2026-10-10T00:00:00+00:00",
            "error": None,
        },
    )
    _library(monkeypatch)

    result = service.episode_completeness(db_session, 274054)

    assert calls == [1, 2]
    assert [season["season_number"] for season in result["seasons"]] == [1, 2]


def test_zhiruanliunian_sample_reports_seven_missing_episodes(monkeypatch, db_session):
    present = [*range(1, 9), 13, 14, 15, 19, 20, 21, 22, 23, 24]
    feed = RssFeed(name="染指流年", url="https://example.invalid/rss", qb_config_id="qb-test")
    db_session.add(feed)
    db_session.flush()
    for episode_number in present:
        _add_item(
            db_session,
            feed,
            title=f"Ran.S01E{episode_number:02d}",
            episodes=[episode_number],
            status="SUBMITTED",
            decision="approve",
            qb_hash=f"HASH{episode_number:02d}",
        )
    db_session.commit()

    _tmdb_episodes(monkeypatch, list(range(1, 25)))
    _library(monkeypatch, {
        1: [
            {"label": "1080p", "episode_numbers": present},
            {"label": "DV", "episode_numbers": present[:5]},
        ]
    })
    monkeypatch.setattr(
        service.qb_service,
        "get_torrent_episode_data",
        lambda _config_id, torrent_hash: {
            "available": True,
            "torrent": {"name": f"Ran.S01E{torrent_hash[-2:]}", "progress": 1.0, "state": "completed"},
            "files": [{"name": f"Ran.S01E{torrent_hash[-2:]}.mkv", "progress": 1.0}],
            "error": None,
        },
    )

    result = service.episode_completeness(db_session, 274054, 1)

    expected_missing = [9, 10, 11, 12, 16, 17, 18]
    episodes = {entry["episode_number"]: entry for entry in result["seasons"][0]["episodes"]}
    assert result["status"] == "incomplete"
    assert result["seasons"][0]["expected_episode_count"] == 24
    assert result["seasons"][0]["missing_episode_numbers"] == expected_missing
    assert all(episodes[number]["state"] == "netdisk_waiting_move" for number in present)
    assert all(episodes[number]["state"] == "missing" for number in expected_missing)
    assert all("本地历史未发现候选" in episodes[number]["reason"] for number in expected_missing)
    assert len(episodes[1]["evidence"]) >= 4
