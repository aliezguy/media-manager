"""RSS 模型约束与默认值测试。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from database import Base, _run_migrations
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
