"""RSS feed and item management API."""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from croniter import croniter
from pydantic import BaseModel, Field, StrictBool, field_validator
from sqlalchemy.orm import Session

from config.settings import DEFAULT_CONFIG, load_config, save_config
from database import get_db
from models import RssCd2UploadLog, RssFeed, RssItem
from services.mp_service import recognize_torrent_with_mp
from services.rss_filter_service import (
    normalize_global_rules,
    normalize_filter_rules,
)
from services.rss_service import (
    FeedPollInProgress,
    RecognitionConflict,
    SubmissionConflict,
    SubmissionValidationError,
    fetch_feed,
    cleanup_non_free_items,
    free_info_for_item,
    release_info_for_item,
    swarm_info_for_item,
    enrich_item_with_detail,
    feed_poll_guard,
    recognize_item as recognize_rss_item,
    redact_url,
    require_free_item,
    _is_due_dynamic_recheck,
    _reject_expired_free_approval,
    _requeue_stale_recognitions,
    _should_process_existing_item,
    reconcile_uncertain_submission,
    recheck_rss_item,
    submit_item,
    video_size_for_item,
    upsert_entries,
)
from services.rss_audit_service import (
    list_rss_item_events,
    record_rss_item_event,
    sanitize_rss_audit_value,
)


router = APIRouter()
logger = logging.getLogger(__name__)

_ERROR_LIMIT = 4096
_SECRET_KEYS = {
    "passkey",
    "token",
    "accesstoken",
    "password",
    "cookie",
    "setcookie",
    "rsscookieencryptionkey",
    "apikey",
    "authorization",
}
_SECRET_TEXT_RE = re.compile(
    r"(?i)\b(access_token|passkey|token|password|apikey|api_key|authorization)\b"
    r"(\s*[:=]\s*)((?:Bearer\s+)?)([^\s,;&]+)"
)
_STANDALONE_BEARER_RE = re.compile(
    r"(?m)(^|[:=]\s*)(?i:Bearer)(\s+)"
    r"(?=[^\s,;&]*[0-9._~+/=-])([^\s,;&]+)(?=\s*$|[,;&])"
)


def _safe_text(value: str) -> str:
    redacted = redact_url(value)
    redacted = _SECRET_TEXT_RE.sub(r"\1\2\3***", redacted)
    return _STANDALONE_BEARER_RE.sub(r"\1Bearer\2***", redacted)


class FeedPayload(BaseModel):
    name: str
    url: str | None = None
    save_path: str
    qb_config_id: str | None = None
    category: str | None = None
    tags: Any = None
    filter_rules: Any = None
    enabled: bool = True
    auto_submit: StrictBool = False


class GlobalRssRulesPayload(BaseModel):
    enabled: StrictBool = False
    media_types: list[str] = Field(default_factory=list)
    media_categories: list[str] = Field(default_factory=list)
    include_keywords: list[str] = Field(default_factory=list)
    exclude_keywords: list[str] = Field(default_factory=list)
    years: list[str] = Field(default_factory=list)
    resolutions: list[str] = Field(default_factory=list)
    required_tags: list[str] = Field(default_factory=list)
    exclude_tags: list[str] = Field(default_factory=list)
    free_only: StrictBool = False
    mode: Literal["manual", "auto"] = "manual"
    min_seeders: int | None = Field(default=None, ge=0)
    exclude_short_drama: StrictBool = False
    exclude_mp_subscribed: StrictBool = False
    version_policy: Literal["any", "normal_or_dv", "dv_only", "normal_only"] = "any"
    unknown_seeders: Literal["hold", "reject"] = "hold"
    unknown_version: Literal["hold", "reject"] = "hold"
    remove_torrent_after_completion: StrictBool = False
    same_release_group_after_first: StrictBool = False


