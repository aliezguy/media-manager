"""网盘媒体库版本清理与补全管理 REST API。

只读扫描/预览/候选查询与管理写操作分离；所有写操作复用 automation.authorize 鉴权。
前端仅提交持久化方案 ID、修订号与条目 ID，绝不接受客户端裸路径作为删除授权。
"""
from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from database import SessionLocal, get_db
from models import (
    VersionCleanupCompletionTask,
    VersionCleanupExecutionLog,
    VersionCleanupPlan,
    VersionCleanupRule,
    VersionCleanupScan,
)
from routers.automation import authorize
from services.automation import Telegram, now, read as read_auto_state, write as write_auto_state
from services.version_cleanup.completion import (
    _serialize_task,
    advance_completion_task,
    cancel_completion_task,
    create_mp_subscription_action,
    discover_completion_candidates,
    pause_completion_task,
    recommend_incomplete_versions,
    revoke_preauth_cleanup,
    submit_completion_download,
    tick_completion_tasks,
)
from services.version_cleanup.executor import (
    build_final_preview,
    confirm_cleanup_plan,
    execute_cleanup_plan,
    reconcile_execution_batch,
    rollback_recycle_batch,
    update_plan_draft,
)
from services.version_cleanup.rules import DEFAULT_RULES, resolve_effective_rules
from services.version_cleanup.scanner import (
    cancel_scan,
    create_queued_scan,
    list_target_libraries,
    run_library_scan,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/version-cleanup")


class StrictPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ScanRequest(StrictPayload):
    library_id: str = Field(..., min_length=1, max_length=64)
    scope_kind: Literal["category", "years", "shows", "season"] | None = None
    source: str = ""
    category: str = ""
    year: str = ""
    query: str = ""
    tmdb_id: int | None = None
    season_number: int | None = None
    selected_paths: list[str] = Field(default_factory=list)
    force_refresh: bool = False
    async_mode: bool = False


class RuleUpdatePayload(StrictPayload):
    scope_type: Literal["global", "category", "show", "season", "variety_baseline"] = "global"
    scope_key: str = "default"
    config: dict[str, Any] = Field(default_factory=dict)
    telegram_events: dict[str, bool] | None = None


class DraftUpdatePayload(StrictPayload):
    season_key: str | None = None
    locked_versions: dict[str, bool] | None = None
    manual_overrides: dict[str, str] | None = None
    file_overrides: dict[str, str] | None = None
    execution_mode: Literal["direct_delete", "permanent_delete", "recycle", "preview_only"] | None = None
    allow_incomplete_exception: bool | None = None
    exception_keep_version_key: str | None = None
    restore_recommended: bool = False


class PreviewPayload(StrictPayload):
    selected_season_keys: list[str] | None = None
    selected_file_ids: list[str] | None = None
    execution_mode: Literal["direct_delete", "permanent_delete", "recycle", "preview_only"] | None = None


class ConfirmPlanPayload(StrictPayload):
    revision: int = Field(..., ge=1)
    execution_mode: Literal["direct_delete", "permanent_delete", "recycle", "preview_only"] = "direct_delete"
    selected_season_keys: list[str] | None = None
    selected_file_ids: list[str] | None = None
    confirm_complete_elimination: bool = False
    confirm_permanent_delete: bool = False
    confirm_incomplete_exception_seasons: list[str] = Field(default_factory=list)
    cleanup_qb: bool = False
    confirmed_qb_hashes: list[str] = Field(default_factory=list)


class ExecutePlanPayload(StrictPayload):
    revision: int = Field(..., ge=1)
    confirmation_id: str | None = None


class SelectionSummaryPayload(StrictPayload):
    selected_season_keys: list[str] = Field(default_factory=list)


class CompletionDownloadPayload(StrictPayload):
    plan_id: str = Field(..., min_length=1)
    plan_revision: int = Field(..., ge=1)
    season_key: str = Field(..., min_length=1)
    mode: Literal["patch_same_version", "redownload_complete", "wait_resource"]
    target_version_key: str = ""
    selected_resources: list[dict[str, Any]] = Field(default_factory=list)
    qb_instance_id: str = ""
    save_path: str = ""
    selective_episodes: list[int] | None = None
    confirm_paused_probe: bool = False
    preauth_cleanup_file_ids: list[str] | None = None


class MpSubscribePayload(StrictPayload):
    plan_id: str = Field(..., min_length=1)
    season_key: str = Field(..., min_length=1)
    tmdb_id: int = Field(..., ge=1)
    show_title: str = Field(..., min_length=1)
    season_number: int = Field(..., ge=1)
    filter_rules: dict[str, Any] = Field(default_factory=dict)
    downloader: str = ""


def _background_scan_worker(scan_id: str, library_id: str, filters: dict[str, Any], force_refresh: bool) -> None:
    db = SessionLocal()
    try:
        run_library_scan(
            db,
            library_id=library_id,
            filters=filters,
            force_refresh=force_refresh,
            scan_id=scan_id,
            existing_scan=True,
        )
    except Exception as exc:
        logger.exception("后台版本扫描失败 | scan_id=%s", scan_id)
        db.rollback()
        row = db.get(VersionCleanupScan, scan_id)
        if row:
            row.status = "failed"
            row.error = str(exc)
            row.finished_at = now()
            row.updated_at = now()
            db.commit()
    finally:
        db.close()


# =============================================================================
# 只读端点（绝不触发删除、移动、下载或订阅）
# =============================================================================

@router.get("/libraries")
def get_libraries():
    return list_target_libraries()


@router.get("/rules")
def get_rules(
    library_id: str = "",
    category: str = "",
    tmdb_id: int | None = None,
    season_number: int | None = None,
    db: Session = Depends(get_db),
):
    eff = resolve_effective_rules(
        db,
        library_id=library_id,
        category=category,
        tmdb_id=tmdb_id,
        season_number=season_number,
    )
    all_overrides = [
        {
            "id": r.id,
            "scope_type": r.scope_type,
            "scope_key": r.scope_key,
            "config": r.config,
            "updated_at": r.updated_at.isoformat() if r.updated_at else None,
        }
        for r in db.query(VersionCleanupRule).order_by(VersionCleanupRule.updated_at.desc()).all()
    ]
    tg = Telegram(**read_auto_state(db, "telegram"))
    return {
        "defaults": DEFAULT_RULES,
        "effective": eff["rules"],
        "sources": eff["sources"],
        "overrides": all_overrides,
        "telegram_events": {
            "cleanup_error": bool(tg.events.get("cleanup_error", True)),
            "cleanup_done": bool(tg.events.get("cleanup_done", True)),
            "cleanup_summary": bool(tg.events.get("cleanup_summary", False)),
        },
    }


@router.post("/scans")
def start_scan(payload: ScanRequest, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    filters = {
        "scope_kind": payload.scope_kind,
        "source": payload.source,
        "category": payload.category,
        "year": payload.year,
        "query": payload.query,
        "tmdb_id": payload.tmdb_id,
        "season_number": payload.season_number,
        "selected_paths": payload.selected_paths,
    }
    try:
        if payload.async_mode:
            queued = create_queued_scan(
                db,
                library_id=payload.library_id,
                filters=filters,
                force_refresh=payload.force_refresh,
            )
            background_tasks.add_task(
                _background_scan_worker,
                queued["scan_id"],
                payload.library_id,
                queued["filters"],
                payload.force_refresh,
            )
            return {
                "scan_id": queued["scan_id"],
                "status": "queued",
                "library_id": queued["library_id"],
                "account_key": queued["account_key"],
                "root_path": queued["root_path"],
                "scope": queued["scope"],
            }
        return run_library_scan(
            db,
            library_id=payload.library_id,
            filters=filters,
            force_refresh=payload.force_refresh,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        logger.exception("版本扫描失败")
        raise HTTPException(502, f"扫描失败: {exc}") from exc


@router.get("/scans")
def list_scans(limit: int = Query(20, ge=1, le=100), db: Session = Depends(get_db)):
    rows = db.query(VersionCleanupScan).order_by(VersionCleanupScan.created_at.desc()).limit(limit).all()
    out = []
    for r in rows:
        plan = (
            db.query(VersionCleanupPlan)
            .filter_by(scan_id=r.id)
            .order_by(VersionCleanupPlan.created_at.desc())
            .first()
        )
        out.append({
            "scan_id": r.id,
            "plan_id": plan.id if plan else None,
            "plan_revision": plan.revision if plan else None,
            "library_id": r.library_id,
            "account_key": r.account_key,
            "root_path": r.root_path,
            "root_role": r.root_role,
            "status": r.status,
            "filters": r.filters,
            "scope": (r.filters or {}).get("scope") if isinstance(r.filters, dict) else None,
            "progress": r.progress,
            "summary": r.summary,
            "error": r.error,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None,
        })
    return {"items": out}


@router.get("/scans/{scan_id}")
def get_scan_detail(scan_id: str, db: Session = Depends(get_db)):
    row = db.get(VersionCleanupScan, scan_id)
    if not row:
        raise HTTPException(404, "扫描记录不存在")
    plan = (
        db.query(VersionCleanupPlan)
        .filter_by(scan_id=row.id)
        .order_by(VersionCleanupPlan.created_at.desc())
        .first()
    )
    return {
        "scan_id": row.id,
        "plan_id": plan.id if plan else None,
        "plan_revision": plan.revision if plan else None,
        "library_id": row.library_id,
        "account_key": row.account_key,
        "root_path": row.root_path,
        "root_role": row.root_role,
        "status": row.status,
        "scope": (row.filters or {}).get("scope") if isinstance(row.filters, dict) else None,
        "progress": row.progress,
        "summary": row.summary,
        "error": row.error,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


@router.post("/scans/{scan_id}/cancel")
def cancel_scan_endpoint(scan_id: str, db: Session = Depends(get_db)):
    cancel_scan(scan_id)
    row = db.get(VersionCleanupScan, scan_id)
    if row and row.status in {"queued", "running"}:
        row.status = "cancelled"
        row.finished_at = now()
        row.updated_at = now()
        db.commit()
    return {"scan_id": scan_id, "status": "cancelled"}


@router.get("/plans/{plan_id}")
def get_plan(
    plan_id: str,
    filter_type: str = "all",
    sort_by: str = "size",
    sort_order: Literal["asc", "desc"] = "desc",
    query: str = "",
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    plan = db.get(VersionCleanupPlan, plan_id)
    if not plan:
        raise HTTPException(404, "清理方案不存在")
    seasons = list((plan.seasons or {}).values())
    q = query.strip().casefold()
    if q:
        seasons = [
            s for s in seasons
            if q in str(s.get("show_title") or "").casefold()
            or q == str(s.get("tmdb_id") or "")
        ]

    if filter_type == "cleanable":
        seasons = [s for s in seasons if s["stats"]["selected_delete_file_count"] > 0 and not s.get("protected")]
    elif filter_type == "multiple_complete":
        seasons = [s for s in seasons if s.get("season_status") == "multiple_complete"]
    elif filter_type == "all_incomplete":
        seasons = [s for s in seasons if s.get("season_status") == "all_incomplete"]
    elif filter_type == "completable":
        seasons = [s for s in seasons if s.get("has_completable_candidate")]
    elif filter_type == "manual_review":
        seasons = [s for s in seasons if s.get("season_status") == "manual_review" or s.get("protected") or s.get("has_tie_manual_review")]

    reverse = sort_order == "desc"

    def _sort_key(s: dict[str, Any]):
        if sort_by == "incomplete_count":
            return s["stats"]["incomplete_version_count"]
        if sort_by == "missing_count":
            return min((v.get("missing_count", 0) for v in s.get("versions") or []), default=0)
        if sort_by == "version_count":
            return s["stats"]["version_count"]
        if sort_by == "title":
            return str(s.get("show_title") or "")
        return s["stats"]["selected_delete_bytes"]

    seasons.sort(key=_sort_key, reverse=reverse)
    total = len(seasons)
    all_filtered_keys = [s["season_key"] for s in seasons if s.get("batch_eligible")]
    start = (page - 1) * page_size
    paged = seasons[start : start + page_size]

    return {
        "plan_id": plan.id,
        "revision": plan.revision,
        "scan_id": plan.scan_id,
        "library_id": plan.library_id,
        "account_key": plan.account_key,
        "root_path": plan.root_path,
        "scope": (plan.rules_snapshot or {}).get("_scope") if isinstance(plan.rules_snapshot, dict) else None,
        "status": plan.status,
        "execution_mode": plan.execution_mode,
        "summary": plan.summary,
        "confirmation": plan.confirmation,
        "total": total,
        "page": page,
        "page_size": page_size,
        "all_filtered_batch_keys": all_filtered_keys,
        "seasons": paged,
    }


@router.post("/plans/{plan_id}/selection-summary")
def plan_selection_summary(plan_id: str, payload: SelectionSummaryPayload, db: Session = Depends(get_db)):
    plan = db.get(VersionCleanupPlan, plan_id)
    if not plan:
        raise HTTPException(404, "清理方案不存在")
    seasons_map = plan.seasons or {}
    selected = [seasons_map[k] for k in payload.selected_season_keys if k in seasons_map]
    show_set = {(s.get("category"), s.get("tmdb_id") or s.get("show_title")) for s in selected}
    return {
        "shows": len(show_set),
        "seasons": len(selected),
        "versions": sum(
            len([v for v in (s.get("versions") or []) if v.get("recommendation") in {"delete_incomplete", "eliminate_complete"}])
            for s in selected
        ),
        "files": sum(int((s.get("stats") or {}).get("selected_delete_file_count") or 0) for s in selected),
        "bytes": sum(int((s.get("stats") or {}).get("selected_delete_bytes") or 0) for s in selected),
        "incomplete_bytes": sum(int((s.get("stats") or {}).get("incomplete_delete_bytes") or 0) for s in selected),
        "complete_bytes": sum(int((s.get("stats") or {}).get("complete_eliminate_bytes") or 0) for s in selected),
    }


@router.post("/plans/{plan_id}/preview")
def preview_plan(plan_id: str, payload: PreviewPayload, db: Session = Depends(get_db)):
    try:
        return build_final_preview(
            db,
            plan_id=plan_id,
            selected_season_keys=payload.selected_season_keys,
            selected_file_ids=payload.selected_file_ids,
            execution_mode=payload.execution_mode,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/plans/{plan_id}/seasons/{season_key:path}/candidates")
def get_season_candidates(plan_id: str, season_key: str, db: Session = Depends(get_db)):
    plan = db.get(VersionCleanupPlan, plan_id)
    if not plan:
        raise HTTPException(404, "清理方案不存在")
    season = (plan.seasons or {}).get(season_key)
    if not season:
        raise HTTPException(404, "季记录不存在")
    disc = discover_completion_candidates(db, season=season)
    rec = recommend_incomplete_versions(season, disc)
    return {"discovery": disc, "recommendation": rec}


@router.get("/tasks")
def list_completion_tasks(
    status: str = "",
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    query = db.query(VersionCleanupCompletionTask)
    if status:
        query = query.filter_by(status=status)
    rows = query.order_by(VersionCleanupCompletionTask.updated_at.desc()).limit(limit).all()
    return {"items": [_serialize_task(r) for r in rows]}


@router.get("/logs")
def list_execution_logs(
    plan_id: str = "",
    batch_id: str = "",
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    query = db.query(VersionCleanupExecutionLog)
    if plan_id:
        query = query.filter_by(plan_id=plan_id)
    if batch_id:
        query = query.filter_by(batch_id=batch_id)
    rows = query.order_by(VersionCleanupExecutionLog.id.desc()).limit(limit).all()
    return {
        "items": [
            {
                "id": r.id,
                "plan_id": r.plan_id,
                "plan_revision": r.plan_revision,
                "batch_id": r.batch_id,
                "season_key": r.season_key,
                "action_type": r.action_type,
                "file_id": r.file_id,
                "source_path": r.source_path,
                "target_path": r.target_path,
                "version_key": r.version_key,
                "is_complete_version": r.is_complete_version,
                "status": r.status,
                "reason": r.reason,
                "details": r.details,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
            for r in rows
        ]
    }


# =============================================================================
# 管理写端点（复用 automation.authorize X-Automation-Key 鉴权）
# =============================================================================

@router.put("/rules", dependencies=[Depends(authorize)])
def save_rules(payload: RuleUpdatePayload, db: Session = Depends(get_db)):
    row = (
        db.query(VersionCleanupRule)
        .filter_by(scope_type=payload.scope_type, scope_key=payload.scope_key)
        .first()
    )
    config = dict(payload.config)
    if payload.scope_type == "variety_baseline":
        prev_history = list((row.config or {}).get("history") or []) if row else []
        prev_history.append({
            "at": now().isoformat(),
            "source": config.get("source") or "manual",
            "expected_units": list(config.get("expected_units") or []),
        })
        config["history"] = prev_history[-20:]
    if row:
        row.config = config
        row.updated_at = now()
    else:
        db.add(VersionCleanupRule(
            scope_type=payload.scope_type,
            scope_key=payload.scope_key,
            config=config,
            updated_at=now(),
        ))

    if payload.telegram_events:
        tg = Telegram(**read_auto_state(db, "telegram"))
        for key in ("cleanup_error", "cleanup_done", "cleanup_summary"):
            if key in payload.telegram_events:
                tg.events[key] = bool(payload.telegram_events[key])
        write_auto_state(db, "telegram", tg.model_dump())

    db.commit()
    return {"saved": True, "scope_type": payload.scope_type, "scope_key": payload.scope_key}


@router.patch("/plans/{plan_id}/draft", dependencies=[Depends(authorize)])
def patch_plan_draft(plan_id: str, payload: DraftUpdatePayload, db: Session = Depends(get_db)):
    try:
        return update_plan_draft(
            db,
            plan_id=plan_id,
            season_key=payload.season_key,
            locked_versions=payload.locked_versions,
            manual_overrides=payload.manual_overrides,
            file_overrides=payload.file_overrides,
            execution_mode=payload.execution_mode,
            allow_incomplete_exception=payload.allow_incomplete_exception,
            exception_keep_version_key=payload.exception_keep_version_key,
            restore_recommended=payload.restore_recommended,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/plans/{plan_id}/confirm", dependencies=[Depends(authorize)])
def confirm_plan(plan_id: str, payload: ConfirmPlanPayload, db: Session = Depends(get_db)):
    try:
        return confirm_cleanup_plan(
            db,
            plan_id=plan_id,
            revision=payload.revision,
            execution_mode=payload.execution_mode,
            selected_season_keys=payload.selected_season_keys,
            selected_file_ids=payload.selected_file_ids,
            confirm_complete_elimination=payload.confirm_complete_elimination,
            confirm_permanent_delete=payload.confirm_permanent_delete,
            confirm_incomplete_exception_seasons=payload.confirm_incomplete_exception_seasons,
            cleanup_qb=payload.cleanup_qb,
            confirmed_qb_hashes=payload.confirmed_qb_hashes,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/plans/{plan_id}/execute", dependencies=[Depends(authorize)])
def execute_plan(plan_id: str, payload: ExecutePlanPayload, db: Session = Depends(get_db)):
    try:
        return execute_cleanup_plan(
            db,
            plan_id=plan_id,
            revision=payload.revision,
            confirmation_id=payload.confirmation_id,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/batches/{batch_id}/reconcile", dependencies=[Depends(authorize)])
def reconcile_batch(batch_id: str, db: Session = Depends(get_db)):
    return reconcile_execution_batch(db, batch_id=batch_id)


@router.post("/batches/{batch_id}/rollback", dependencies=[Depends(authorize)])
def rollback_batch(batch_id: str, db: Session = Depends(get_db)):
    return rollback_recycle_batch(db, batch_id=batch_id)


@router.post("/tasks/download", dependencies=[Depends(authorize)])
def submit_download_task(payload: CompletionDownloadPayload, db: Session = Depends(get_db)):
    try:
        return submit_completion_download(
            db,
            plan_id=payload.plan_id,
            plan_revision=payload.plan_revision,
            season_key=payload.season_key,
            mode=payload.mode,
            target_version_key=payload.target_version_key,
            selected_resources=payload.selected_resources,
            qb_instance_id=payload.qb_instance_id,
            save_path=payload.save_path,
            selective_episodes=payload.selective_episodes,
            confirm_paused_probe=payload.confirm_paused_probe,
            preauth_cleanup_file_ids=payload.preauth_cleanup_file_ids,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/tasks/subscribe", dependencies=[Depends(authorize)])
def submit_mp_subscribe(payload: MpSubscribePayload, db: Session = Depends(get_db)):
    return create_mp_subscription_action(
        db,
        plan_id=payload.plan_id,
        season_key=payload.season_key,
        tmdb_id=payload.tmdb_id,
        show_title=payload.show_title,
        season_number=payload.season_number,
        filter_rules=payload.filter_rules,
        downloader=payload.downloader,
    )


@router.post("/tasks/{task_id}/advance", dependencies=[Depends(authorize)])
def advance_task(task_id: str, db: Session = Depends(get_db)):
    try:
        return advance_completion_task(db, task_id=task_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/tasks/{task_id}/pause", dependencies=[Depends(authorize)])
def pause_task(task_id: str, db: Session = Depends(get_db)):
    try:
        return pause_completion_task(db, task_id=task_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/tasks/{task_id}/cancel", dependencies=[Depends(authorize)])
def cancel_task(task_id: str, db: Session = Depends(get_db)):
    try:
        return cancel_completion_task(db, task_id=task_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/tasks/{task_id}/revoke-preauth", dependencies=[Depends(authorize)])
def revoke_task_preauth(task_id: str, db: Session = Depends(get_db)):
    try:
        return revoke_preauth_cleanup(db, task_id=task_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


def tick() -> None:
    """Scheduler hook: ONLY tracks active explicitly authorized completion tasks."""
    db = SessionLocal()
    try:
        tick_completion_tasks(db)
    finally:
        db.close()
