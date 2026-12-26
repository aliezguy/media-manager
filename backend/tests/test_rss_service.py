"""RSS/Atom parsing, safe diagnostics, and idempotent persistence tests."""
import os
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
import requests
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
from models import RssFeed, RssItem, RssItemAuditEvent
from services import rss_service


RSS_DOCUMENT = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Tracker</title>
  <item>
    <guid>rss-guid-1</guid><title>Magnet release</title>
    <pubDate>Sat, 20 Sep 2025 08:30:00 GMT</pubDate>
    <link>https://tracker.test/details/1</link>
    <enclosure url="https://tracker.test/file.torrent?passkey=enclosure-secret" type="application/x-bittorrent" />
    <link>magnet:?xt=urn:btih:ABCDEF&amp;dn=Release</link>
  </item>
  <item>
    <guid>rss-guid-2</guid><title>Enclosure release</title>
    <link>https://tracker.test/details/2</link>
    <enclosure url="https://tracker.test/file.torrent?passkey=download-secret" type="application/x-bittorrent" />
  </item>
  <item>
    <title>Ordinary link release</title>
    <link>https://tracker.test/download?id=3</link>
  </item>
  <item><guid>skip-no-title</guid><link>https://tracker.test/download?id=4&amp;passkey=hidden</link></item>
  <item><guid>skip-no-link</guid><title>No link</title></item>
</channel></rss>"""


ATOM_DOCUMENT = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Atom Tracker</title>
  <entry>
    <id>tag:tracker.test,2025:item-1</id><title>Atom release</title>
    <updated>2025-09-20T08:30:00Z</updated>
    <link rel="alternate" href="https://tracker.test/details/atom" />
    <link rel="enclosure" type="application/x-bittorrent" href="https://tracker.test/atom.torrent?token=secret" />
  </entry>
</feed>"""


RSS_SIZE_DOCUMENT = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Tracker</title>
  <item>
    <guid>size-guid-1</guid><title>Release 4.2 GB</title>
    <link>https://tracker.test/details/size-1</link>
    <enclosure url="https://tracker.test/size-1.torrent" type="application/x-bittorrent" length="4500000000" />
  </item>
  <item>
    <guid>size-guid-2</guid><title>Release</title>
    <description>Video size: 1.5 GiB</description>
    <link>https://tracker.test/details/size-2</link>
  </item>
</channel></rss>"""


FREE_RSS_DOCUMENT = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Tracker</title>
  <item>
    <guid>free-guid-1</guid><title>Free release</title>
    <description>FREELEECH until 2099-09-22 00:00:00</description>
    <freeleech>true</freeleech>
    <free_until>2099-09-22T00:00:00+08:00</free_until>
    <link>https://tracker.test/details/free</link>
    <enclosure url="https://tracker.test/free.torrent?passkey=download-secret" type="application/x-bittorrent" />
  </item>
</channel></rss>"""


class FakeResponse:
    def __init__(self, status_code=200, content=b"", headers=None, text=None):
        self.status_code = status_code
        self.content = content
        self.headers = headers or {}
        self.text = text if text is not None else content.decode("utf-8", errors="replace")


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _feed(db_session, **values):
    feed_values = {
        "name": "Tracker",
        "url": "https://tracker.test/rss?passkey=feed-secret",
        **values,
    }
    feed = RssFeed(**feed_values)
    db_session.add(feed)
    db_session.commit()
    return feed


def test_parse_rss_selects_magnet_then_torrent_enclosure_then_link():
    entries = rss_service.parse_feed_document(RSS_DOCUMENT)

    assert [entry["download_url"] for entry in entries[:3]] == [
        "magnet:?xt=urn:btih:ABCDEF&dn=Release",
        "https://tracker.test/file.torrent?passkey=download-secret",
        "https://tracker.test/download?id=3",
    ]
    assert entries[0]["guid"] == "rss-guid-1"
    assert entries[0]["published_at"] == datetime(2025, 9, 20, 8, 30)
    assert entries[2]["guid"] is None


def test_parse_rss_prefers_non_extension_torrent_enclosure_over_detail_page():
    document = b'''<?xml version="1.0"?>
    <rss version="2.0"><channel><item>
      <guid>download-endpoint</guid><title>Download endpoint</title>
      <link>https://tracker.test/details.php?id=7</link>
      <enclosure url="https://tracker.test/download.php?id=7&amp;passkey=secret"
                 type="application/x-bittorrent" />
    </item></channel></rss>'''

    entries = rss_service.parse_feed_document(document)

    assert entries[0]["download_url"] == "https://tracker.test/download.php?id=7&passkey=secret"


def test_parse_rss_extracts_swarm_counts_from_feed_fields():
    entries = rss_service.parse_feed_document(
        '''<?xml version="1.0"?><rss><channel><item>
        <guid>swarm-guid</guid><title>Example</title>
        <link>https://tracker.test/details/swarm</link>
        <seeders>12</seeders><leechers>3</leechers><completed>45</completed>
        </item></channel></rss>'''
    )

    assert entries[0]["raw_data"]["swarm_info"] == {
        "seeders": 12,
        "leechers": 3,
        "completed": 45,
        "source": "rss",
    }


def test_parse_rss_persists_release_version_info_from_title():
    entries = rss_service.parse_feed_document(
        '''<?xml version="1.0"?><rss><channel><item>
        <guid>release-info-guid</guid>
        <title>Example Show S01E01 2160p HDR10+ DV WEB-DL H.265 HQ 中字</title>
        <link>https://tracker.test/details/release-info</link>
        </item></channel></rss>'''.encode()
    )

    info = entries[0]["raw_data"]["release_info"]
    assert info["resolution"] == "2160p"
    assert info["source"] == "WEB-DL"
    assert info["video_codec"] == "H.265"
    assert info["hdr"] == ["HDR10+", "Dolby Vision"]
    assert "HQ" in info["quality_tags"]


def test_parse_atom_supports_id_updated_and_enclosure():
    entry = rss_service.parse_feed_document(ATOM_DOCUMENT)[0]

    assert entry["guid"] == "tag:tracker.test,2025:item-1"
    assert entry["title"] == "Atom release"
    assert entry["published_at"] == datetime(2025, 9, 20, 8, 30)
    assert entry["download_url"] == "https://tracker.test/atom.torrent?token=secret"


def test_parse_rss_preserves_video_size_from_enclosure_and_text():
    entries = rss_service.parse_feed_document(RSS_SIZE_DOCUMENT)

    assert entries[0]["raw_data"]["size_bytes"] == 4_500_000_000
    assert entries[0]["raw_data"]["size_text"] is None
    assert entries[1]["raw_data"]["size_bytes"] == 1_610_612_736
    assert entries[1]["raw_data"]["size_text"] == "1.5 GiB"


def test_parse_rss_uses_unknown_size_when_feed_has_no_size():
    entry = rss_service.parse_feed_document(ATOM_DOCUMENT)[0]

    assert entry["raw_data"]["size_bytes"] is None
    assert entry["raw_data"]["size_text"] is None


