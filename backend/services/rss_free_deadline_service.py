"""Pause RSS downloads before their freeleech window ends."""

from datetime import datetime, timezone, timedelta
import logging

from sqlalchemy.orm import Session

from config.settings import load_config
from models import RssFeed, RssItem
from services.qb_service import get_qb_client
from services.rss_audit_service import record_rss_item_event
from services.rss_filter_service import normalize_filter_rules
from services.rss_service import free_info_for_item, reconcile_uncertain_submission

logger = logging.getLogger(__name__)
_DOWNLOAD_STATES = {"downloading", "stalleddl", "queueddl", "forceddl", "metadl", "checkingdl", "allocating"}


def pause_expiring_rss_downloads(db: Session, now: datetime | None = None) -> dict[str, int]:
    """Stop only identifiable, incomplete RSS tasks near their free deadline."""
    now = now or datetime.now(timezone.utc)
    configs = {str(config.get("id")): config for config in load_config().get("qb_configs", [])}
    result = {"checked": 0, "paused": 0, "unmatched": 0, "failed": 0}
    clients = {}
    items = db.query(RssItem).filter(RssItem.status.in_(("SUBMITTED", "SUBMISSION_UNCERTAIN"))).all()
    for item in items:
        feed = db.get(RssFeed, item.feed_id)
        if feed is None or not feed.qb_config_id:
            continue
        rules = normalize_filter_rules(feed.filter_rules)
        if not rules["free_only"] or rules["free_pause_before_minutes"] <= 0:
            continue
        raw = item.raw_data if isinstance(item.raw_data, dict) else {}
        if (raw.get("free_deadline_pause") or {}).get("status") == "paused":
            continue
        info = free_info_for_item(item, now=now)
        try:
            deadline = datetime.fromisoformat(str(info.get("free_until") or ""))
            if deadline.tzinfo is None:
                continue
        except ValueError:
            continue
        if now < deadline - timedelta(minutes=rules["free_pause_before_minutes"]):
            continue
        if now > deadline + timedelta(hours=1):
            continue
        if now >= deadline and item.status == "SUBMISSION_UNCERTAIN" and item.last_rechecked_at:
            if now.timestamp() - item.last_rechecked_at.timestamp() < 600:
                continue
        result["checked"] += 1
        qb_hash = str(item.qb_hash or "").strip()
        if not qb_hash and item.status == "SUBMISSION_UNCERTAIN":
            item = reconcile_uncertain_submission(db, item)
            qb_hash = str(item.qb_hash or "").strip()
        if not qb_hash:
            result["unmatched"] += 1
            logger.warning("RSS free deadline task unmatched | feed_id=%s item_id=%s", feed.id, item.id)
            continue
        config_id = str(feed.qb_config_id)
        config = configs.get(config_id)
        if config is None:
            result["failed"] += 1
            continue
        try:
            if config_id not in clients:
                clients[config_id] = get_qb_client(config)
            client = clients[config_id]
            if client is None:
                result["failed"] += 1
                continue
            torrents = list(client.torrents_info(torrent_hashes=qb_hash) or [])
            if len(torrents) != 1:
                result["unmatched"] += 1
                continue
            torrent = torrents[0]
            torrent_hash = torrent.get("hash") if isinstance(torrent, dict) else getattr(torrent, "hash", "")
            if str(torrent_hash).casefold() != qb_hash.casefold():
                result["unmatched"] += 1
                continue
            progress = torrent.get("progress") if isinstance(torrent, dict) else getattr(torrent, "progress", 0)
            state = torrent.get("state") if isinstance(torrent, dict) else getattr(torrent, "state", "")
            if float(progress or 0) >= 1 or str(state).casefold() not in _DOWNLOAD_STATES:
                continue
            client.torrents_stop(torrent_hashes=qb_hash)
            after = list(client.torrents_info(torrent_hashes=qb_hash) or [])
            if len(after) != 1:
                result["failed"] += 1
                continue
            after_torrent = after[0]
            after_hash = after_torrent.get("hash") if isinstance(after_torrent, dict) else getattr(after_torrent, "hash", "")
            after_state = after_torrent.get("state") if isinstance(after_torrent, dict) else getattr(after_torrent, "state", "")
            if str(after_hash).casefold() != qb_hash.casefold() or not str(after_state).casefold().startswith(("paused", "stopped")):
                result["failed"] += 1
                logger.warning("RSS free deadline stop not confirmed | feed_id=%s item_id=%s state=%s", feed.id, item.id, after_state)
                continue
            updated = dict(raw)
            updated["free_deadline_pause"] = {"status": "paused", "at": now.isoformat(), "qb_hash": qb_hash}
            item.raw_data = updated
            item.updated_at = datetime.now()
            record_rss_item_event(db, item, "free_deadline_paused", reason="免费截止时间临近，已暂停 qB 下载", details={"qb_hash": qb_hash, "free_until": deadline.isoformat()})
            db.commit()
            result["paused"] += 1
        except Exception:
            db.rollback()
            result["failed"] += 1
            logger.exception("RSS free deadline pause failed | feed_id=%s item_id=%s", feed.id, item.id)
    return result