class RssCd2UploadPayload(BaseModel):
    id: str | None = None
    name: str = ""
    enabled: StrictBool = False
    source_root: str = ""
    scan_root: str = ""
    scan_source: StrictBool = False
    source_completed_only: StrictBool = False
    target_dir: str = ""
    cron_expression: str = ""
    nas_ssh_host: str = ""
    nas_ssh_port: int | None = Field(default=None, ge=1, le=65535)


class RssCd2UploadRulesPayload(BaseModel):
    rules: list[RssCd2UploadPayload]


class RssCd2SourceScanPayload(BaseModel):
    rule_id: str | None = None


class DecisionPayload(BaseModel):
    decision: Literal["approve", "reject", "pending"]
    reason: str | None = None


class BatchRecognizePayload(BaseModel):
    item_ids: list[int] = Field(min_length=1, max_length=50)

    @field_validator("item_ids")
    @classmethod
    def validate_unique_item_ids(cls, value: list[int]) -> list[int]:
        if len(set(value)) != len(value):
            raise ValueError("item_ids must be unique")
        return value


class BatchRecheckPayload(BatchRecognizePayload):
    pass


def _safe_value(value: Any) -> Any:
    if isinstance(value, dict):
        safe = {}
        for key, item in value.items():
            normalized_key = str(key).casefold().replace("_", "").replace("-", "")
            safe[key] = "***" if normalized_key in _SECRET_KEYS else _safe_value(item)
        return safe
    if isinstance(value, list):
        return [_safe_value(item) for item in value]
    if isinstance(value, tuple):
        return [_safe_value(item) for item in value]
    if isinstance(value, str):
        return _safe_text(value)
    return value


def _safe_error(value: Any) -> str:
    return str(_safe_value(str(value or "")))[:_ERROR_LIMIT]


def _error_summary(feed_id: int, item_id: int | None, value: Any) -> dict[str, Any]:
    return {
        "feed_id": feed_id,
        "item_id": item_id,
        "message": _safe_error(value),
    }


def _stored_error(value: str | None) -> Any:
    if not value:
        return None
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return _safe_value(value)
    if not isinstance(parsed, dict) or not {
        "feed_id", "item_id", "message"
    }.issubset(parsed):
        return _safe_value(value)
    return _safe_value(parsed)


def _log_error(summary: dict[str, Any], label: str) -> None:
    logger.warning(
        "%s | feed_id=%s item_id=%s error=%s",
        label,
        summary["feed_id"],
        summary["item_id"],
        summary["message"],
    )


def _feed_dict(feed: RssFeed) -> dict[str, Any]:
    return {
        "feed_id": feed.id,
        "name": feed.name,
        "url": redact_url(feed.url),
        "qb_config_id": feed.qb_config_id,
        "save_path": feed.save_path,
        "category": feed.category,
        "tags": _safe_value(feed.tags),
        "filter_rules": _safe_value(feed.filter_rules),
        "enabled": feed.enabled,
        "auto_submit": feed.auto_submit,
        "last_fetched_at": feed.last_fetched_at,
        "last_http_status": feed.last_http_status,
        "last_error": _safe_value(feed.last_error),
        "created_at": feed.created_at,
        "updated_at": feed.updated_at,
    }


def _item_dict(item: RssItem) -> dict[str, Any]:
    return {
        "item_id": item.id,
        "feed_id": item.feed_id,
        "guid": _safe_value(item.guid),
        "title": item.title,
        "download_url": redact_url(item.download_url or "") if item.download_url else None,
        "published_at": item.published_at,
        "raw_data": _safe_value(item.raw_data),
        "free_info": free_info_for_item(item),
        "video_size": video_size_for_item(item),
        "release_info": _safe_value(release_info_for_item(item)),
        "swarm_info": swarm_info_for_item(item),
        "recognition_data": _safe_value(item.recognition_data),
        "status": item.status,
        "decision": item.decision,
        "decision_reason": _safe_value(item.decision_reason),
        "qb_hash": item.qb_hash,
        "submitted_at": item.submitted_at,
        "last_error": _stored_error(item.last_error),
        "tmdb_id": item.tmdb_id,
        "season_number": item.season_number,
        "episode_numbers": item.episode_numbers,
        "recheck_reason": item.recheck_reason,
        "next_recheck_at": item.next_recheck_at,
        "last_rechecked_at": item.last_rechecked_at,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    }