def test_enrich_entries_with_detail_fills_unknown_free_and_size(monkeypatch):
    observed = []

    def fake_fetch(detail_url):
        observed.append(detail_url)
        return {
            "recognized": True,
            "free_info": {
                "status": "free",
                "free_until": "2026-09-23T08:45:17+08:00",
                "remaining_seconds": 85517,
                "discount_percent": 100,
                "source": "mp_detail",
            },
            "swarm_info": {
                "seeders": 12,
                "leechers": 3,
                "completed": 45,
                "source": "mp_detail",
            },
            "size_text": "1.38 GiB",
            "detail_fetch": {"status": "ok", "http_status": 200, "site_id": 1},
        }

    monkeypatch.setattr(rss_service, "fetch_detail_metadata", fake_fetch)
    entries = [
        {
            "title": "Unknown release",
            "download_url": "https://audiences.me/download/1.torrent",
            "raw_data": {
                "link": "https://audiences.me/details.php?id=1",
                "free_info": rss_service.extract_free_info({"title": "Unknown"}),
                "size_bytes": None,
                "size_text": None,
            },
        }
    ]

    result = rss_service.enrich_entries_with_detail(entries)

    assert observed == ["https://audiences.me/details.php?id=1"]
    assert result[0]["raw_data"]["free_info"]["status"] == "free"
    assert result[0]["raw_data"]["swarm_info"]["seeders"] == 12
    assert result[0]["raw_data"]["size_text"] == "1.38 GiB"
    assert result[0]["raw_data"]["detail_fetch"]["http_status"] == 200


def test_enrich_entries_with_detail_preserves_rss_values(monkeypatch):
    called = []
    monkeypatch.setattr(
        rss_service,
        "fetch_detail_metadata",
        lambda detail_url: called.append(detail_url),
    )
    entry = {
        "title": "RSS free release",
        "download_url": "https://audiences.me/download/2.torrent",
        "raw_data": {
            "link": "https://audiences.me/details.php?id=2",
            "free_info": {
                "status": "free",
                "free_until": "2026-09-23T00:00:00+08:00",
                "remaining_seconds": 3600,
                "discount_percent": 100,
                "source": "field",
            },
            "size_bytes": 4_500_000_000,
            "size_text": None,
            "swarm_info": {"seeders": 12, "leechers": 3, "completed": 45, "source": "rss"},
        },
    }

    rss_service.enrich_entries_with_detail([entry])

    assert called == []
    assert entry["raw_data"]["size_bytes"] == 4_500_000_000
    assert entry["raw_data"]["free_info"]["source"] == "field"


def test_enrich_item_with_detail_fetches_missing_swarm_for_known_free_item(
    monkeypatch, db_session
):
    feed = _feed(db_session)
    item = RssItem(
        feed_id=feed.id,
        guid="known-free-missing-swarm",
        fingerprint="i" * 64,
        title="Known free release",
        download_url="https://tracker.test/release.torrent",
        raw_data={
            "link": "https://tracker.test/details/known-free",
            "free_info": {"status": "free", "free_until": "2099-01-01T00:00:00+00:00"},
        },
    )
    db_session.add(item)
    db_session.commit()

    monkeypatch.setattr(
        rss_service,
        "fetch_detail_metadata",
        lambda detail_url: {
            "free_info": {"status": "free", "source": "mp_detail"},
            "swarm_info": {
                "seeders": 12,
                "leechers": 3,
                "completed": 45,
                "source": "mp_detail",
            },
            "detail_fetch": {"status": "ok", "http_status": 200},
        },
    )

    assert rss_service.enrich_item_with_detail(db_session, item) is True
    db_session.expire_all()
    refreshed = db_session.get(RssItem, item.id)
    assert refreshed.raw_data["swarm_info"]["seeders"] == 12
    assert db_session.query(RssItemAuditEvent).filter_by(item_id=item.id).count() == 1


def test_recognize_item_applies_global_rules_to_the_persisted_decision(db_session):
    feed = _feed(db_session)
    item = RssItem(
        feed_id=feed.id,
        guid="global-rule-decision",
        fingerprint="g" * 64,
        title="Domestic.Show.S01E01.1080p.WEB-DL",
        raw_data={"swarm_info": {"seeders": 5}},
    )
    db_session.add(item)
    db_session.commit()

    ok, error = rss_service.recognize_item(
        db_session,
        item,
        rules={"mode": "auto"},
        global_rules={
            "enabled": True,
            "media_types": ["电视剧"],
            "media_categories": ["国产剧"],
            "min_seeders": 5,
        },
        recognizer=lambda _: {
            "media_type": "电视剧",
            "category": "国产剧",
            "title": "Domestic Show",
        },
    )

    assert ok is True
    assert error is None
    db_session.refresh(item)
    assert item.decision == "reject"
    assert item.decision_reason == "做种数不足：5（要求 > 5）"
    event = db_session.query(RssItemAuditEvent).filter_by(item_id=item.id).one()
    assert event.event_type == "recognized"
    assert event.from_status == "DISCOVERED"
    assert event.to_status == "RECOGNIZED"
    assert event.details["decision"] == "reject"


def test_identical_release_reuses_persisted_successful_mp_recognition(db_session):
    feed = _feed(db_session)
    title = "Same.Show.S01E01.2160p.WEB-DL"
    source = RssItem(
        feed_id=feed.id,
        guid="same-release-source",
        fingerprint="a" * 64,
        title=title,
        status="RECOGNIZED",
        recognition_data={
            "source": "mp",
            "success": True,
            "title": "Same Show",
            "media_type": "电视剧",
            "tmdb_id": 12345,
        },
    )
    target = RssItem(
        feed_id=feed.id,
        guid="same-release-target",
        fingerprint="b" * 64,
        title=title,
    )
    db_session.add_all([source, target])
    db_session.commit()
    calls = []

    success, error = rss_service.recognize_item(
        db_session,
        target,
        rules={"mode": "auto"},
        recognizer=lambda value: calls.append(value),
    )

    assert success is True
    assert error is None
    assert calls == []
    db_session.refresh(target)
    assert target.recognition_data["tmdb_id"] == 12345
    event = db_session.query(RssItemAuditEvent).filter_by(item_id=target.id).one()
    assert event.details["recognition_source"] == "cache"
    assert event.details["cache_source_item_id"] == source.id


