"""Keep one release group per TV season and video version after qB accepts it."""
from __future__ import annotations

import re
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models import RssItem, RssReleaseGroupLock
from services.rss_release_service import parse_release_info


class ReleaseGroupConflict(ValueError):
    def __init__(self, message: str, *, permanent: bool = False, review: bool = False):
        super().__init__(message)
        self.permanent = permanent
        self.review = review


def version_and_group(title: str) -> tuple[str, str | None]:
    info = parse_release_info(title)
    hdr = info["hdr"]
    version = "DV" if "Dolby Vision" in hdr else (hdr[0] if hdr else "NORMAL")
    return version, info["release_group"]


def _season_key(item: RssItem) -> tuple[int, int, str, str] | None:
    recognition = item.recognition_data if isinstance(item.recognition_data, dict) else {}
    media_type = str(recognition.get("media_type") or "").casefold()
    title_has_season = bool(re.search(r"(?<![A-Za-z0-9])S\d{1,3}(?!\d)", item.title or "", re.I))
    if not title_has_season and item.season_number is None and media_type not in {"电视剧", "tv", "series"}:
        return None
    if not item.tmdb_id or not item.season_number or item.season_number < 1:
        raise ReleaseGroupConflict("电视剧缺少 TMDB ID 或季号，无法锁定制作组", review=True)
    version, group = version_and_group(item.title or "")
    if not group:
        raise ReleaseGroupConflict("未识别到标题末尾的制作组，等待人工确认", review=True)
    return int(item.tmdb_id), int(item.season_number), version, group


def _historical_winner(db: Session, item: RssItem, version: str) -> tuple[RssItem, str] | None:
    rows = db.query(RssItem).filter(
        RssItem.tmdb_id == item.tmdb_id,
        RssItem.season_number == item.season_number,
        RssItem.status.in_(("SUBMITTED", "CLEANED")),
        RssItem.qb_hash.is_not(None),
        RssItem.submitted_at.is_not(None),
    ).order_by(RssItem.submitted_at, RssItem.id).all()
    for row in rows:
        row_version, row_group = version_and_group(row.title or "")
        if row_version != version:
            continue
        if not row_group:
            raise ReleaseGroupConflict("历史投递的制作组无法识别，等待人工确认", review=True)
        return row, row_group
    return None


def claim_release_group(db: Session, item: RssItem) -> bool:
    """Reserve an unclaimed season before qB; return whether this item owns the claim."""
    key = _season_key(item)
    if key is None:
        return False
    tmdb_id, season, version, group = key
    query = db.query(RssReleaseGroupLock).filter_by(
        tmdb_id=tmdb_id, season_number=season, version_key=version
    )
    lock = query.first()
    if lock is None:
        winner = _historical_winner(db, item, version)
        lock = RssReleaseGroupLock(
            tmdb_id=tmdb_id,
            season_number=season,
            version_key=version,
            release_group=winner[1] if winner else group,
            item_id=winner[0].id if winner else item.id,
            state="SUBMITTED" if winner else "CLAIMING",
        )
        try:
            with db.begin_nested():
                db.add(lock)
                db.flush()
        except IntegrityError:
            db.expire_all()
            lock = query.one()
        else:
            db.commit()
    if lock.state == "CLAIMING":
        owner = db.get(RssItem, lock.item_id)
        if owner is not None and owner.status in {"SUBMITTED", "CLEANED"} and owner.qb_hash:
            lock.state = "SUBMITTED"
            db.commit()
        elif owner is not None and owner.status == "SUBMIT_FAILED":
            db.delete(lock)
            db.commit()
            return claim_release_group(db, item)
        elif lock.item_id != item.id:
            raise ReleaseGroupConflict("同季同版本制作组正在投递，稍后重试")
    if lock.state == "UNCERTAIN":
        raise ReleaseGroupConflict("同季同版本制作组的 qB 投递待核实，暂缓其他投递")
    if lock.release_group.casefold() != group.casefold():
        raise ReleaseGroupConflict(
            f"同季 {version} 已锁定制作组 {lock.release_group}，跳过 {group}",
            permanent=True,
        )
    return lock.state == "CLAIMING" and lock.item_id == item.id


def settle_release_group(db: Session, item: RssItem, state: str) -> None:
    """Persist qB acceptance or release a failed first claim in the caller transaction."""
    lock = db.query(RssReleaseGroupLock).filter_by(item_id=item.id, state="CLAIMING").first()
    if lock is None:
        return
    if state == "SUBMITTED":
        lock.state = "SUBMITTED"
        lock.updated_at = datetime.now()
    elif state == "UNCERTAIN":
        lock.state = "UNCERTAIN"
        lock.updated_at = datetime.now()
    else:
        db.delete(lock)


def confirm_uncertain_release_group(db: Session, item: RssItem) -> None:
    lock = db.query(RssReleaseGroupLock).filter(
        RssReleaseGroupLock.item_id == item.id,
        RssReleaseGroupLock.state.in_(("CLAIMING", "UNCERTAIN")),
    ).first()
    if lock is not None:
        lock.state = "SUBMITTED"
        lock.updated_at = datetime.now()