_MEDIA_TYPE_GROUPS = {
    "电视剧": {"电视剧", "电视", "剧集", "tv", "series", "show"},
    "电影": {"电影", "movie"},
    "综艺": {"综艺", "variety", "show_variety"},
    "纪录片": {"纪录片", "documentary", "doc"},
    "动漫": {"动漫", "动画", "anime"},
}


def _matches_media_type(item: RssItem, requested: str) -> bool:
    recognition = item.recognition_data if isinstance(item.recognition_data, dict) else {}
    actual = str(recognition.get("media_type") or "").strip().casefold()
    wanted = str(requested or "").strip().casefold()
    group = _MEDIA_TYPE_GROUPS.get(wanted)
    if group:
        return actual in {value.casefold() for value in group}
    return actual == wanted


def _matches_category(item: RssItem, requested: str) -> bool:
    recognition = item.recognition_data if isinstance(item.recognition_data, dict) else {}
    actual = str(recognition.get("category") or "").strip().casefold()
    return actual == str(requested or "").strip().casefold()


def _matches_keyword(item: RssItem, keyword: str) -> bool:
    needle = keyword.casefold()
    recognition = item.recognition_data if isinstance(item.recognition_data, dict) else {}
    raw_data = item.raw_data if isinstance(item.raw_data, dict) else {}
    values = [
        item.title,
        raw_data.get("title"),
        recognition.get("tmdb_name"),
        recognition.get("title"),
        recognition.get("original_title"),
        recognition.get("category"),
    ]
    return any(needle in str(value).casefold() for value in values if value)


def _validated_feed_values(
    payload: FeedPayload,
    *,
    existing_url: str | None = None,
) -> dict[str, Any]:
    name = payload.name.strip()
    url = (payload.url or "").strip() or (existing_url or "").strip()
    save_path = payload.save_path.strip()
    if not name or not url or not save_path:
        raise HTTPException(
            status_code=400,
            detail="name, url and save_path are required",
        )

    qb_config_id = (payload.qb_config_id or "").strip() or None
    if qb_config_id is not None:
        configured_ids = {
            str(config.get("id"))
            for config in load_config().get("qb_configs", [])
            if config.get("id") is not None
        }
        if qb_config_id not in configured_ids:
            raise HTTPException(status_code=400, detail="qB config not found")

    return {
        "name": name,
        "url": url,
        "qb_config_id": qb_config_id,
        "save_path": save_path,
        "category": payload.category.strip() if payload.category else None,
        "tags": payload.tags,
        "filter_rules": normalize_filter_rules(payload.filter_rules),
        "enabled": payload.enabled,
        "auto_submit": payload.auto_submit is True,
    }


def _recognize_item(
    db: Session,
    item: RssItem,
    rules: Any = None,
    global_rules: Any = None,
) -> tuple[bool, dict[str, Any] | None]:
    if global_rules is None:
        global_rules = normalize_global_rules(
            load_config().get("rss_global_rules", {})
        )
    return recognize_rss_item(
        db,
        item,
        rules,
        global_rules=global_rules,
        recognizer=recognize_torrent_with_mp,
    )


@router.get("/rss/automation/config")
def get_rss_automation_config():
    return normalize_global_rules(load_config().get("rss_global_rules", {}))


@router.put("/rss/automation/config")
def update_rss_automation_config(payload: GlobalRssRulesPayload):
    config = load_config()
    normalized = normalize_global_rules(payload.model_dump())
    save_config({"rss_global_rules": normalized})
    return normalized


@router.get("/rss/feeds")
def list_feeds(db: Session = Depends(get_db)):
    feeds = db.query(RssFeed).order_by(RssFeed.id.desc()).all()
    return [_feed_dict(feed) for feed in feeds]