def test_different_release_title_calls_mp_instead_of_reusing_cache(db_session):
    feed = _feed(db_session)
    source = RssItem(
        feed_id=feed.id,
        guid="different-release-source",
        fingerprint="c" * 64,
        title="Same.Show.S01E01.2160p.WEB-DL",
        status="RECOGNIZED",
        recognition_data={
            "source": "mp", "success": True, "media_type": "电视剧", "tmdb_id": 12345
        },
    )
    target = RssItem(
        feed_id=feed.id,
        guid="different-release-target",
        fingerprint="d" * 64,
        title="Same.Show.S01E01.2160p.WEB-DL.DV",
    )
    db_session.add_all([source, target])
    db_session.commit()
    calls = []

    success, error = rss_service.recognize_item(
        db_session,
        target,
        rules={"mode": "auto"},
        recognizer=lambda value: calls.append(value) or {
            "source": "mp", "success": True, "media_type": "电视剧", "tmdb_id": 67890
        },
    )

    assert success is True
    assert error is None
    assert calls == [target.title]
    db_session.refresh(target)
    assert target.recognition_data["tmdb_id"] == 67890


def test_manual_rerecognition_refreshes_existing_result(db_session):
    feed = _feed(db_session)
    item = RssItem(
        feed_id=feed.id,
        guid="manual-refresh",
        fingerprint="e" * 64,
        title="Same.Show.S01E01.2160p.WEB-DL",
        status="RECOGNIZED",
        recognition_data={
            "source": "mp", "success": True, "media_type": "电视剧", "tmdb_id": 12345
        },
    )
    db_session.add(item)
    db_session.commit()
    calls = []

    success, error = rss_service.recognize_item(
        db_session,
        item,
        rules={"mode": "auto"},
        recognizer=lambda value: calls.append(value) or {
            "source": "mp", "success": True, "media_type": "电视剧", "tmdb_id": 67890
        },
    )

    assert success is True
    assert error is None
    assert calls == [item.title]
    db_session.refresh(item)
    assert item.recognition_data["tmdb_id"] == 67890


def test_recognize_item_keeps_unknown_required_detail_pending(db_session):
    feed = _feed(db_session)
    item = RssItem(
        feed_id=feed.id,
        guid="global-rule-unknown",
        fingerprint="u" * 64,
        title="Unknown.Show.S01E01.1080p.WEB-DL",
        raw_data={"swarm_info": {"seeders": None}},
    )
    db_session.add(item)
    db_session.commit()

    ok, error = rss_service.recognize_item(
        db_session,
        item,
        rules={"mode": "auto"},
        global_rules={"enabled": True, "min_seeders": 5},
        recognizer=lambda _: {"media_type": "电视剧", "category": "国产剧"},
    )

    assert ok is True
    assert error is None
    db_session.refresh(item)
    assert item.decision == "pending"
    assert item.decision_reason == "做种数未知，等待详情补充"


def test_enrich_entries_with_detail_keeps_unknown_on_failure(monkeypatch):
    monkeypatch.setattr(
        rss_service,
        "fetch_detail_metadata",
        lambda detail_url: {
            "recognized": False,
            "free_info": rss_service.extract_free_info({"title": "Unknown"}),
            "size_text": None,
            "detail_fetch": {"status": "failed", "http_status": 403, "error": "detail_http_error"},
        },
    )
    entry = {
        "title": "Unknown release",
        "download_url": "https://audiences.me/download/3.torrent",
        "raw_data": {
            "link": "https://audiences.me/details.php?id=3",
            "free_info": rss_service.extract_free_info({"title": "Unknown"}),
            "size_bytes": None,
            "size_text": None,
        },
    }

    rss_service.enrich_entries_with_detail([entry])

    assert entry["download_url"] == "https://audiences.me/download/3.torrent"
    assert entry["raw_data"]["free_info"]["status"] == "unknown"
    assert entry["raw_data"]["detail_fetch"]["http_status"] == 403


def test_poll_feed_does_not_refetch_existing_unknown_details_before_due_time(
    monkeypatch, db_session
):
    feed = _feed(db_session)
    existing = rss_service.upsert_entries(
        db_session,
        feed,
        [
            {
                "guid": "existing-unknown",
                "title": "Existing release",
                "download_url": "https://audiences.me/download/existing.torrent",
                "published_at": datetime(2026, 9, 22, 8, 0),
                "raw_data": {
                    "link": "https://audiences.me/details.php?id=existing",
                    "free_info": rss_service.extract_free_info({"title": "Unknown"}),
                    "size_bytes": None,
                    "size_text": None,
                },
            }
        ],
    )[0]
    db_session.commit()

    monkeypatch.setattr(
        rss_service,
        "fetch_feed",
        lambda feed, db: rss_service.FetchResult(),
    )
    detail_calls = []
    monkeypatch.setattr(
        rss_service,
        "fetch_detail_metadata",
        lambda detail_url: detail_calls.append(detail_url) or {
            "recognized": True,
            "free_info": {
                "status": "free",
                "free_until": "2026-09-23T08:45:17+08:00",
                "remaining_seconds": 85517,
                "discount_percent": 100,
                "source": "mp_detail",
            },
            "size_text": "1.38 GiB",
            "detail_fetch": {"status": "ok", "http_status": 200, "site_id": 1},
        },
    )

    rss_service.poll_feed(feed, db_session)

    db_session.expire_all()
    refreshed = db_session.get(RssItem, existing.id)
    assert refreshed.raw_data["free_info"]["status"] == "unknown"
    assert detail_calls == []


def test_poll_feed_does_not_refetch_legacy_details_before_due_time(monkeypatch, db_session):
    feed = _feed(db_session)
    legacy = rss_service.upsert_entries(
        db_session,
        feed,
        [
            {
                "guid": "legacy-without-free-info",
                "title": "Legacy release",
                "download_url": "https://audiences.me/download/legacy.torrent",
                "published_at": datetime(2026, 9, 21, 8, 0),
                "raw_data": {"link": "https://audiences.me/details.php?id=legacy"},
            }
        ],
    )[0]
    db_session.commit()
    monkeypatch.setattr(
        rss_service,
        "fetch_feed",
        lambda feed, db: rss_service.FetchResult(),
    )
    detail_calls = []
    monkeypatch.setattr(
        rss_service,
        "fetch_detail_metadata",
        lambda detail_url: detail_calls.append(detail_url) or {
            "recognized": True,
            "free_info": {
                "status": "free",
                "free_until": None,
                "remaining_seconds": None,
                "discount_percent": 100,
                "source": "mp_detail",
            },
            "size_text": None,
            "detail_fetch": {
                "status": "ok",
                "http_status": 200,
                "site_id": 1,
            },
        },
    )

    rss_service.poll_feed(feed, db_session)

    db_session.expire_all()
    refreshed = db_session.get(RssItem, legacy.id)
    assert "free_info" not in refreshed.raw_data
    assert detail_calls == []


