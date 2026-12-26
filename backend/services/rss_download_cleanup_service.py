"""Remove completed RSS qB tasks while retaining downloaded files."""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from config.settings import load_config
from models import RssFeed, RssItem
from services.qb_service import delete_torrents, get_torrents
from services.rss_cd2_upload_service import get_upload_settings, match_upload_rule, queue_completed_download
from services.rss_filter_service import merge_filter_rules, normalize_global_rules

logger = logging.getLogger(__name__)

_COMPLETED_STATES = {
    "completed",
    "uploading",
    "stalledup",
    "pausedup",
    "queuedup",
    "checkingup",
    "forcedup",
}


def _progress(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _is_completed(torrent: dict[str, Any]) -> bool:
    progress = _progress(torrent.get("progress"))
    state = str(torrent.get("state") or "").strip().casefold()
    if state == "missingfiles":
        try:
            return int(torrent.get("completion_on") or 0) > 0
        except (TypeError, ValueError):
            return False
    return progress is not None and progress >= 1.0 and state in _COMPLETED_STATES


def _mark_cleanup(
    item: RssItem,
    *,
    status: str,
    message: str | None = None,
    torrent: dict[str, Any] | None = None,
) -> None:
    raw_data = dict(item.raw_data) if isinstance(item.raw_data, dict) else {}
    cleanup = {
        "status": status,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "qb_hash": item.qb_hash,
        "delete_files": False,
    }
    if message:
        cleanup["error"] = message[:1000]
        item.last_error = message[:1000]
    if torrent is not None and str(torrent.get("state") or "").casefold() == "missingfiles":
        cleanup["reason"] = "missing_files_after_completion"
        cleanup["qb_completion_on"] = torrent.get("completion_on")
    raw_data["download_cleanup"] = cleanup
    item.raw_data = raw_data
    item.updated_at = datetime.now()


def cleanup_completed_rss_downloads(
    db: Session,
    feed_id: int | None = None,
) -> dict[str, int]:
    """Delete completed qB task records for opted-in RSS items only."""
    cfg = load_config()
    global_rules = normalize_global_rules(cfg.get("rss_global_rules", {}))
    upload_settings = get_upload_settings(cfg)
    query = db.query(RssItem).filter(
        RssItem.status == "SUBMITTED",
        RssItem.qb_hash.isnot(None),
        RssItem.qb_hash != "",
    )
    if feed_id is not None:
        query = query.filter(RssItem.feed_id == feed_id)

    candidates: list[tuple[RssItem, RssFeed]] = []
    for item in query.order_by(RssItem.id).all():
        feed = db.get(RssFeed, item.feed_id)
        if feed is None:
            continue
        effective = merge_filter_rules(global_rules, feed.filter_rules)
        if effective.get("remove_torrent_after_completion") is True:
            candidates.append((item, feed))

    result = {"checked": len(candidates), "cleaned": 0, "skipped": 0, "failed": 0}
    grouped: dict[str, list[tuple[RssItem, RssFeed]]] = {}
    for item, feed in candidates:
        if not feed.qb_config_id:
            result["skipped"] += 1
            _mark_cleanup(item, status="skipped", message="订阅未配置 qB 实例")
            continue
        grouped.setdefault(str(feed.qb_config_id), []).append((item, feed))

    for config_id, entries in grouped.items():
        try:
            response = get_torrents(config_id, page=1, page_size=10000)
            torrents = response.get("torrents", []) if isinstance(response, dict) else []
            by_hash = {
                str(torrent.get("hash") or "").casefold(): torrent
                for torrent in torrents
                if isinstance(torrent, dict) and torrent.get("hash")
            }
        except Exception as exc:
            result["failed"] += len(entries)
            for item, _feed in entries:
                _mark_cleanup(item, status="failed", message=f"qB 查询失败：{exc}")
            logger.exception("RSS completed qB lookup failed | qb_config_id=%s", config_id)
            continue

        eligible = []
        for item, _feed in entries:
            torrent = by_hash.get(str(item.qb_hash).casefold())
            queued_upload = (item.raw_data or {}).get("cd2_upload") or {}
            if torrent is None and upload_settings and queued_upload.get("qb_hash") == item.qb_hash:
                # The previous run may have removed the qB record after saving the manifest.
                eligible.append((item, None))
                continue
            if torrent is None or not _is_completed(torrent):
                result["skipped"] += 1
                continue
            rule = match_upload_rule(upload_settings, torrent.get("save_path"))
            if rule and not queue_completed_download(item, config_id, torrent, rule):
                result["skipped"] += 1
                continue
            eligible.append((item, torrent))

        if not eligible:
            continue
        if upload_settings and any((item.raw_data or {}).get("cd2_upload") for item, _ in eligible):
            db.commit()
        try:
            deleted = delete_torrents(
                config_id,
                [str(item.qb_hash) for item, _torrent in eligible],
                delete_files=False,
            )
        except Exception:
            deleted = False
            logger.exception("RSS completed qB delete failed | qb_config_id=%s", config_id)
        if not deleted:
            result["failed"] += len(eligible)
            for item, _torrent in eligible:
                _mark_cleanup(item, status="failed", message="qB 删除任务返回失败")
            continue
        for item, torrent in eligible:
            _mark_cleanup(item, status="removed", torrent=torrent)
            item.status = "CLEANED"
            result["cleaned"] += 1
        logger.info(
            "RSS qB 完成任务已移除 | qb_config_id=%s count=%s missing_after_completion=%s delete_files=False",
            config_id,
            len(eligible),
            sum(str((torrent or {}).get("state") or "").casefold() == "missingfiles" for _item, torrent in eligible),
        )

    db.commit()
    return result