@router.post("/rss/feeds")
def create_feed(payload: FeedPayload, db: Session = Depends(get_db)):
    feed = RssFeed(**_validated_feed_values(payload))
    db.add(feed)
    db.commit()
    db.refresh(feed)
    return _feed_dict(feed)


@router.put("/rss/feeds/{feed_id}")
def update_feed(feed_id: int, payload: FeedPayload, db: Session = Depends(get_db)):
    feed = db.get(RssFeed, feed_id)
    if feed is None:
        raise HTTPException(status_code=404, detail="RSS feed not found")
    for key, value in _validated_feed_values(payload, existing_url=feed.url).items():
        setattr(feed, key, value)
    db.commit()
    db.refresh(feed)
    return _feed_dict(feed)


@router.delete("/rss/feeds/{feed_id}")
def delete_feed(feed_id: int, db: Session = Depends(get_db)):
    feed = db.get(RssFeed, feed_id)
    if feed is None:
        raise HTTPException(status_code=404, detail="RSS feed not found")
    db.delete(feed)
    db.commit()
    return {"message": "Deleted successfully"}


@router.post("/rss/feeds/{feed_id}/poll")
def poll_feed(feed_id: int, db: Session = Depends(get_db)):
    try:
        with feed_poll_guard(feed_id):
            return _poll_feed_route(feed_id, db)
    except FeedPollInProgress as exc:
        raise HTTPException(status_code=409, detail="RSS 订阅正在刷新，请稍后再试") from exc


def _poll_feed_route(feed_id: int, db: Session = Depends(get_db)):
    feed = db.get(RssFeed, feed_id)
    if feed is None:
        raise HTTPException(status_code=404, detail="RSS feed not found")

    fetched = fetch_feed(feed, db)
    global_rules = normalize_global_rules(
        load_config().get("rss_global_rules", {})
    )
    existing_ids = {
        row_id
        for (row_id,) in db.query(RssItem.id).filter(RssItem.feed_id == feed.id).all()
    }
    items = upsert_entries(db, feed, fetched.entries)
    db.commit()
    requeued_recognition_ids = _requeue_stale_recognitions(db, feed.id)
    all_items = (
        db.query(RssItem)
        .filter(RssItem.feed_id == feed.id)
        .order_by(RssItem.id.desc())
        .all()
    )
    new_items = {
        item.id: item
        for item in items
        if item.id not in existing_ids
    }
    created = len(new_items)
    recognized = 0
    recognition_failed = 0
    errors = [
        _error_summary(feed.id, None, entry.get("reason"))
        for entry in fetched.skipped
        if entry.get("reason")
    ]
    if feed.last_error:
        errors.append(_error_summary(feed.id, None, feed.last_error))
    errors.extend(_error_summary(feed.id, None, warning) for warning in fetched.warnings)
    for error in errors:
        _log_error(error, "RSS poll issue")

    auto_submit_enabled = (
        feed.auto_submit and normalize_filter_rules(feed.filter_rules)["mode"] == "auto"
    )
    process_items = list(new_items.values()) + [
        item for item in all_items if item.id not in new_items
    ]
    for item in process_items:
        is_new = item.id in new_items
        is_requeued = item.id in requeued_recognition_ids
        due_recheck = not is_new and _is_due_dynamic_recheck(item)
        needs_recognition = is_new or is_requeued
        error = None
        if is_new or is_requeued:
            if item.status in {"RECOGNIZING", "SUBMITTING", "SUBMITTED", "CLEANED"}:
                continue
            enrich_item_with_detail(db, item)
            success, error = _recognize_item(
                db,
                item,
                feed.filter_rules,
                global_rules=global_rules,
            )
            if success:
                db.refresh(item)
        elif not _should_process_existing_item(item):
            continue
        elif due_recheck:
            recheck_rss_item(db, item)
            db.refresh(item)
            success = True
        elif (
            auto_submit_enabled
            and item.decision == "pending"
            and not item.recognition_data
        ):
            needs_recognition = True
            enrich_item_with_detail(db, item)
            success, error = _recognize_item(
                db,
                item,
                feed.filter_rules,
                global_rules=global_rules,
            )
            if success:
                db.refresh(item)
        elif auto_submit_enabled and item.decision == "approve":
            success = True
        else:
            continue
        if success:
            if needs_recognition:
                recognized += 1
            if auto_submit_enabled and item.decision == "approve":
                try:
                    if normalize_filter_rules(feed.filter_rules)["free_only"]:
                        if _reject_expired_free_approval(db, item):
                            continue
                        require_free_item(item, rules=feed.filter_rules)
                    submitted = submit_item(db, item, feed)
                    if submitted.status == "SUBMIT_FAILED":
                        submit_error = _error_summary(
                            feed.id, submitted.id, submitted.last_error
                        )
                        errors.append(submit_error)
                        _log_error(submit_error, "RSS auto-submit failed")
                except (SubmissionConflict, SubmissionValidationError) as exc:
                    submit_error = _error_summary(feed.id, item.id, exc)
                    errors.append(submit_error)
                    _log_error(submit_error, "RSS auto-submit skipped")
            elif auto_submit_enabled:
                blocked_error = _error_summary(
                    feed.id, item.id, item.decision_reason or "规则未批准投递"
                )
                errors.append(blocked_error)
                _log_error(blocked_error, "RSS auto-submit blocked by rule")
        elif error:
            recognition_failed += 1
            errors.append(error)

    return {
        "feed_id": feed.id,
        "fetched": len(fetched.entries),
        "created": created,
        "recognized": recognized,
        "recognition_failed": recognition_failed,
        "skipped": len(fetched.skipped),
        "warnings": fetched.warnings,
        "errors": errors,
    }