def test_poll_feed_auto_submits_existing_unsubmitted_items_without_duplicates(
    monkeypatch, db_session
):
    feed = _feed(
        db_session,
        qb_config_id="qb-main",
        save_path="/downloads/tv",
        auto_submit=True,
        filter_rules={"media_types": ["电视剧"], "mode": "auto"},
    )
    approved = RssItem(
        feed_id=feed.id,
        guid="existing-approved",
        fingerprint="a" * 64,
        title="Approved.Show.S01E01",
        download_url="https://tracker.test/approved.torrent",
        status="RECOGNIZED",
        decision="approve",
        recognition_data={"media_type": "电视剧", "title": "Approved Show"},
        raw_data={"free_info": {"status": "free"}},
    )
    pending = RssItem(
        feed_id=feed.id,
        guid="existing-pending",
        fingerprint="b" * 64,
        title="Pending.Show.S01E02",
        download_url="https://tracker.test/pending.torrent",
        status="RECOGNIZED",
        decision="pending",
        raw_data={"free_info": {"status": "free"}},
    )
    submitted = RssItem(
        feed_id=feed.id,
        guid="already-submitted",
        fingerprint="c" * 64,
        title="Already.Show.S01E03",
        download_url="https://tracker.test/already.torrent",
        status="SUBMITTED",
        decision="approve",
        qb_hash="existing-qb-hash",
        recognition_data={"media_type": "电视剧", "title": "Already Show"},
        raw_data={"free_info": {"status": "free"}},
    )
    db_session.add_all([approved, pending, submitted])
    db_session.commit()

    monkeypatch.setattr(
        rss_service, "fetch_feed", lambda feed, db: rss_service.FetchResult()
    )
    monkeypatch.setattr(
        rss_service, "load_config", lambda: {"rss_global_rules": {"enabled": False}}
    )
    monkeypatch.setattr(
        rss_service,
        "recognize_torrent_with_mp",
        lambda title: {"media_type": "电视剧", "title": title},
    )
    submitted_urls = []

    def fake_add_torrent(**kwargs):
        submitted_urls.append(kwargs["download_url"])
        return {"status": "submitted", "qb_hash": f"hash-{len(submitted_urls)}"}

    monkeypatch.setattr(rss_service, "add_torrent", fake_add_torrent)

    rss_service.poll_feed(feed, db_session)

    db_session.expire_all()
    approved = db_session.get(RssItem, approved.id)
    pending = db_session.get(RssItem, pending.id)
    submitted = db_session.get(RssItem, submitted.id)
    assert approved.status == "SUBMITTED"
    assert approved.qb_hash in {"hash-1", "hash-2"}
    assert pending.status == "SUBMITTED"
    assert pending.qb_hash in {"hash-1", "hash-2"}
    assert pending.qb_hash != approved.qb_hash
    assert submitted.status == "SUBMITTED"
    assert submitted.qb_hash == "existing-qb-hash"
    assert set(submitted_urls) == {
        "https://tracker.test/approved.torrent",
        "https://tracker.test/pending.torrent",
    }


def test_poll_feed_rejects_expired_approval_only_once(monkeypatch, db_session):
    feed = _feed(
        db_session,
        auto_submit=True,
        filter_rules={"mode": "auto", "free_only": True},
    )
    item = RssItem(
        feed_id=feed.id,
        guid="expired-approved",
        fingerprint="e" * 64,
        title="Expired.Show.S01E01",
        download_url="https://tracker.test/expired.torrent",
        status="RECOGNIZED",
        decision="approve",
        recognition_data={"media_type": "电视剧"},
        raw_data={"free_info": {"status": "free", "free_until": "2000-01-01T00:00:00+00:00"}},
    )
    db_session.add(item)
    db_session.commit()
    item_id = item.id
    monkeypatch.setattr(rss_service, "fetch_feed", lambda *_args: rss_service.FetchResult())
    monkeypatch.setattr(rss_service, "load_config", lambda: {"rss_global_rules": {"enabled": False}})
    monkeypatch.setattr(rss_service, "submit_item", lambda *_args: pytest.fail("expired item submitted"))

    rss_service.poll_feed(feed, db_session)
    rss_service.poll_feed(feed, db_session)

    db_session.expire_all()
    item = db_session.get(RssItem, item_id)
    assert item.decision == "reject"
    assert item.decision_reason == "免费已过期"
    assert item.qb_hash is None
    assert db_session.query(RssItemAuditEvent).filter_by(
        item_id=item_id, event_type="submit_blocked"
    ).count() == 1


def test_recognize_item_records_and_applies_moviepilot_subscription_guard(
    monkeypatch, db_session
):
    feed = _feed(
        db_session,
        filter_rules={
            "media_types": ["电视剧"],
            "mode": "auto",
            "exclude_mp_subscribed": True,
        },
    )
    item = RssItem(
        feed_id=feed.id,
        guid="mp-guard-guid",
        fingerprint="d" * 64,
        title="Example Show S02E01",
        download_url="https://tracker.test/mp-guard.torrent",
        raw_data={},
    )
    db_session.add(item)
    db_session.commit()
    monkeypatch.setattr(
        rss_service,
        "recognize_torrent_with_mp",
        lambda title: {
            "title": "Example Show",
            "media_type": "电视剧",
            "tmdb_id": 296202,
            "season": 2,
        },
    )
    monkeypatch.setattr(
        rss_service,
        "check_mp_subscription",
        lambda tmdb_id, season: {
            "status": "subscribed",
            "subscription_id": 17,
            "reason": "MoviePilot 已存在相同媒体订阅",
        },
    )

    success, error = rss_service.recognize_item(db_session, item, feed.filter_rules)

    assert success is True
    assert error is None
    db_session.expire_all()
    item = db_session.get(RssItem, item.id)
    assert item.decision == "reject"
    assert item.decision_reason == "MoviePilot 已有订阅"
    assert item.raw_data["mp_subscription"]["status"] == "subscribed"


def test_recognize_item_holds_moviepilot_guard_when_tv_season_is_missing(
    monkeypatch, db_session
):
    feed = _feed(
        db_session,
        filter_rules={
            "media_types": ["电视剧"],
            "mode": "auto",
            "exclude_mp_subscribed": True,
        },
    )
    item = RssItem(
        feed_id=feed.id,
        guid="mp-guard-missing-season",
        fingerprint="e" * 64,
        title="Example Show",
        download_url="https://tracker.test/mp-guard-missing-season.torrent",
    )
    db_session.add(item)
    db_session.commit()
    monkeypatch.setattr(
        rss_service,
        "recognize_torrent_with_mp",
        lambda title: {
            "title": "Example Show",
            "media_type": "电视剧",
            "tmdb_id": 296202,
        },
    )
    check_calls = []
    monkeypatch.setattr(
        rss_service,
        "check_mp_subscription",
        lambda *args: check_calls.append(args),
    )

    success, error = rss_service.recognize_item(db_session, item, feed.filter_rules)

    assert success is True
    assert error is None
    assert check_calls == []
    db_session.expire_all()
    item = db_session.get(RssItem, item.id)
    assert item.decision == "pending"
    assert item.decision_reason == "MoviePilot 订阅状态未知，暂不自动投递"


def test_extract_free_info_infers_current_free_status_from_deadline():
    info = rss_service.extract_free_info(
        {"free_until": "2026-09-23T08:45:17+00:00"},
        now=datetime(2026, 9, 22, 9, 0, tzinfo=timezone.utc),
    )

    assert info["status"] == "free"
    assert info["remaining_seconds"] == 85517
    assert info["source"] == "field"


