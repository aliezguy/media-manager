"""RSS 模型约束与默认值测试。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from database import Base, _add_column_type, _run_migrations
from models import RssFeed, RssItem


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


def test_rss_tables_insert_defaults_and_schema(db_session):
    feed = RssFeed(name="示例 RSS", url="https://example.test/feed")
    db_session.add(feed)
    db_session.flush()

    item = RssItem(feed_id=feed.id, fingerprint="fingerprint-1")
    db_session.add(item)
    db_session.commit()

    assert feed.enabled is True
    assert feed.auto_submit is False
    assert item.status == "DISCOVERED"
    assert item.decision == "pending"
    assert item.recognition_version == 0


def test_existing_rss_items_table_gets_recognition_version_migration():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE rss_items DROP COLUMN recognition_version"))

    _run_migrations(engine)

    columns = {column["name"] for column in inspect(engine).get_columns("rss_items")}
    assert "recognition_version" in columns
    engine.dispose()


def test_existing_rss_items_table_gets_episode_audit_columns_without_data_loss():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE rss_items"))
        connection.execute(text("""
            CREATE TABLE rss_items (
                id INTEGER PRIMARY KEY,
                feed_id INTEGER NOT NULL,
                guid VARCHAR(255),
                fingerprint VARCHAR(64) NOT NULL,
                recognition_version INTEGER NOT NULL DEFAULT 0
            )
        """))
        connection.execute(text(
            "INSERT INTO rss_items (id, feed_id, guid, fingerprint) "
            "VALUES (17, 3, 'old-guid', 'old-fingerprint')"
        ))

    _run_migrations(engine)

    columns = {column["name"] for column in inspect(engine).get_columns("rss_items")}
    expected_columns = {
        "tmdb_id",
        "season_number",
        "episode_numbers",
        "recheck_reason",
        "next_recheck_at",
        "last_rechecked_at",
    }
    assert expected_columns <= columns
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT guid FROM rss_items WHERE id = 17")
        ).scalar_one() == "old-guid"
    engine.dispose()


def test_rss_episode_migration_uses_dialect_compatible_types():
    assert _add_column_type("mysql", "tmdb_id", table_name="rss_items") == "INTEGER"
    assert _add_column_type("mysql", "season_number", table_name="rss_items") == "INTEGER"
    assert _add_column_type("mysql", "episode_numbers", table_name="rss_items") == "JSON"
    assert _add_column_type("mysql", "recheck_reason", table_name="rss_items") == "VARCHAR(128)"
    assert _add_column_type("mysql", "next_recheck_at", table_name="rss_items") == "DATETIME"
    assert _add_column_type("mysql", "last_rechecked_at", table_name="rss_items") == "DATETIME"
    assert _add_column_type("sqlite", "episode_numbers", table_name="rss_items") == "TEXT"


def test_rss_item_rejects_duplicate_fingerprint_for_same_feed(db_session):
    feed = RssFeed(name="示例 RSS", url="https://example.test/feed")
    db_session.add(feed)
    db_session.flush()
    db_session.add(RssItem(feed_id=feed.id, fingerprint="same"))
    db_session.commit()

    db_session.add(RssItem(feed_id=feed.id, fingerprint="same"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_rss_item_allows_same_fingerprint_for_different_feeds(db_session):
    feed_a = RssFeed(name="RSS A", url="https://example.test/a")
    feed_b = RssFeed(name="RSS B", url="https://example.test/b")
    db_session.add_all([feed_a, feed_b])
    db_session.flush()
    db_session.add_all([
        RssItem(feed_id=feed_a.id, fingerprint="same"),
        RssItem(feed_id=feed_b.id, fingerprint="same"),
    ])
    db_session.commit()

    assert db_session.query(RssItem).count() == 2