@router.get("/rss/items")
def list_items(
    feed_id: int | None = None,
    status: str | None = None,
    media_type: str | None = None,
    category: str | None = None,
    free_status: Literal["all", "free", "not_free", "unknown"] | None = None,
    keyword: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    query = db.query(RssItem)
    if feed_id is not None:
        query = query.filter(RssItem.feed_id == feed_id)
    if status:
        query = query.filter(RssItem.status == status)
    start = (page - 1) * page_size
    if not (keyword and keyword.strip() or media_type or category or free_status not in (None, "all")):
        total = query.count()
        page_items = query.order_by(RssItem.id.desc()).offset(start).limit(page_size).all()
        return {"items": [_item_dict(item) for item in page_items], "total": total, "page": page, "page_size": page_size}

    items = query.order_by(RssItem.id.desc()).all()
    if keyword and keyword.strip():
        items = [item for item in items if _matches_keyword(item, keyword.strip())]
    if media_type:
        items = [item for item in items if _matches_media_type(item, media_type)]
    if category:
        items = [item for item in items if _matches_category(item, category)]
    if free_status and free_status != "all":
        items = [
            item
            for item in items
            if free_info_for_item(item)["status"] == free_status
        ]
    total = len(items)
    page_items = items[start:start + page_size]
    return {
        "items": [_item_dict(item) for item in page_items],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.post("/rss/items/cleanup-non-free")
def cleanup_non_free_rss_items(
    feed_id: int | None = None,
    db: Session = Depends(get_db),
):
    """检查并保留非免费 RSS 历史记录；兼容旧版清理入口。"""
    return cleanup_non_free_items(db, feed_id=feed_id)


@router.post("/rss/items/cleanup-completed")
def cleanup_completed_rss_items(
    feed_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
):
    from services.rss_download_cleanup_service import cleanup_completed_rss_downloads

    return cleanup_completed_rss_downloads(db, feed_id=feed_id)


@router.get("/rss/cd2-upload/logs")
def list_rss_cd2_upload_logs(
    status: Literal["success", "miss", "retry", "failed"] | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
):
    query = db.query(RssCd2UploadLog)
    if status:
        query = query.filter(RssCd2UploadLog.status == status)
    total = query.count()
    logs = query.order_by(RssCd2UploadLog.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
    return {"total": total, "items": [
        {"id": log.id, "created_at": log.created_at.isoformat(timespec="seconds"), "origin": log.origin,
         "phase": log.phase, "status": log.status, "rss_item_id": log.rss_item_id, "source_path": log.source_path,
         "target_path": log.target_path, "detail": log.detail}
        for log in logs
    ]}


@router.get("/rss/cd2-upload/config")
def get_rss_cd2_upload_config():
    from services.rss_cd2_upload_service import get_upload_rules

    defaults = DEFAULT_CONFIG["rss_cd2_upload"]
    return {"rules": [{**{key: rule.get(key, default) for key, default in defaults.items()},
                        "id": rule["id"], "name": rule.get("name", "")} for rule in get_upload_rules(load_config())]}


@router.put("/rss/cd2-upload/config")
def update_rss_cd2_upload_config(payload: RssCd2UploadRulesPayload):
    from services.rss_cd2_upload_service import get_upload_settings
    from services.scheduler_service import sync_rss_cd2_upload_job

    rules = []
    for rule in payload.rules:
        config = {key: value.strip() if isinstance(value, str) else value for key, value in rule.model_dump().items()}
        config["id"] = config["id"] or uuid4().hex
        rules.append(config)
    config = {"rules": rules}
    try:
        get_upload_settings({"rss_cd2_upload": config})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    save_config({"rss_cd2_upload": config})
    sync_rss_cd2_upload_job()
    return config


@router.get("/rss/cd2-upload/status")
def get_rss_cd2_upload_status():
    from services.scheduler_service import get_rss_cd2_source_status

    return get_rss_cd2_source_status()


@router.post("/rss/cd2-upload/scan-source", status_code=202)
def scan_rss_cd2_source_directories(payload: RssCd2SourceScanPayload | None = None):
    from services.scheduler_service import trigger_manual_source_scan

    rule_id = (payload.rule_id or "").strip() or None if payload else None
    try:
        return trigger_manual_source_scan(rule_id=rule_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/rss/cleanup/config")
def get_rss_cleanup_config():
    cfg = load_config().get("rss_cleanup_job", {}) or {}
    return {
        "cron_expression": cfg.get("cron_expression", "0 3 * * *"),
        "is_active": bool(cfg.get("is_active")),
        "last_run_at": cfg.get("last_run_at"),
    }


@router.put("/rss/cleanup/config")
def update_rss_cleanup_config(payload: dict[str, Any]):
    cron_expression = str(payload.get("cron_expression") or "").strip()
    if not croniter.is_valid(cron_expression):
        raise HTTPException(status_code=400, detail="无效的 Cron 表达式")
    cfg = load_config().get("rss_cleanup_job", {}) or {}
    cfg.update(
        {
            "cron_expression": cron_expression,
            "is_active": bool(payload.get("is_active", False)),
        }
    )
    save_config({"rss_cleanup_job": cfg})
    try:
        from services.scheduler_service import sync_rss_cleanup_job

        sync_rss_cleanup_job()
    except Exception as exc:
        logger.exception("RSS cleanup scheduler update failed")
        raise HTTPException(status_code=500, detail="清理任务调度更新失败") from exc
    return get_rss_cleanup_config()


@router.get("/rss/items/{item_id}")
def get_item(item_id: int, db: Session = Depends(get_db)):
    item = db.get(RssItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="RSS item not found")
    return _item_dict(item)


@router.get("/rss/items/{item_id}/events")
def get_item_events(item_id: int, db: Session = Depends(get_db)):
    if db.get(RssItem, item_id) is None:
        raise HTTPException(status_code=404, detail="RSS 条目不存在")
    events = list_rss_item_events(db, item_id)
    return {
        "events": [
            {
                "event_id": event.id,
                "event_type": event.event_type,
                "from_status": event.from_status,
                "to_status": event.to_status,
                "reason": sanitize_rss_audit_value(event.reason),
                "details": sanitize_rss_audit_value(event.details),
                "created_at": event.created_at,
            }
            for event in events
        ]
    }


@router.post("/rss/items/{item_id}/refresh-detail")
def refresh_item_detail(item_id: int, db: Session = Depends(get_db)):
    item = db.get(RssItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="RSS item not found")
    enrich_item_with_detail(db, item, force=True)
    refreshed = db.get(RssItem, item_id)
    return _item_dict(refreshed)


@router.post("/rss/items/{item_id}/recognize")
def recognize_item(item_id: int, db: Session = Depends(get_db)):
    item = db.get(RssItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="RSS item not found")
    feed = db.get(RssFeed, item.feed_id)
    try:
        _recognize_item(db, item, feed.filter_rules if feed else None)
    except RecognitionConflict as exc:
        raise HTTPException(status_code=409, detail=_safe_error(exc)) from exc
    refreshed = db.get(RssItem, item_id)
    return _item_dict(refreshed)


@router.post("/rss/items/{item_id}/recheck")
def recheck_item(item_id: int, db: Session = Depends(get_db)):
    item = db.get(RssItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="RSS 条目不存在")
    try:
        if item.status == "SUBMISSION_UNCERTAIN":
            refreshed = reconcile_uncertain_submission(db, item)
        else:
            refreshed = recheck_rss_item(db, item)
    except RecognitionConflict as exc:
        raise HTTPException(status_code=409, detail=_safe_error(exc)) from exc
    except SubmissionConflict as exc:
        raise HTTPException(status_code=409, detail=_safe_error(exc)) from exc
    except SubmissionValidationError as exc:
        raise HTTPException(status_code=400, detail=_safe_error(exc)) from exc
    return _item_dict(refreshed)


@router.post("/rss/items/batch-recheck")
def batch_recheck_items(
    payload: BatchRecheckPayload,
    db: Session = Depends(get_db),
):
    requested_ids = list(dict.fromkeys(payload.item_ids))
    items = {
        item.id: item
        for item in db.query(RssItem)
        .filter(RssItem.id.in_(requested_ids))
        .all()
    }
    results: list[dict[str, Any]] = []
    rechecked = 0
    reconciled = 0
    failed = 0
    skipped = 0

    for item_id in requested_ids:
        item = items.get(item_id)
        if item is None:
            skipped += 1
            results.append({"item_id": item_id, "status": "skipped", "reason": "not_found"})
            continue
        try:
            if item.status == "SUBMISSION_UNCERTAIN":
                refreshed = reconcile_uncertain_submission(db, item)
                if refreshed.status == "SUBMITTED":
                    reconciled += 1
                    results.append({"item_id": item_id, "status": "reconciled"})
                else:
                    failed += 1
                    results.append(
                        {
                            "item_id": item_id,
                            "status": "failed",
                            "error": _safe_error(refreshed.last_error),
                        }
                    )
                continue
            if item.status in {"RECOGNIZING", "SUBMITTING", "SUBMITTED", "CLEANED"} or item.qb_hash:
                skipped += 1
                results.append(
                    {
                        "item_id": item_id,
                        "status": "skipped",
                        "reason": str(item.status or "submitted").lower(),
                    }
                )
                continue
            if not isinstance(item.recognition_data, dict) or not item.recognition_data:
                skipped += 1
                results.append(
                    {"item_id": item_id, "status": "skipped", "reason": "not_recognized"}
                )
                continue
            recheck_rss_item(db, item)
            rechecked += 1
            results.append({"item_id": item_id, "status": "rechecked"})
        except (RecognitionConflict, SubmissionConflict) as exc:
            db.rollback()
            skipped += 1
            results.append(
                {"item_id": item_id, "status": "skipped", "reason": _safe_error(exc)}
            )
        except Exception as exc:
            db.rollback()
            failed += 1
            results.append(
                {"item_id": item_id, "status": "failed", "error": _safe_error(exc)}
            )

    return {
        "rechecked": rechecked,
        "reconciled": reconciled,
        "failed": failed,
        "skipped": skipped,
        "results": results,
    }


@router.post("/rss/items/batch-recognize")
def batch_recognize_items(
    payload: BatchRecognizePayload,
    db: Session = Depends(get_db),
):
    requested_ids = list(dict.fromkeys(payload.item_ids))
    items = {
        item.id: item
        for item in db.query(RssItem)
        .filter(RssItem.id.in_(requested_ids))
        .all()
    }
    results: list[dict[str, Any]] = []
    recognized = 0
    failed = 0
    skipped = 0
    non_recognizable_statuses = {"SUBMITTED", "SUBMITTING", "RECOGNIZING"}

    for item_id in requested_ids:
        item = items.get(item_id)
        if item is None:
            skipped += 1
            results.append(
                {"item_id": item_id, "status": "skipped", "reason": "not_found"}
            )
            continue

        if item.status in non_recognizable_statuses or item.qb_hash:
            skipped += 1
            results.append(
                {
                    "item_id": item_id,
                    "status": "skipped",
                    "reason": str(item.status or "submitted").lower(),
                }
            )
            continue

        feed = db.get(RssFeed, item.feed_id)
        try:
            success, error = _recognize_item(
                db,
                item,
                feed.filter_rules if feed else None,
            )
        except RecognitionConflict as exc:
            db.rollback()
            skipped += 1
            results.append(
                {
                    "item_id": item_id,
                    "status": "skipped",
                    "reason": _safe_error(exc),
                }
            )
            continue
        except Exception as exc:
            db.rollback()
            failed += 1
            results.append(
                {
                    "item_id": item_id,
                    "status": "failed",
                    "error": _safe_error(exc),
                }
            )
            continue

        if success:
            recognized += 1
            results.append({"item_id": item_id, "status": "recognized"})
        else:
            failed += 1
            results.append(
                {
                    "item_id": item_id,
                    "status": "failed",
                    "error": _safe_error(error) if error else None,
                }
            )

        db.get(RssItem, item_id)

    return {
        "recognized": recognized,
        "failed": failed,
        "skipped": skipped,
        "results": results,
    }


@router.post("/rss/items/{item_id}/decision")
def decide_item(
    item_id: int,
    payload: DecisionPayload,
    db: Session = Depends(get_db),
):
    item = db.get(RssItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="RSS item not found")

    reason = (payload.reason or "").strip() or None
    if payload.decision == "reject" and reason is None:
        raise HTTPException(status_code=400, detail="Reject reason is required")

    previous_decision = item.decision
    previous_reason = item.decision_reason
    item.decision = payload.decision
    item.decision_reason = reason
    if (previous_decision, previous_reason) != (item.decision, item.decision_reason):
        record_rss_item_event(
            db,
            item,
            "decision_changed",
            from_status=item.status,
            to_status=item.status,
            reason=reason,
            details={
                "previous_decision": previous_decision,
                "decision": item.decision,
                "previous_reason": previous_reason,
                "decision_reason": item.decision_reason,
            },
        )
    db.commit()
    db.refresh(item)
    return _item_dict(item)


@router.post("/rss/items/{item_id}/submit")
def submit_rss_item(item_id: int, db: Session = Depends(get_db)):
    item = db.get(RssItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="RSS item not found")
    feed = db.get(RssFeed, item.feed_id)
    if feed is None:
        raise HTTPException(status_code=400, detail="RSS feed not found")
    try:
        submitted = submit_item(db, item, feed)
    except SubmissionConflict as exc:
        raise HTTPException(status_code=409, detail=_safe_error(exc)) from exc
    except SubmissionValidationError as exc:
        raise HTTPException(status_code=400, detail=_safe_error(exc)) from exc
    return _item_dict(submitted)