def test_enrich_entries_skips_detail_when_rss_deadline_is_current(monkeypatch):
    calls = []
    monkeypatch.setattr(
        rss_service,
        "fetch_detail_metadata",
        lambda detail_url: calls.append(detail_url),
    )
    entry = {
        "raw_data": {
            "link": "https://tracker.test/details/current",
            "free_info": {
                "status": "unknown",
                "free_until": "2099-09-22T00:00:00+00:00",
                "remaining_seconds": None,
                "discount_percent": None,
                "download_factor": None,
                "source": "field",
            },
            "swarm_info": {"seeders": 12, "leechers": 3, "completed": 45, "source": "rss"},
        }
    }

    rss_service.enrich_entries_with_detail([entry])

    assert calls == []


def test_cleanup_non_free_items_retains_every_rss_record(db_session):
    feed = _feed(db_session)
    safe = RssItem(
        feed_id=feed.id,
        guid="safe-not-free",
        fingerprint="a" * 64,
        title="Paid release",
        status="RECOGNIZED",
        raw_data={"free_info": {"status": "not_free"}},
    )
    submitted = RssItem(
        feed_id=feed.id,
        guid="submitted-not-free",
        fingerprint="b" * 64,
        title="Submitted release",
        status="SUBMITTED",
        qb_hash="HASH",
        raw_data={"free_info": {"status": "not_free"}},
    )
    unknown = RssItem(
        feed_id=feed.id,
        guid="unknown-release",
        fingerprint="c" * 64,
        title="Unknown release",
        status="RECOGNIZED",
        raw_data={"free_info": {"status": "unknown"}},
    )
    db_session.add_all([safe, submitted, unknown])
    db_session.commit()

    result = rss_service.cleanup_non_free_items(db_session)

    assert result == {"deleted": 0, "retained": 1, "skipped": 2}
    assert db_session.get(RssItem, safe.id) is not None
    assert db_session.get(RssItem, submitted.id) is not None
    assert db_session.get(RssItem, unknown.id) is not None
    assert db_session.query(RssItemAuditEvent).filter_by(item_id=safe.id).count() == 1


def test_rss_audit_writer_redacts_secrets_without_committing(db_session):
    feed = _feed(db_session)
    item = RssItem(feed_id=feed.id, fingerprint="audit-item")
    db_session.add(item)
    db_session.flush()

    writer = getattr(rss_service, "record_rss_item_event", None)
    assert callable(writer)

    event = writer(
        db_session,
        item,
        "recognized",
        from_status="DISCOVERED",
        to_status="RECOGNIZED",
        details={
            "title": "Example release",
            "cookie": "session-secret",
            "url": "https://tracker.test/details?passkey=url-secret",
            "html": "<html><body>private page</body></html>",
        },
    )

    assert event in db_session.new
    assert event.details["title"] == "Example release"
    assert "session-secret" not in str(event.details)
    assert "url-secret" not in str(event.details)
    assert "private page" not in str(event.details)


def test_upsert_records_discovery_once_and_changed_metadata(db_session):
    feed = _feed(db_session)
    entry = {
        "guid": "audited-discovery",
        "title": "Audited release",
        "download_url": "https://tracker.test/audited.torrent?passkey=private",
        "published_at": datetime(2026, 10, 1, 8, 0),
        "raw_data": {
            "free_info": {"status": "free", "download_factor": 0},
            "swarm_info": {"seeders": 5},
        },
    }

    item = rss_service.upsert_entries(db_session, feed, [entry])[0]
    db_session.commit()
    assert [event.event_type for event in db_session.query(RssItemAuditEvent).filter_by(item_id=item.id)] == ["discovered"]

    rss_service.upsert_entries(db_session, feed, [entry])
    db_session.commit()
    assert db_session.query(RssItemAuditEvent).filter_by(item_id=item.id).count() == 1

    changed = {
        **entry,
        "raw_data": {
            "free_info": {"status": "not_free"},
            "swarm_info": {"seeders": 8},
        },
    }
    rss_service.upsert_entries(db_session, feed, [changed])
    db_session.commit()
    events = (
        db_session.query(RssItemAuditEvent)
        .filter_by(item_id=item.id)
        .order_by(RssItemAuditEvent.id)
        .all()
    )
    assert [event.event_type for event in events] == ["discovered", "source_refreshed"]


def test_feed_poll_guard_rejects_overlap():
    with rss_service.feed_poll_guard(987654):
        with pytest.raises(rss_service.FeedPollInProgress):
            with rss_service.feed_poll_guard(987654):
                pass


def test_due_rejected_item_is_eligible_for_recheck():
    item = SimpleNamespace(
        qb_hash=None,
        status="RECOGNIZED",
        decision="reject",
        recheck_reason="seeders_below_minimum",
        next_recheck_at=datetime.now() - timedelta(seconds=1),
    )

    assert rss_service._should_process_existing_item(item) is True


def test_existing_dynamic_item_is_not_rechecked_before_due_time():
    item = SimpleNamespace(
        qb_hash=None,
        status="RECOGNIZED",
        decision="pending",
        recheck_reason="seeders_unknown",
        next_recheck_at=datetime.now() + timedelta(minutes=10),
    )

    assert rss_service._should_process_existing_item(item) is False


@pytest.mark.parametrize("status", ["SUBMITTED", "SUBMITTING", "CLEANED", "SUBMISSION_UNCERTAIN"])
def test_submitted_or_uncertain_item_is_never_automatically_reprocessed(status):
    item = SimpleNamespace(
        qb_hash=None,
        status=status,
        decision="approve",
        recheck_reason="seeders_below_minimum",
        next_recheck_at=datetime.now() - timedelta(seconds=1),
    )

    assert rss_service._should_process_existing_item(item) is False


def test_recheck_refreshes_dynamic_data_and_audits_locator(monkeypatch, db_session):
    feed = _feed(
        db_session,
        filter_rules={"mode": "auto", "min_seeders": 5},
        auto_submit=False,
    )
    item = RssItem(
        feed_id=feed.id,
        guid="due-seeders",
        fingerprint="r" * 64,
        title="Domestic.Show.S01E09.2160p.WEB-DL",
        status="RECOGNIZED",
        decision="reject",
        decision_reason="做种数不足：5（要求 > 5）",
        recheck_reason="seeders_below_minimum",
        next_recheck_at=datetime.now() - timedelta(seconds=1),
        raw_data={
            "link": "https://tracker.test/details/seeders",
            "free_info": {"status": "unknown"},
            "swarm_info": {"seeders": 5, "leechers": 1, "completed": 3},
        },
        recognition_data={
            "media_type": "电视剧",
            "tmdb_id": 274054,
            "season": 1,
            "episodes": [9, 8, 9],
        },
    )
    db_session.add(item)
    db_session.commit()
    monkeypatch.setattr(rss_service, "load_config", lambda: {})
    monkeypatch.setattr(
        rss_service,
        "fetch_detail_metadata",
        lambda _url, force=False: {
            "free_info": {"status": "not_free", "source": "mp_detail"},
            "swarm_info": {
                "seeders": 6,
                "leechers": 2,
                "completed": 4,
                "source": "mp_detail",
            },
            "detail_fetch": {"status": "ok", "http_status": 200},
        },
    )

    refreshed = rss_service.recheck_rss_item(db_session, item)

    assert refreshed.decision == "approve"
    assert refreshed.recheck_reason is None
    assert refreshed.next_recheck_at is None
    assert refreshed.last_rechecked_at is not None
    assert refreshed.tmdb_id == 274054
    assert refreshed.season_number == 1
    assert refreshed.episode_numbers == [8, 9]
    event = (
        db_session.query(RssItemAuditEvent)
        .filter_by(item_id=item.id, event_type="rechecked")
        .one()
    )
    assert event.details["previous_decision"] == "reject"
    assert event.details["decision"] == "approve"


def test_recheck_does_not_use_stale_seeders_when_detail_fetch_fails(
    monkeypatch, db_session
):
    feed = _feed(
        db_session,
        filter_rules={"mode": "auto", "min_seeders": 5},
    )
    item = RssItem(
        feed_id=feed.id,
        fingerprint="f" * 64,
        title="Show.S01E01",
        status="RECOGNIZED",
        decision="approve",
        raw_data={
            "link": "https://tracker.test/details/failed",
            "free_info": {"status": "free"},
            "swarm_info": {"seeders": 20, "leechers": 1, "completed": 3},
        },
        recognition_data={"media_type": "电视剧"},
    )
    db_session.add(item)
    db_session.commit()
    monkeypatch.setattr(rss_service, "load_config", lambda: {})
    monkeypatch.setattr(
        rss_service,
        "fetch_detail_metadata",
        lambda *_args, **_kwargs: {
            "free_info": {"status": "unknown"},
            "swarm_info": {"seeders": None, "leechers": None, "completed": None},
            "detail_fetch": {"status": "failed", "http_status": 503},
        },
    )

    refreshed = rss_service.recheck_rss_item(db_session, item)

    assert refreshed.decision == "pending"
    assert refreshed.recheck_reason == "seeders_unknown"
    assert rss_service.swarm_info_for_item(refreshed)["seeders"] is None


def test_extract_free_info_from_structured_fields():
    info = rss_service.extract_free_info(
        {"freeleech": True, "free_until": "2026-09-22T00:00:00+08:00"},
        now=datetime(2026, 9, 21, tzinfo=timezone.utc),
    )

    assert info["status"] == "free"
    assert info["free_until"] == "2026-09-22T00:00:00+08:00"
    assert info["remaining_seconds"] == 57600
    assert info["discount_percent"] == 100
    assert info["source"] == "field"


def test_extract_free_info_marks_unknown_when_no_explicit_signal():
    assert rss_service.extract_free_info({"title": "Example 1080p"})["status"] == "unknown"


@pytest.mark.parametrize(
    ("value", "expected_factor"),
    [("50%", 0.5), ("1x", 1.0), ("2X", 2.0)],
)
def test_extract_free_info_keeps_download_factor_and_marks_not_free(value, expected_factor):
    info = rss_service.extract_free_info({"download_factor": value})

    assert info["status"] == "not_free"
    assert info["download_factor"] == expected_factor


def test_extract_free_info_does_not_treat_ordinary_free_title_as_free():
    info = rss_service.extract_free_info({"title": "Free Guy 2021 1080p"})

    assert info["status"] == "unknown"


def test_extract_free_info_detects_exact_free_tag_among_other_tags():
    info = rss_service.extract_free_info(
        {"tags": [{"term": "TV"}, {"term": "FREE"}]}
    )

    assert info["status"] == "free"
    assert info["source"] == "tag"


@pytest.mark.parametrize(
    ("entry", "source"),
    [
        ({"summary": "FREE"}, "description"),
        ({"category": "FREE"}, "tag"),
    ],
)
def test_extract_free_info_normalizes_text_sources(entry, source):
    info = rss_service.extract_free_info(entry)

    assert info["status"] == "free"
    assert info["source"] == source


@pytest.mark.parametrize(
    ("field", "marker"),
    [
        ("description", "FREE until 2026-09-22 00:00:00"),
        ("summary", "FREE through 2026-09-22 00:00:00"),
    ],
)
def test_extract_free_info_detects_english_free_deadline_context(field, marker):
    info = rss_service.extract_free_info(
        {field: marker},
        now=datetime(2026, 9, 21, tzinfo=timezone.utc),
    )

    assert info["status"] == "free"
    assert info["free_until"] == "2026-09-22T00:00:00+00:00"
    assert info["remaining_seconds"] == 86400


def test_extract_free_info_marks_explicit_text_free_signal():
    info = rss_service.extract_free_info(
        {"description": "本资源 FREELEECH，免费至 2026-09-22 00:00:00"},
        now=datetime(2026, 9, 21, tzinfo=timezone.utc),
    )

    assert info["status"] == "free"
    assert info["source"] == "description"


@pytest.mark.parametrize(
    "text",
    [
        "NOT FREELEECH",
        "NON-FREELEECH",
        "NON FREELEECH",
        "freeleech=false",
        "freeleech=no",
        "freeleech=0",
        "本资源非免费",
        "不是免费资源",
        "免费=否",
    ],
)
def test_extract_free_info_rejects_explicit_negative_text_signal(text):
    info = rss_service.extract_free_info({"description": text})

    assert info["status"] == "not_free"


def test_extract_free_info_marks_conflicting_text_signals_unknown():
    info = rss_service.extract_free_info(
        {"description": "FREELEECH, but NOT FREELEECH"}
    )

    assert info["status"] == "unknown"


def test_expired_free_info_is_not_free():
    info = rss_service.extract_free_info(
        {"free": True, "free_until": "2026-09-20T00:00:00+00:00"},
        now=datetime(2026, 9, 21, tzinfo=timezone.utc),
    )

    assert info["status"] == "not_free"
    assert info["remaining_seconds"] == 0


def test_free_info_for_item_drops_untrusted_history_fields():
    item = SimpleNamespace(
        raw_data={
            "free_info": {
                "status": "free",
                "free_until": "not-a-time",
                "remaining_seconds": 999999,
                "discount_percent": "100",
                "source": "attacker-url",
                "download_url": "https://tracker.test/secret?passkey=secret",
            }
        }
    )

    assert rss_service.free_info_for_item(item) == {
        "status": "free",
        "free_until": None,
        "remaining_seconds": None,
        "discount_percent": None,
        "download_factor": None,
        "source": None,
    }


def test_free_info_for_item_computes_audiences_free_deadline_from_publish_time():
    item = {
        "published_at": datetime(2026, 9, 23, 8, 0),
        "raw_data": {
            "link": "https://audiences.me/details.php?id=1",
            "free_info": {
                "status": "unknown",
                "free_until": None,
                "remaining_seconds": None,
                "discount_percent": None,
                "download_factor": None,
                "source": None,
            },
        },
    }

    info = rss_service.free_info_for_item(
        item,
        now=datetime(2026, 9, 24, 7, 0, tzinfo=timezone.utc),
    )

    assert info["status"] == "free"
    assert info["free_until"] == "2026-09-24T08:00:00+00:00"
    assert info["remaining_seconds"] == 3600
    assert info["source"] == "site_rule"


def test_free_info_for_item_marks_rule_based_free_as_expired():
    item = {
        "published_at": datetime(2026, 9, 22, 8, 0),
        "raw_data": {
            "link": "https://audiences.me/details.php?id=2",
            "free_info": {"status": "unknown"},
        },
    }

    info = rss_service.free_info_for_item(
        item,
        now=datetime(2026, 9, 24, 8, 0, tzinfo=timezone.utc),
    )

    assert info["status"] == "not_free"
    assert info["remaining_seconds"] == 0


def test_free_info_for_item_does_not_override_explicit_download_factor():
    item = {
        "published_at": datetime(2026, 9, 23, 8, 0),
        "raw_data": {
            "link": "https://audiences.me/details.php?id=3",
            "free_info": {
                "status": "not_free",
                "download_factor": 0.5,
            },
        },
    }

    info = rss_service.free_info_for_item(
        item,
        now=datetime(2026, 9, 23, 9, 0, tzinfo=timezone.utc),
    )

    assert info["status"] == "not_free"
    assert info["free_until"] is None


def test_free_info_for_item_uses_site_rule_after_ambiguous_detail_result():
    item = {
        "published_at": datetime(2026, 9, 23, 8, 0),
        "raw_data": {
            "link": "https://audiences.me/details.php?id=4",
            "free_info": {
                "status": "unknown",
                "source": "mp_detail",
            },
            "detail_fetch": {"status": "ok", "http_status": 200},
        },
    }

    info = rss_service.free_info_for_item(
        item,
        now=datetime(2026, 9, 23, 9, 0, tzinfo=timezone.utc),
    )

    assert info["status"] == "free"
    assert info["source"] == "site_rule"


def test_parse_and_upsert_persist_free_info_and_keep_download_url(db_session):
    feed = _feed(db_session)
    entry = rss_service.parse_feed_document(FREE_RSS_DOCUMENT)[0]

    assert entry["download_url"] == "https://tracker.test/free.torrent?passkey=download-secret"
    assert entry["raw_data"]["freeleech"] == "true"
    assert entry["raw_data"]["free_info"]["status"] == "free"

    item = rss_service.upsert_entries(db_session, feed, [entry])[0]
    db_session.commit()
    db_session.refresh(item)

    assert item.download_url == entry["download_url"]
    assert item.raw_data["free_info"]["status"] == "free"
    assert item.raw_data["free_info"]["free_until"] == "2099-09-22T00:00:00+08:00"


def test_repeated_upsert_refreshes_rss_metadata_but_preserves_audit_fields(db_session):
    feed = _feed(db_session)
    first_entry = {
        "guid": "refresh-guid",
        "title": "Free release",
        "download_url": "https://tracker.test/first.torrent",
        "published_at": datetime(2026, 9, 21, 8, 0),
        "raw_data": {
            "guid": "refresh-guid",
            "title": "Free release",
            "link": "https://tracker.test/first",
            "freeleech": True,
            "free_info": {"status": "free", "free_until": "2026-09-22T00:00:00+00:00"},
        },
    }
    item = rss_service.upsert_entries(db_session, feed, [first_entry])[0]
    item.decision = "approve"
    item.qb_hash = "existing-qb-hash"
    item.status = "SUBMITTED"
    db_session.commit()

    second_entry = {
        **first_entry,
        "title": "Paid release",
        "download_url": "https://tracker.test/second.torrent",
        "raw_data": {
            "guid": "refresh-guid",
            "title": "Paid release",
            "link": "https://tracker.test/second",
            "free": False,
            "free_info": {"status": "not_free", "free_until": None},
        },
    }
    refreshed = rss_service.upsert_entries(db_session, feed, [second_entry])[0]
    db_session.commit()
    db_session.refresh(refreshed)

    assert refreshed.title == "Paid release"
    assert refreshed.download_url == "https://tracker.test/second.torrent"
    assert refreshed.raw_data["free_info"]["status"] == "not_free"
    assert refreshed.decision == "approve"
    assert refreshed.qb_hash == "existing-qb-hash"
    assert refreshed.status == "SUBMITTED"


def test_fingerprint_without_guid_is_stable_after_whitespace_normalization():
    published = datetime(2025, 9, 20, 8, 30)

    first = rss_service.build_fingerprint(
        None, "https://tracker.test/a.torrent?b=2&a=1", "  A   Release  ", published
    )
    second = rss_service.build_fingerprint(
        "", "https://TRACKER.test/a.torrent?a=1&b=2", "A Release", published
    )

    assert first == second
    assert len(first) == 64
    assert rss_service.build_fingerprint("guid-1", "ignored", "ignored", None) == \
        rss_service.build_fingerprint("guid-1", "different", "different", published)


def test_redact_url_masks_sensitive_query_and_json_values():
    value = (
        'request https://tracker.test/rss?passkey=abc&token=def&ok=1 '
        '{"password":"pw","apikey":"key","api_key":"key2"}'
    )

    redacted = rss_service.redact_url(value)

    assert "abc" not in redacted
    assert "def" not in redacted
    assert "pw" not in redacted
    assert "key2" not in redacted
    assert "ok=1" in redacted
    assert redacted.count("***") == 5


def test_redact_url_masks_api_key_query_parameter_variants():
    value = (
        "https://tracker.test/item?api-key=hyphen&API-KEY=upper&"
        "api_key=underscore&apikey=compact"
    )

    redacted = rss_service.redact_url(value)

    assert redacted == (
        "https://tracker.test/item?api-key=***&API-KEY=***&"
        "api_key=***&apikey=***"
    )


def test_fetch_feed_sends_conditional_headers_and_splits_invalid_entries(monkeypatch, db_session):
    feed = _feed(db_session, etag='"old"', last_modified="Fri, 19 Sep 2025 00:00:00 GMT")
    observed = {}

    def fake_get(url, **kwargs):
        observed.update(url=url, **kwargs)
        return FakeResponse(
            200,
            RSS_DOCUMENT,
            {"ETag": '"new"', "Last-Modified": "Sat, 20 Sep 2025 00:00:00 GMT"},
        )

    monkeypatch.setattr(rss_service.requests, "get", fake_get)

    result = rss_service.fetch_feed(feed, db_session)

    assert observed == {
        "url": feed.url,
        "headers": {
            "If-None-Match": '"old"',
            "If-Modified-Since": "Fri, 19 Sep 2025 00:00:00 GMT",
        },
        "timeout": (5, 30),
    }
    assert len(result.entries) == 3
    assert len(result.skipped) == 2
    assert all("hidden" not in item["reason"] for item in result.skipped)
    assert feed.last_http_status == 200
    assert feed.etag == '"new"'
    assert feed.last_modified == "Sat, 20 Sep 2025 00:00:00 GMT"
    assert feed.last_fetched_at is not None
    assert feed.last_error is None


def test_fetch_feed_warns_and_audits_when_rows_limit_is_reached(
    monkeypatch, db_session
):
    feed = _feed(db_session, url="https://tracker.test/rss?rows=3")
    monkeypatch.setattr(
        rss_service.requests,
        "get",
        lambda *args, **kwargs: FakeResponse(200, RSS_DOCUMENT),
    )

    first = rss_service.fetch_feed(feed, db_session)
    second = rss_service.fetch_feed(feed, db_session)

    assert first.warnings == ["RSS 返回条目已达到 rows=3，订阅窗口可能被截断"]
    assert second.warnings == first.warnings
    events = (
        db_session.query(RssItemAuditEvent)
        .filter_by(feed_id=feed.id, item_id=None, event_type="feed_limit_reached")
        .all()
    )
    assert len(events) == 1
    assert events[0].details == {"rows_limit": 3, "valid_entries": 3}


def test_fetch_feed_treats_304_as_successful_noop(monkeypatch, db_session):
    feed = _feed(db_session, etag='"same"')
    monkeypatch.setattr(
        rss_service.requests, "get", lambda *args, **kwargs: FakeResponse(304, headers={"ETag": '"same"'})
    )

    result = rss_service.fetch_feed(feed, db_session)

    assert result.entries == []
    assert result.skipped == []
    assert feed.last_http_status == 304
    assert feed.last_error is None
    assert feed.last_fetched_at is not None


def test_fetch_feed_records_redacted_truncated_http_error(monkeypatch, db_session):
    feed = _feed(db_session)
    body = '{"passkey":"body-secret","token":"token-secret","detail":"' + ("x" * 5000) + '"}'
    monkeypatch.setattr(
        rss_service.requests, "get", lambda *args, **kwargs: FakeResponse(500, text=body)
    )

    result = rss_service.fetch_feed(feed, db_session)

    assert result.entries == []
    assert feed.last_http_status == 500
    assert feed.last_fetched_at is not None
    assert len(feed.last_error) <= 4096
    assert "body-secret" not in feed.last_error
    assert "token-secret" not in feed.last_error


def test_fetch_feed_redacts_long_json_secret_before_truncating(monkeypatch, db_session):
    feed = _feed(db_session)
    secret = "TOP-SECRET-" + ("x" * 5000)
    body = '{"token":"' + secret + '"}'
    monkeypatch.setattr(
        rss_service.requests, "get", lambda *args, **kwargs: FakeResponse(500, text=body)
    )

    rss_service.fetch_feed(feed, db_session)

    assert "TOP-SECRET" not in feed.last_error
    assert '"token":"***"' in feed.last_error
    assert len(feed.last_error) <= 4096


def test_fetch_feed_records_redacted_timeout(monkeypatch, db_session):
    feed = _feed(db_session)

    def raise_timeout(*args, **kwargs):
        raise requests.Timeout("timed out token=timeout-secret")

    monkeypatch.setattr(rss_service.requests, "get", raise_timeout)

    result = rss_service.fetch_feed(feed, db_session)

    assert result.entries == []
    assert feed.last_http_status is None
    assert feed.last_fetched_at is not None
    assert "timeout-secret" not in feed.last_error


def test_fetch_feed_records_malformed_xml_without_raising(monkeypatch, db_session):
    feed = _feed(db_session)
    monkeypatch.setattr(
        rss_service.requests, "get", lambda *args, **kwargs: FakeResponse(200, b"<rss><broken>")
    )

    result = rss_service.fetch_feed(feed, db_session)

    assert result.entries == []
    assert result.skipped == []
    assert feed.last_http_status == 200
    assert feed.last_error
    assert len(feed.last_error) <= 4096


def test_fetch_feed_skips_malformed_url_and_keeps_later_entry(monkeypatch, db_session):
    feed = _feed(db_session)
    document = b"""<rss version="2.0"><channel><title>Tracker</title>
      <item><guid>bad-url</guid><title>Bad URL</title><link>https://[bad</link></item>
      <item><guid>good-url</guid><title>Good URL</title><link>https://tracker.test/good</link></item>
    </channel></rss>"""
    monkeypatch.setattr(
        rss_service.requests, "get", lambda *args, **kwargs: FakeResponse(200, document)
    )

    result = rss_service.fetch_feed(feed, db_session)

    assert [entry["guid"] for entry in result.entries] == ["good-url"]
    assert len(result.skipped) == 1
    assert "missing usable link" in result.skipped[0]["reason"]
    assert feed.last_error is None


def test_upsert_is_idempotent_and_preserves_existing_decision_and_qb_hash(db_session):
    feed = _feed(db_session)
    parsed = rss_service.parse_feed_document(RSS_DOCUMENT)
    entries = [parsed[0], parsed[2]]

    first = rss_service.upsert_entries(db_session, feed, entries)
    first[0].decision = "approve"
    first[0].qb_hash = "existing-qb-hash"
    db_session.commit()
    second = rss_service.upsert_entries(db_session, feed, entries)

    assert len(first) == 2
    assert [item.id for item in second] == [item.id for item in first]
    assert db_session.query(RssItem).count() == 2
    assert second[0].decision == "approve"
    assert second[0].qb_hash == "existing-qb-hash"


def test_free_guard_uses_torrent_size_to_require_enough_remaining_time():
    now = datetime(2026, 11, 11, 9, 24, tzinfo=timezone(timedelta(hours=8)))
    item = SimpleNamespace(raw_data={
        "size_bytes": 269 * 1024**3,
        "free_info": {"status": "free", "free_until": "2026-11-11T11:49:00+08:00"},
    })

    with pytest.raises(rss_service.SubmissionValidationError, match="免费剩余时间不足"):
        rss_service.require_free_item(
            item,
            now=now,
            rules={"free_guard_base_minutes": 30, "free_guard_minutes_per_gib": 2},
        )


def test_free_guard_allows_small_torrent_with_sufficient_time():
    now = datetime(2026, 11, 11, 9, 24, tzinfo=timezone(timedelta(hours=8)))
    item = SimpleNamespace(raw_data={
        "size_bytes": 5 * 1024**3,
        "free_info": {"status": "free", "free_until": "2026-11-11T11:49:00+08:00"},
    })

    rss_service.require_free_item(
        item,
        now=now,
        rules={"free_guard_base_minutes": 30, "free_guard_minutes_per_gib": 2},
    )
