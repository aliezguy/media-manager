"""版本清理方案草稿、最终预览、安全执行、回收回滚、对账与清种守卫。"""
from __future__ import annotations

import logging
import posixpath
from copy import deepcopy
from threading import RLock
from typing import Any, Callable
from uuid import uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from config.settings import load_config
from models import (
    AutoTaskFlow,
    OrganizeJob,
    VersionCleanupCompletionTask,
    VersionCleanupExecutionLog,
    VersionCleanupPlan,
    VersionCleanupSeasonLock,
    VersionCleanupSeasonSnapshot,
)
from services import qb_service, telegram_notify
from services.automation import digest, now
from services.cd2_service import get_client
from services.version_cleanup.parser import analyze_season_files
from services.version_cleanup.rules import evaluate_season_plan, resolve_effective_rules
from services.version_cleanup.scanner import (
    _RECYCLE_DIR_PREFIX,
    _walk_files,
    discover_show_season_dirs,
    fetch_season_baseline,
    is_same_or_within,
    is_within_root,
    list_target_libraries,
    normalize_cd2_path,
    resolve_cd2_account_key,
    summarize_seasons,
)

logger = logging.getLogger(__name__)

_EXEC_LOCK = RLock()
_ACTIVE_SEASON_KEYS: set[str] = set()

_ACTIVE_ORGANIZE_STATUSES = ("running", "checking", "blocked", "reversing", "cleaning")
_ACTIVE_TASKFLOW_STATUSES = (
    "INIT",
    "WAITING_FOR_DELETE_WEBHOOK",
    "WAITING_FOR_SEASON_DELETE_WEBHOOK",
    "WAITING_FOR_NEW_WEBHOOK",
)
_ACTIVE_COMPLETION_STATUSES = ("submitted", "reconciling", "downloading", "pending_transfer", "pending_import", "verifying", "cleaning")
_SEEDING_PROTECT_STATES = {"uploading", "forcedUP", "stalledUP", "queuedUP", "checkingUP"}


class DefaultQBAdapter:
    """Thin adapter around services.qb_service for uniform mockable qB access."""

    def list_instances(self) -> list[dict[str, Any]]:
        return [
            cfg for cfg in load_config().get("qb_configs", [])
            if cfg.get("id") and cfg.get("active", True)
        ]

    def list_torrents(self, instance_id: str) -> list[dict[str, Any]]:
        cfg = next((c for c in self.list_instances() if c.get("id") == instance_id), None)
        if not cfg:
            return []
        client = qb_service.get_qb_client(cfg)
        if not client:
            return []
        out = []
        for t in client.torrents_info() or []:
            out.append({
                "hash": str(getattr(t, "hash", None) or (t.get("hash") if isinstance(t, dict) else "") or ""),
                "name": str(getattr(t, "name", None) or (t.get("name") if isinstance(t, dict) else "") or ""),
                "size": int(getattr(t, "size", 0) or (t.get("size", 0) if isinstance(t, dict) else 0) or 0),
                "progress": float(getattr(t, "progress", 0.0) or (t.get("progress", 0.0) if isinstance(t, dict) else 0.0) or 0.0),
                "state": str(getattr(t, "state", "") or (t.get("state", "") if isinstance(t, dict) else "") or ""),
                "save_path": str(getattr(t, "save_path", "") or (t.get("save_path", "") if isinstance(t, dict) else "") or ""),
                "tags": str(getattr(t, "tags", "") or (t.get("tags", "") if isinstance(t, dict) else "") or ""),
            })
        return out

    def list_files(self, instance_id: str, torrent_hash: str) -> list[dict[str, Any]]:
        return qb_service.get_torrent_files(instance_id, torrent_hash) or []

    def delete_torrents(self, instance_id: str, hashes: list[str], delete_files: bool = False) -> bool:
        # Hard guard: NEVER allow delete_files=True in version cleanup!
        return qb_service.delete_torrents(instance_id, hashes, delete_files=False)


def _cd2_account_key(client: Any, cfg: dict[str, Any] | None = None) -> str:
    return resolve_cd2_account_key(client=client, cfg=cfg)


def physical_season_lock_key(account_key: str, show_path: str, season_number: int | None) -> str:
    norm_show = normalize_cd2_path(show_path, label="剧集路径") if show_path else ""
    snum = -1 if season_number is None else int(season_number)
    return digest("vc-physical-lock", str(account_key or ""), norm_show, snum)


def _plan_scope(plan: VersionCleanupPlan) -> dict[str, Any]:
    snap = plan.rules_snapshot or {}
    if isinstance(snap, dict) and isinstance(snap.get("_scope"), dict):
        return snap["_scope"]
    return {
        "mode": "unscoped",
        "account_key": plan.account_key,
        "library_id": plan.library_id,
        "root_path": plan.root_path,
        "scope_kind": None,
        "selected_paths": [],
        "season_number": None,
    }


def _identity_matches(actual: dict[str, Any] | None, expected: dict[str, Any]) -> bool:
    if not actual or actual.get("isDirectory"):
        return False
    if int(actual.get("size") or 0) != int(expected.get("size") or 0):
        return False
    exp_sha1 = str(expected.get("sha1") or "")
    if exp_sha1:
        return str(actual.get("sha1") or "") == exp_sha1
    exp_id = str(expected.get("id") or "")
    exp_wt = str(expected.get("writeTime") or "")
    return bool(exp_id) and str(actual.get("id") or "") == exp_id and str(actual.get("writeTime") or "") == exp_wt


def _ensure_cd2_dir(client: Any, path: str) -> None:
    norm = normalize_cd2_path(path, label="回收目录", allow_recycle=True)
    parts = [p for p in norm.split("/") if p]
    cur = ""
    for part in parts:
        parent = cur or "/"
        cur = f"{cur}/{part}"
        try:
            entries = client.get_sub_files(parent, force_refresh=True)
        except TypeError:
            entries = client.get_sub_files(parent)
        found = next((e for e in entries if e.get("name") == part), None)
        if found and found.get("isDirectory"):
            continue
        if found and not found.get("isDirectory"):
            raise ValueError(f"目标路径已被同名文件占用: {cur}")
        res = client.create_folder(parent, part)
        if not res or not res.get("success"):
            raise ValueError(f"无法创建回收子目录: {cur}")


def _compute_incomplete_exception_info(season_plan: dict[str, Any], keep_version_key: str | None) -> dict[str, Any]:
    versions = season_plan.get("versions") or []
    kept = next((v for v in versions if v["version_key"] == keep_version_key), None)
    if not kept:
        return {
            "keep_version_key": keep_version_key,
            "lost_unique_episodes": [],
            "remaining_missing_episodes": [],
            "deleted_file_count": 0,
            "deleted_bytes": 0,
        }
    kept_eps = set(kept.get("valid_episodes") or [])
    deleted_vs = [v for v in versions if v["version_key"] != keep_version_key and v["recommendation"] == "delete_incomplete"]
    other_eps: set[int] = set()
    del_files = []
    for dv in deleted_vs:
        other_eps.update(dv.get("valid_episodes") or [])
        del_files.extend([f for f in dv.get("files") or [] if f.get("action") == "delete"])
    lost_unique = sorted(other_eps - kept_eps)
    return {
        "keep_version_key": keep_version_key,
        "keep_version_label": kept.get("version_label"),
        "lost_unique_episodes": lost_unique,
        "remaining_missing_episodes": list(kept.get("missing_episodes") or []),
        "deleted_file_count": len(del_files),
        "deleted_bytes": sum(int(f.get("size") or 0) for f in del_files),
        "deleted_files": [f["path"] for f in del_files],
    }


def update_plan_draft(
    db: Session,
    *,
    plan_id: str,
    season_key: str | None = None,
    locked_versions: dict[str, bool] | None = None,
    manual_overrides: dict[str, str] | None = None,
    file_overrides: dict[str, str] | None = None,
    execution_mode: str | None = None,
    allow_incomplete_exception: bool | None = None,
    exception_keep_version_key: str | None = None,
    restore_recommended: bool = False,
) -> dict[str, Any]:
    """Update draft selections/mode, recalculate preview instantly, increment revision & invalidate old confirmation."""
    plan = db.get(VersionCleanupPlan, plan_id)
    if not plan:
        raise ValueError("清理方案不存在")
    if plan.status == "executing":
        raise ValueError("方案正在执行中，禁止修改")

    seasons = deepcopy(plan.seasons or {})
    new_mode = execution_mode or plan.execution_mode or "direct_delete"
    if new_mode not in {"direct_delete", "permanent_delete", "recycle", "preview_only"}:
        raise ValueError(f"不支持的执行方式: {new_mode}")

    if season_key:
        if season_key not in seasons:
            raise ValueError(f"方案中不存在季 {season_key}")
        old_season = seasons[season_key]
        snap = (
            db.query(VersionCleanupSeasonSnapshot)
            .filter_by(scan_id=plan.scan_id, season_key=season_key)
            .order_by(VersionCleanupSeasonSnapshot.id.desc())
            .first()
        )
        if not snap:
            raise ValueError("缺少对应的单季扫描快照")

        if restore_recommended:
            merged_locks: dict[str, bool] = {}
            merged_overrides: dict[str, str] = {}
            merged_file_overrides: dict[str, str] = {}
            eff_exception = False
            eff_keep_key = None
        else:
            merged_locks = {**(old_season.get("user_locks") or {}), **(locked_versions or {})}
            merged_overrides = {**(old_season.get("user_overrides") or {}), **(manual_overrides or {})}
            merged_file_overrides = {**(old_season.get("user_file_overrides") or {}), **(file_overrides or {})}
            eff_exception = (
                bool(allow_incomplete_exception)
                if allow_incomplete_exception is not None
                else bool(old_season.get("allow_incomplete_exception", False))
            )
            eff_keep_key = (
                exception_keep_version_key
                if exception_keep_version_key is not None
                else old_season.get("exception_keep_version_key")
            )

        # Reconstruct pure analysis from snapshot files
        raw_files = [
            {
                "id": f.get("cd2_id") or f.get("file_id"),
                "name": f.get("name"),
                "fullPathName": f.get("path"),
                "size": f.get("size"),
                "sha1": f.get("sha1"),
                "writeTime": f.get("write_time"),
                "strm_target": f.get("strm_target"),
                "isDirectory": False,
            }
            for f in (snap.files or [])
        ]
        eff = resolve_effective_rules(
            db,
            library_id=snap.library_id,
            category=snap.category,
            tmdb_id=snap.tmdb_id,
            season_number=snap.season_number,
        )
        analysis = analyze_season_files(
            files=raw_files,
            season_number=snap.season_number,
            category=snap.category,
            baseline=snap.baseline,
            scan_complete=not any("扫描未完成" in i for i in (snap.issues or [])),
            season_key=snap.season_key,
            library_id=snap.library_id,
            tmdb_id=snap.tmdb_id,
            show_title=snap.show_title,
            year=snap.year,
            hdr_merge_group=bool(eff["rules"].get("hdr_merge_group", True)),
        )
        recalc = evaluate_season_plan(
            analysis,
            eff["rules"],
            locked_versions=merged_locks,
            manual_overrides=merged_overrides,
            file_overrides=merged_file_overrides,
            execution_mode=new_mode,
            allow_incomplete_exception=eff_exception,
            exception_keep_version_key=eff_keep_key,
        )
        recalc["rule_sources"] = eff["sources"]
        recalc["show_path"] = old_season.get("show_path") or ""
        recalc["fingerprint"] = old_season.get("fingerprint") or snap.fingerprint
        recalc["user_locks"] = merged_locks
        recalc["user_overrides"] = merged_overrides
        recalc["user_file_overrides"] = merged_file_overrides
        recalc["exception_keep_version_key"] = eff_keep_key
        if recalc["allow_incomplete_exception"]:
            recalc["incomplete_exception_info"] = _compute_incomplete_exception_info(recalc, eff_keep_key)
        seasons[season_key] = recalc

    plan.execution_mode = new_mode
    plan.seasons = seasons
    plan.summary = summarize_seasons(list(seasons.values()))
    plan.revision = int(plan.revision or 1) + 1
    plan.status = "draft"
    plan.confirmation = {}  # Any modification invalidates old confirmation!
    plan.updated_at = now()
    db.commit()
    db.refresh(plan)

    return {
        "plan_id": plan.id,
        "revision": plan.revision,
        "status": plan.status,
        "execution_mode": plan.execution_mode,
        "summary": plan.summary,
        "seasons": plan.seasons,
    }


def _collect_selected_targets(
    plan: VersionCleanupPlan,
    selected_season_keys: list[str] | None,
    selected_file_ids: list[str] | None,
    *,
    require_explicit_seasons: bool = False,
    require_explicit_files: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    seasons_map = plan.seasons or {}
    if selected_season_keys is not None:
        if len(selected_season_keys) == 0:
            raise ValueError("未选择任何季，拒绝执行空选择")
        if len(set(selected_season_keys)) != len(selected_season_keys):
            raise ValueError("提交的季列表包含重复项")
        keys = list(selected_season_keys)
    else:
        if require_explicit_seasons:
            raise ValueError("目录方案必须显式指定待处理的季列表")
        keys = list(seasons_map.keys())

    if selected_file_ids is not None:
        if len(selected_file_ids) == 0:
            raise ValueError("未选择任何待清理文件，拒绝执行空选择")
        if len(set(selected_file_ids)) != len(selected_file_ids):
            raise ValueError("提交的文件列表包含重复文件 ID")
        wanted_fids: set[str] | None = set(selected_file_ids)
    else:
        if require_explicit_files:
            raise ValueError("目录方案确认必须显式指定待清理文件 ID 清单")
        wanted_fids = None

    target_seasons: list[dict[str, Any]] = []
    files_by_season: dict[str, list[dict[str, Any]]] = {}
    matched_fids: set[str] = set()
    for sk in keys:
        season = seasons_map.get(sk)
        if not season:
            raise ValueError(f"方案中不存在季: {sk}")
        deletable = [
            f for f in (season.get("all_files") or []) + (season.get("sidecar_files") or [])
            if f.get("action") == "delete"
        ]
        if wanted_fids is None:
            candidates = deletable
        else:
            candidates = [f for f in deletable if f.get("file_id") in wanted_fids]
            matched_fids.update(f["file_id"] for f in candidates)
        if candidates:
            target_seasons.append(season)
            files_by_season[sk] = candidates

    if wanted_fids is not None:
        invalid_fids = sorted(wanted_fids - matched_fids)
        if invalid_fids:
            raise ValueError(f"包含无效、受保护或不属于所选季的文件 ID: {', '.join(invalid_fids[:5])}")

    return target_seasons, files_by_season


def inspect_qb_cleanup_candidates(
    deleted_files: list[dict[str, Any]],
    kept_files: list[dict[str, Any]],
    qb_adapter: Any,
) -> dict[str, Any]:
    """Identify qB torrents uniquely matching deleted files with zero shared/incomplete/seeding conflicts."""
    deleted_map = {(posixpath.basename(f["path"]), int(f.get("size") or 0)) for f in deleted_files}
    kept_map = {(posixpath.basename(f["path"]), int(f.get("size") or 0)) for f in kept_files}

    eligible: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for inst in qb_adapter.list_instances():
        inst_id = inst["id"]
        for t in qb_adapter.list_torrents(inst_id):
            thash = t.get("hash") or ""
            if not thash:
                continue
            tfiles = qb_adapter.list_files(inst_id, thash)
            if not tfiles:
                continue
            tkeys = {(posixpath.basename(str(tf.get("name") or "")), int(tf.get("size") or 0)) for tf in tfiles}
            overlap_deleted = tkeys & deleted_map
            if not overlap_deleted:
                continue
            overlap_kept = tkeys & kept_map
            extra_unmatched = tkeys - deleted_map
            state = str(t.get("state") or "")
            progress = float(t.get("progress") or 0.0)
            if progress < 1.0:
                skipped.append({"instance_id": inst_id, "hash": thash, "name": t.get("name"), "reason": "任务未下载完成"})
                continue
            if state in _SEEDING_PROTECT_STATES:
                skipped.append({"instance_id": inst_id, "hash": thash, "name": t.get("name"), "reason": f"任务处于做种保护状态({state})"})
                continue
            if overlap_kept or extra_unmatched:
                skipped.append({"instance_id": inst_id, "hash": thash, "name": t.get("name"), "reason": "种子包含保留文件或未选中共享文件"})
                continue
            eligible.append({
                "instance_id": inst_id,
                "hash": thash,
                "name": t.get("name"),
                "file_count": len(tfiles),
                "files": [tf.get("name") for tf in tfiles],
            })
    return {"eligible": eligible, "skipped": skipped}


def build_final_preview(
    db: Session,
    *,
    plan_id: str,
    selected_season_keys: list[str] | None = None,
    selected_file_ids: list[str] | None = None,
    execution_mode: str | None = None,
    qb_adapter: Any = None,
) -> dict[str, Any]:
    """Generate final confirmation preview without performing any side effects."""
    plan = db.get(VersionCleanupPlan, plan_id)
    if not plan:
        raise ValueError("清理方案不存在")
    mode = execution_mode or plan.execution_mode or "direct_delete"
    target_seasons, files_by_season = _collect_selected_targets(plan, selected_season_keys, selected_file_ids)

    all_del = [f for fl in files_by_season.values() for f in fl]
    all_kept = [
        f
        for s in target_seasons
        for f in (s.get("all_files") or []) + (s.get("sidecar_files") or [])
        if f.get("action") != "delete"
    ]
    incomplete_files = [f for f in all_del if not f.get("is_complete_version")]
    complete_files = [f for f in all_del if f.get("is_complete_version")]
    sidecar_files = [f for f in all_del if f.get("is_sidecar")]

    qb_preview = (
        inspect_qb_cleanup_candidates(all_del, all_kept, qb_adapter)
        if qb_adapter is not None
        else {"eligible": [], "skipped": []}
    )

    return {
        "plan_id": plan.id,
        "revision": plan.revision,
        "library_id": plan.library_id,
        "account_key": plan.account_key,
        "root_path": plan.root_path,
        "scope": _plan_scope(plan),
        "execution_mode": mode,
        "requires_complete_elimination_confirm": len(complete_files) > 0,
        "requires_permanent_delete_confirm": mode == "permanent_delete",
        "incomplete_exception_seasons": [
            {
                "season_key": s["season_key"],
                "show_title": s["show_title"],
                "info": s.get("incomplete_exception_info") or {},
            }
            for s in target_seasons
            if s.get("allow_incomplete_exception")
        ],
        "counts": {
            "seasons": len(target_seasons),
            "total_files": len(all_del),
            "incomplete_files": len(incomplete_files),
            "complete_files": len(complete_files),
            "sidecar_files": len(sidecar_files),
            "total_bytes": sum(int(f.get("size") or 0) for f in all_del),
            "incomplete_bytes": sum(int(f.get("size") or 0) for f in incomplete_files),
            "complete_bytes": sum(int(f.get("size") or 0) for f in complete_files),
        },
        "seasons": [
            {
                "season_key": s["season_key"],
                "show_title": s["show_title"],
                "season_number": s["season_number"],
                "kept_versions": [v["version_label"] for v in s["versions"] if v["recommendation"] == "keep"],
                "delete_files": files_by_season[s["season_key"]],
            }
            for s in target_seasons
        ],
        "qb_preview": qb_preview,
    }


def confirm_cleanup_plan(
    db: Session,
    *,
    plan_id: str,
    revision: int,
    execution_mode: str = "direct_delete",
    selected_season_keys: list[str] | None = None,
    selected_file_ids: list[str] | None = None,
    confirm_complete_elimination: bool = False,
    confirm_permanent_delete: bool = False,
    confirm_incomplete_exception_seasons: list[str] | None = None,
    cleanup_qb: bool = False,
    confirmed_qb_hashes: list[str] | None = None,
) -> dict[str, Any]:
    """Validate and persist explicit user authorization on a specific plan revision."""
    plan = db.get(VersionCleanupPlan, plan_id)
    if not plan:
        raise ValueError("清理方案不存在")
    if int(plan.revision) != int(revision):
        raise ValueError(f"方案修订号已过期（当前 {plan.revision}，提交 {revision}），请重新预览")
    if execution_mode not in {"direct_delete", "permanent_delete", "recycle", "preview_only"}:
        raise ValueError(f"不支持的执行方式: {execution_mode}")

    is_scoped = _plan_scope(plan).get("mode") == "scoped"
    target_seasons, files_by_season = _collect_selected_targets(
        plan,
        selected_season_keys,
        selected_file_ids,
        require_explicit_seasons=is_scoped,
        require_explicit_files=is_scoped and execution_mode != "preview_only",
    )
    all_del = [f for fl in files_by_season.values() for f in fl]
    if execution_mode != "preview_only" and not all_del:
        raise ValueError("未选中任何可清理文件，拒绝确认")
    complete_del = [f for f in all_del if f.get("is_complete_version")]

    if execution_mode != "preview_only":
        if complete_del and not confirm_complete_elimination:
            raise ValueError("包含完整版本淘汰项，必须单独勾选确认淘汰完整版本")
        if execution_mode == "permanent_delete" and not confirm_permanent_delete:
            raise ValueError("永久删除不可回滚，必须额外确认永久删除")
        exc_confirmed = set(confirm_incomplete_exception_seasons or [])
        for s in target_seasons:
            if s.get("protected"):
                raise ValueError(f"季 {s['season_key']} 受保护，不允许执行清理")
            if s.get("season_status") == "all_incomplete":
                if not s.get("allow_incomplete_exception") or s["season_key"] not in exc_confirmed:
                    raise ValueError(f"全残缺季 {s['season_key']} 必须单独开启并确认「仅保留缺集最少版本」例外")
                if len(target_seasons) > 1:
                    raise ValueError("全残缺例外确认不允许纳入多季一键批量清理")

    confirmation_id = f"conf-{uuid4().hex[:12]}"
    plan.execution_mode = execution_mode
    plan.status = "confirmed"
    plan.confirmation = {
        "confirmation_id": confirmation_id,
        "revision": int(revision),
        "execution_mode": execution_mode,
        "selected_season_keys": [s["season_key"] for s in target_seasons],
        "selected_file_ids": [f["file_id"] for f in all_del],
        "confirm_complete_elimination": bool(confirm_complete_elimination),
        "confirm_permanent_delete": bool(confirm_permanent_delete),
        "confirm_incomplete_exception_seasons": list(confirm_incomplete_exception_seasons or []),
        "cleanup_qb": bool(cleanup_qb),
        "confirmed_qb_hashes": list(confirmed_qb_hashes or []),
        "confirmed_at": now().isoformat(),
    }
    plan.updated_at = now()
    db.commit()
    return {
        "plan_id": plan.id,
        "revision": plan.revision,
        "confirmation_id": confirmation_id,
        "status": plan.status,
        "confirmation": plan.confirmation,
    }


def _check_season_conflicts(
    db: Session,
    season: dict[str, Any],
    *,
    owner_completion_task_id: str | None = None,
) -> str | None:
    tmdb_id = season.get("tmdb_id")
    skey = season.get("season_key") or ""
    if tmdb_id is not None:
        org = (
            db.query(OrganizeJob)
            .filter(OrganizeJob.tmdb_id == tmdb_id, OrganizeJob.status.in_(_ACTIVE_ORGANIZE_STATUSES))
            .first()
        )
        if org:
            return f"与自动整理任务 #{org.id}({org.status}) 互斥冲突"
        flow = (
            db.query(AutoTaskFlow)
            .filter(AutoTaskFlow.tmdb_id == tmdb_id, AutoTaskFlow.status.in_(_ACTIVE_TASKFLOW_STATUSES))
            .first()
        )
        if flow:
            return f"与旧洗版任务 #{flow.id}({flow.status}) 互斥冲突"
    comp = (
        db.query(VersionCleanupCompletionTask)
        .filter(
            VersionCleanupCompletionTask.season_key == skey,
            VersionCleanupCompletionTask.status.in_(_ACTIVE_COMPLETION_STATUSES),
        )
        .first()
    )
    if comp and comp.id != owner_completion_task_id:
        return f"与进行中的补全任务 {comp.id}({comp.status}) 互斥冲突"
    return None


def _preflight_verify_season(
    *,
    season: dict[str, Any],
    target_files: list[dict[str, Any]],
    root_path: str,
    scope: dict[str, Any] | None,
    client: Any,
    tmdb_fetcher: Callable | None,
    season_fetcher: Callable | None,
    allowed_expected_new_paths: set[str] | None = None,
) -> tuple[bool, str]:
    """Force-refresh CD2 show & season directories and verify boundaries, identities, sibling dirs & drift."""
    show_path = season.get("show_path") or ""
    scoped_paths = list((scope or {}).get("selected_paths") or []) if (scope or {}).get("mode") == "scoped" else []

    for f in target_files:
        fpath = str(f.get("path") or "")
        try:
            norm = normalize_cd2_path(fpath, label="待清理文件路径")
        except ValueError as exc:
            return False, f"路径校验失败: {exc}"
        if not is_within_root(norm, root_path):
            return False, f"目标路径越界，不在选定根目录内: {fpath}"
        if scoped_paths and not any(is_same_or_within(norm, sp) for sp in scoped_paths):
            return False, f"目标路径不在本次锁定目录范围内: {fpath}"
        if show_path and norm == normalize_cd2_path(show_path, label="剧集目录"):
            return False, f"禁止删除整剧目录: {fpath}"

    # 2. Re-discover ALL sibling Season directories under show_path + known file parent dirs
    all_known_files = (season.get("all_files") or []) + (season.get("sidecar_files") or [])
    known_by_path = {f["path"]: f for f in all_known_files}
    known_dirs = {posixpath.dirname(f["path"]) for f in all_known_files if f.get("path")}
    dirs_to_refresh = set(known_dirs)

    if show_path and season.get("season_number") is not None:
        try:
            sibling_dirs = discover_show_season_dirs(client, show_path, season.get("season_number"), force_refresh=True)
        except Exception as exc:
            return False, f"强制刷新剧集目录失败({show_path}): {exc}"
        for sd in sibling_dirs:
            sd_path = sd["fullPathName"]
            if sd_path not in known_dirs:
                # A brand-new sibling season directory appeared after preview!
                files_in_new, _, _ = _walk_files(client, sd_path, force_refresh=True)
                expected_new = set(allowed_expected_new_paths or set())
                unexpected_in_sib = [ef["fullPathName"] for ef in files_in_new if ef["fullPathName"] not in expected_new]
                if unexpected_in_sib or not expected_new:
                    return False, f"同季新增了兄弟版本目录({sd['name']})，请重新预览确认"
            dirs_to_refresh.add(sd_path)

    live_by_path: dict[str, dict[str, Any]] = {}
    for d in sorted(dirs_to_refresh):
        try:
            entries = client.get_sub_files(d, force_refresh=True)
        except TypeError:
            entries = client.get_sub_files(d)
        except Exception as exc:
            return False, f"强制刷新目录失败({d}): {exc}"
        if entries is None:
            return False, f"强制刷新目录返回空响应: {d}"
        for e in entries:
            if e.get("isDirectory"):
                continue
            ep = e.get("fullPathName") or f"{d.rstrip('/')}/{e['name']}"
            live_by_path[ep] = e

    # 3. Verify every target file still exists with exact identity
    for tf in target_files:
        live = live_by_path.get(tf["path"])
        if not _identity_matches(live, tf.get("identity") or {}):
            return False, f"待清理文件已缺失或被替换，请重新预览: {tf['name']}"

    # 4. Verify every kept video file in kept versions still exists with exact identity
    kept_versions = [v for v in (season.get("versions") or []) if v.get("recommendation") == "keep"]
    if not season.get("allow_incomplete_exception"):
        complete_kept = [v for v in kept_versions if v.get("completeness_status") == "complete"]
        if not complete_kept:
            return False, "缺少完整保留版本，拒绝执行删除"
    for kv in kept_versions:
        for kf in kv.get("files") or []:
            if kf.get("action") == "delete":
                continue
            live = live_by_path.get(kf["path"])
            if not _identity_matches(live, kf.get("identity") or {}):
                return False, f"保留版本文件已缺失或发生变化，请重新预览: {kf['name']}"

    # 5. Detect unexpected newly added files in refreshed directories
    expected_new = set(allowed_expected_new_paths or set())
    for live_path in live_by_path:
        if live_path not in known_by_path and live_path not in expected_new:
            return False, f"目录新增了未授权文件，需重新预览确认: {posixpath.basename(live_path)}"

    return True, ""


def execute_cleanup_plan(
    db: Session,
    *,
    plan_id: str,
    revision: int,
    confirmation_id: str | None = None,
    client: Any = None,
    cfg: dict[str, Any] | None = None,
    tmdb_fetcher: Callable | None = None,
    season_fetcher: Callable | None = None,
    qb_adapter: Any = None,
    owner_completion_task_id: str | None = None,
    allowed_expected_new_paths: set[str] | None = None,
) -> dict[str, Any]:
    """Execute a confirmed cleanup plan with confirmation_id, DB physical mutex, preflight refresh & rescan."""
    plan = db.get(VersionCleanupPlan, plan_id)
    if not plan:
        raise ValueError("清理方案不存在")
    if int(plan.revision) != int(revision):
        raise ValueError(f"方案修订号已变化（当前 {plan.revision}，提交 {revision}），请重新预览")
    if plan.status in {"completed", "partial_failed", "executing"}:
        return {
            "status": "already_executed",
            "plan_id": plan.id,
            "reason": f"该方案当前状态为 {plan.status}，禁止重复执行",
            "deleted_count": 0,
            "moved_count": 0,
        }
    if plan.status != "confirmed":
        raise ValueError("方案尚未确认，请先完成最终预览与确认")

    conf = plan.confirmation or {}
    if int(conf.get("revision") or -1) != int(revision):
        raise ValueError("确认记录与当前方案修订号不匹配，请重新确认")

    scope = _plan_scope(plan)
    stored_conf_id = conf.get("confirmation_id")
    if confirmation_id is not None:
        if not stored_conf_id or confirmation_id != stored_conf_id:
            raise ValueError("确认标识不匹配或已被新的确认覆盖，请重新确认后再执行")
    elif scope.get("mode") == "scoped":
        raise ValueError("目录方案执行必须携带有效的确认标识 confirmation_id")

    mode = conf.get("execution_mode") or plan.execution_mode or "direct_delete"
    if mode == "preview_only":
        return {
            "status": "preview_only",
            "plan_id": plan.id,
            "revision": plan.revision,
            "deleted_count": 0,
            "moved_count": 0,
            "reason": "仅生成预览，未执行任何文件或外部操作",
        }

    client = client or get_client()

    live_account = _cd2_account_key(client, cfg=cfg)
    if plan.account_key and live_account and live_account != plan.account_key:
        return {
            "status": "blocked",
            "plan_id": plan.id,
            "reason": f"CD2 账号已切换（原 {plan.account_key}，现 {live_account}），拒绝执行",
            "deleted_count": 0,
            "moved_count": 0,
        }
    libs_info = list_target_libraries(client=client, cfg=cfg)
    live_lib = next((l for l in libs_info["libraries"] if l["library_id"] == plan.library_id), None)
    if not live_lib or not live_lib["valid"] or live_lib["root_path"] != plan.root_path:
        return {
            "status": "blocked",
            "plan_id": plan.id,
            "reason": "目标库根目录配置已变更，请重新扫描预览",
            "deleted_count": 0,
            "moved_count": 0,
        }

    if mode == "permanent_delete":
        supports_perm = bool(getattr(client, "supports_permanent_delete", False))
        if not supports_perm:
            return {
                "status": "blocked",
                "plan_id": plan.id,
                "reason": "当前网盘后端不支持永久删除（115 等后端仅支持普通删除），已阻止执行且不会静默降级",
                "deleted_count": 0,
                "moved_count": 0,
            }

    target_seasons, files_by_season = _collect_selected_targets(
        plan,
        conf.get("selected_season_keys"),
        conf.get("selected_file_ids"),
    )
    if not target_seasons:
        return {"status": "blocked", "plan_id": plan.id, "reason": "未选中任何可执行文件", "deleted_count": 0, "moved_count": 0}

    batch_id = f"batch-{uuid4().hex[:12]}"
    season_keys = [s["season_key"] for s in target_seasons]
    physical_locks: list[tuple[str, str, int]] = []
    for s in target_seasons:
        spath = s.get("show_path") or (posixpath.dirname(posixpath.dirname(files_by_season[s["season_key"]][0]["path"])))
        snum = -1 if s.get("season_number") is None else int(s["season_number"])
        lkey = physical_season_lock_key(live_account or plan.account_key, spath, snum)
        physical_locks.append((lkey, spath, snum))

    with _EXEC_LOCK:
        overlapping = [sk for sk in season_keys if sk in _ACTIVE_SEASON_KEYS]
        if overlapping:
            return {
                "status": "blocked",
                "plan_id": plan.id,
                "reason": f"同季存在并发清理互斥锁: {', '.join(overlapping)}",
                "deleted_count": 0,
                "moved_count": 0,
            }
        for s in target_seasons:
            conflict = _check_season_conflicts(db, s, owner_completion_task_id=owner_completion_task_id)
            if conflict:
                return {
                    "status": "blocked",
                    "plan_id": plan.id,
                    "reason": conflict,
                    "deleted_count": 0,
                    "moved_count": 0,
                }
        # Cross-process / cross-alias physical DB lock
        try:
            for lkey, spath, snum in physical_locks:
                db.add(VersionCleanupSeasonLock(
                    lock_key=lkey,
                    plan_id=plan.id,
                    batch_id=batch_id,
                    account_key=live_account or plan.account_key,
                    show_path=spath,
                    season_number=snum,
                    acquired_at=now(),
                ))
            db.commit()
        except IntegrityError:
            db.rollback()
            return {
                "status": "blocked",
                "plan_id": plan.id,
                "reason": "同物理季目录存在并发执行互斥锁（可能由其他库别名或标签页占用）",
                "deleted_count": 0,
                "moved_count": 0,
            }
        _ACTIVE_SEASON_KEYS.update(season_keys)

    deleted_count = 0
    moved_count = 0
    failed_seasons: list[str] = []
    deleted_files_done: list[dict[str, Any]] = []
    kept_files_all: list[dict[str, Any]] = []
    rescan_results: dict[str, Any] = {}
    qb_removed: list[str] = []
    qb_skipped: list[str] = []

    try:
        # Preflight EVERY season BEFORE mutating anything
        for s in target_seasons:
            ok, reason = _preflight_verify_season(
                season=s,
                target_files=files_by_season[s["season_key"]],
                root_path=plan.root_path,
                scope=scope,
                client=client,
                tmdb_fetcher=tmdb_fetcher,
                season_fetcher=season_fetcher,
                allowed_expected_new_paths=allowed_expected_new_paths,
            )
            if not ok:
                return {
                    "status": "blocked",
                    "plan_id": plan.id,
                    "batch_id": batch_id,
                    "reason": reason,
                    "deleted_count": 0,
                    "moved_count": 0,
                }

        # Atomic status claim: prevents dual-tab concurrent execution!
        claimed = (
            db.query(VersionCleanupPlan)
            .filter(
                VersionCleanupPlan.id == plan.id,
                VersionCleanupPlan.status == "confirmed",
                VersionCleanupPlan.revision == int(revision),
            )
            .update({"status": "executing", "updated_at": now()}, synchronize_session=False)
        )
        db.commit()
        if claimed != 1:
            return {
                "status": "already_executed",
                "plan_id": plan.id,
                "reason": "方案状态已被其他请求抢占或修订号已变化",
                "deleted_count": 0,
                "moved_count": 0,
            }
        db.refresh(plan)

        for s in target_seasons:
            skey = s["season_key"]
            kept_files_all.extend(
                f for f in (s.get("all_files") or []) + (s.get("sidecar_files") or [])
                if f.get("action") != "delete"
            )
            season_failed = False
            for f in files_by_season[skey]:
                fpath = normalize_cd2_path(f["path"], label="目标文件")
                rel = posixpath.relpath(fpath, plan.root_path)
                recycle_dst = (
                    f"{plan.root_path.rstrip('/')}/{_RECYCLE_DIR_PREFIX}/{batch_id}/{rel}"
                    if mode == "recycle"
                    else ""
                )
                action_type = (
                    "recycle_move"
                    if mode == "recycle"
                    else ("permanent_delete" if mode == "permanent_delete" else "direct_delete")
                )
                # Persist intended log BEFORE external RPC
                log_row = VersionCleanupExecutionLog(
                    plan_id=plan.id,
                    plan_revision=plan.revision,
                    batch_id=batch_id,
                    season_key=skey,
                    action_type=action_type,
                    file_id=f["file_id"],
                    source_path=fpath,
                    target_path=recycle_dst,
                    file_identity=f.get("identity") or {},
                    version_key=f.get("version_key") or "",
                    is_complete_version=bool(f.get("is_complete_version")),
                    status="intended",
                    reason="",
                    details={"size": f.get("size", 0), "is_strm": bool(f.get("is_strm"))},
                    created_at=now(),
                    updated_at=now(),
                )
                db.add(log_row)
                db.commit()

                try:
                    if mode == "recycle":
                        dst_dir = posixpath.dirname(recycle_dst)
                        _ensure_cd2_dir(client, dst_dir)
                        resp = client.move_files([fpath], dst_dir, conflict_policy=2)
                        if not resp or not resp.get("success"):
                            log_row.status = "failed"
                            log_row.reason = str((resp or {}).get("errorMessage") or "移入回收目录失败")
                            log_row.updated_at = now()
                            db.commit()
                            season_failed = True
                            break
                        # Read-back verification
                        dst_entries = client.get_sub_files(dst_dir, force_refresh=True)
                        dst_match = next((e for e in dst_entries if e.get("name") == posixpath.basename(recycle_dst)), None)
                        if not _identity_matches(dst_match, f.get("identity") or {}):
                            log_row.status = "unknown"
                            log_row.reason = "移入回收目录后回读校验未通过"
                            log_row.updated_at = now()
                            db.commit()
                            season_failed = True
                            break
                        log_row.status = "succeeded"
                        log_row.updated_at = now()
                        db.commit()
                        moved_count += 1
                        deleted_files_done.append(f)
                    else:
                        is_perm = mode == "permanent_delete"
                        resp = client.delete_files([fpath], permanent=is_perm)
                        if not resp or not resp.get("success"):
                            log_row.status = "failed"
                            log_row.reason = str((resp or {}).get("errorMessage") or "网盘删除失败")
                            log_row.updated_at = now()
                            db.commit()
                            season_failed = True
                            break
                        # Read-back verification: ensure file is actually gone
                        parent_entries = client.get_sub_files(posixpath.dirname(fpath), force_refresh=True)
                        still_there = any(e.get("name") == posixpath.basename(fpath) for e in parent_entries)
                        if still_there:
                            log_row.status = "failed"
                            log_row.reason = "删除后回读发现文件仍存在"
                            log_row.updated_at = now()
                            db.commit()
                            season_failed = True
                            break
                        log_row.status = "succeeded"
                        log_row.updated_at = now()
                        db.commit()
                        deleted_count += 1
                        deleted_files_done.append(f)
                except Exception as exc:
                    # Network timeout or lost response -> mark unknown, NEVER blindly retry!
                    log_row.status = "unknown"
                    log_row.reason = f"响应丢失或异常（需对账核实，未盲重试）: {exc}"
                    log_row.updated_at = now()
                    db.commit()
                    season_failed = True
                    break

            if season_failed:
                failed_seasons.append(skey)
            else:
                # Post-execution forced rescan of affected season
                show_path = s.get("show_path") or ""
                snum = s.get("season_number")
                sdirs = sorted({posixpath.dirname(f["path"]) for f in (s.get("all_files") or []) if f.get("path")})
                refreshed_files: list[dict[str, Any]] = []
                rescan_ok = True
                for sd in sdirs:
                    files_now, f_errs, c_ok = _walk_files(client, sd, force_refresh=True)
                    refreshed_files.extend(files_now)
                    if not c_ok or f_errs:
                        rescan_ok = False
                baseline = fetch_season_baseline(
                    db,
                    library_id=plan.library_id,
                    category=s.get("category") or "国产剧",
                    tmdb_id=s.get("tmdb_id"),
                    season_number=snum,
                    tmdb_fetcher=tmdb_fetcher,
                    season_fetcher=season_fetcher,
                )
                eff = resolve_effective_rules(
                    db,
                    library_id=plan.library_id,
                    category=s.get("category") or "国产剧",
                    tmdb_id=s.get("tmdb_id"),
                    season_number=snum,
                )
                post_analysis = analyze_season_files(
                    files=refreshed_files,
                    season_number=snum,
                    category=s.get("category") or "国产剧",
                    baseline=baseline,
                    scan_complete=rescan_ok,
                    season_key=skey,
                    library_id=plan.library_id,
                    tmdb_id=s.get("tmdb_id"),
                    show_title=s.get("show_title") or "",
                    year=s.get("year") or "",
                )
                post_plan = evaluate_season_plan(post_analysis, eff["rules"])
                rescan_results[skey] = {
                    "season_status": post_plan["season_status"],
                    "version_count": post_plan["stats"]["version_count"],
                    "remaining_missing": {
                        v["version_label"]: v["missing_episodes"] for v in post_plan["versions"]
                    },
                }

        # Optional qB torrent removal (ONLY when explicitly opted in & confirmed, NEVER delete_files=True!)
        if conf.get("cleanup_qb") and deleted_files_done and not failed_seasons:
            adapter = qb_adapter or DefaultQBAdapter()
            qb_scan = inspect_qb_cleanup_candidates(deleted_files_done, kept_files_all, adapter)
            confirmed_hashes = set(conf.get("confirmed_qb_hashes") or [])
            for item in qb_scan["skipped"]:
                qb_skipped.append(item["hash"])
            for item in qb_scan["eligible"]:
                if confirmed_hashes and item["hash"] not in confirmed_hashes:
                    qb_skipped.append(item["hash"])
                    continue
                ok = adapter.delete_torrents(item["instance_id"], [item["hash"]], delete_files=False)
                db.add(VersionCleanupExecutionLog(
                    plan_id=plan.id,
                    plan_revision=plan.revision,
                    batch_id=batch_id,
                    season_key=season_keys[0],
                    action_type="qb_remove",
                    file_id=item["hash"],
                    source_path=item["name"] or "",
                    target_path="",
                    file_identity={"instance_id": item["instance_id"], "hash": item["hash"]},
                    version_key="",
                    is_complete_version=False,
                    status="succeeded" if ok else "failed",
                    reason="仅移除 qB 任务，保留下载文件" if ok else "移除 qB 任务失败",
                    details={"delete_files": False},
                    created_at=now(),
                    updated_at=now(),
                ))
                if ok:
                    qb_removed.append(item["hash"])
            db.commit()

        final_status = "partial_failed" if failed_seasons else "completed"
        plan.status = final_status
        plan.updated_at = now()
        db.commit()

        # Enqueue safe Telegram notification (no tokens/URLs/credentials)
        try:
            ev = "cleanup_error" if failed_seasons else "cleanup_done"
            msg = (
                f"版本清理批次 {batch_id} 部分异常（失败季数 {len(failed_seasons)}，已处理 {deleted_count + moved_count} 个文件）"
                if failed_seasons
                else f"版本清理批次 {batch_id} 已完成（方式 {mode}，处理 {deleted_count + moved_count} 个文件）"
            )
            telegram_notify.enqueue(db, ev, batch_id, msg)
            db.commit()
        except Exception:
            logger.debug("Telegram 通知入队跳过", exc_info=True)

        return {
            "status": final_status,
            "plan_id": plan.id,
            "revision": plan.revision,
            "batch_id": batch_id,
            "execution_mode": mode,
            "deleted_count": deleted_count,
            "moved_count": moved_count,
            "failed_seasons": failed_seasons,
            "rescan": rescan_results,
            "qb_removed_hashes": qb_removed,
            "qb_skipped_hashes": qb_skipped,
        }
    finally:
        try:
            db.query(VersionCleanupSeasonLock).filter_by(batch_id=batch_id).delete(synchronize_session=False)
            db.commit()
        except Exception:
            db.rollback()
        with _EXEC_LOCK:
            for sk in season_keys:
                _ACTIVE_SEASON_KEYS.discard(sk)


def reconcile_execution_batch(db: Session, *, batch_id: str, client: Any = None) -> dict[str, Any]:
    """Reconcile unknown/intended log rows after crash or timeout without blindly retrying."""
    client = client or get_client()
    rows = (
        db.query(VersionCleanupExecutionLog)
        .filter(
            VersionCleanupExecutionLog.batch_id == batch_id,
            VersionCleanupExecutionLog.status.in_(("intended", "unknown")),
        )
        .order_by(VersionCleanupExecutionLog.id.asc())
        .all()
    )
    reconciled_succeeded = 0
    still_present = 0
    for row in rows:
        parent = posixpath.dirname(row.source_path)
        name = posixpath.basename(row.source_path)
        try:
            entries = client.get_sub_files(parent, force_refresh=True)
        except TypeError:
            entries = client.get_sub_files(parent)
        src_live = next((e for e in entries if e.get("name") == name), None)
        if row.action_type in {"direct_delete", "permanent_delete"}:
            if src_live is None:
                row.status = "succeeded"
                row.reason = "对账确认：目标文件已不存在"
                reconciled_succeeded += 1
            else:
                row.status = "skipped"
                row.reason = "对账确认：目标文件仍在原路径，未盲重试"
                still_present += 1
        elif row.action_type == "recycle_move" and row.target_path:
            dst_entries = client.get_sub_files(posixpath.dirname(row.target_path), force_refresh=True)
            dst_live = next((e for e in dst_entries if e.get("name") == posixpath.basename(row.target_path)), None)
            if src_live is None and _identity_matches(dst_live, row.file_identity or {}):
                row.status = "succeeded"
                row.reason = "对账确认：文件已在回收目录"
                reconciled_succeeded += 1
            else:
                row.status = "skipped"
                row.reason = "对账确认：回收状态未完成，请核实后重新预览"
                still_present += 1
        row.updated_at = now()
    db.commit()
    return {
        "batch_id": batch_id,
        "reconciled_succeeded": reconciled_succeeded,
        "still_present": still_present,
    }


def rollback_recycle_batch(db: Session, *, batch_id: str, client: Any = None) -> dict[str, Any]:
    """Reverse-order identity-verified rollback of a recycle batch. Stops immediately on any conflict."""
    client = client or get_client()
    rows = (
        db.query(VersionCleanupExecutionLog)
        .filter_by(batch_id=batch_id, action_type="recycle_move", status="succeeded")
        .order_by(VersionCleanupExecutionLog.id.desc())
        .all()
    )
    if not rows:
        return {"status": "blocked", "reason": "没有可回滚的回收目录记录", "restored_count": 0}

    plan = db.get(VersionCleanupPlan, rows[0].plan_id)
    if plan and plan.account_key and _cd2_account_key(client) != plan.account_key:
        return {"status": "blocked", "reason": "CD2 账号已切换，拒绝回滚", "restored_count": 0}

    restored = 0
    for row in rows:
        src_orig = normalize_cd2_path(row.source_path, label="原路径")
        rec_path = normalize_cd2_path(row.target_path, label="回收路径", allow_recycle=True)
        orig_dir = posixpath.dirname(src_orig)
        orig_name = posixpath.basename(src_orig)
        rec_dir = posixpath.dirname(rec_path)
        rec_name = posixpath.basename(rec_path)

        # Check original path is NOT occupied!
        orig_entries = client.get_sub_files(orig_dir, force_refresh=True)
        if any(e.get("name") == orig_name for e in orig_entries):
            return {
                "status": "blocked",
                "reason": f"原路径已被占用，已停止回滚且不覆盖现有文件: {src_orig}",
                "restored_count": restored,
            }
        # Verify recycled file still matches identity
        rec_entries = client.get_sub_files(rec_dir, force_refresh=True)
        rec_live = next((e for e in rec_entries if e.get("name") == rec_name), None)
        if not _identity_matches(rec_live, row.file_identity or {}):
            return {
                "status": "blocked",
                "reason": f"回收文件身份不匹配或已缺失，已停止回滚: {rec_path}",
                "restored_count": restored,
            }
        resp = client.move_files([rec_path], orig_dir, conflict_policy=2)
        if not resp or not resp.get("success"):
            return {
                "status": "blocked",
                "reason": f"回滚移动失败: {(resp or {}).get('errorMessage') or rec_path}",
                "restored_count": restored,
            }
        row.status = "rolled_back"
        row.updated_at = now()
        db.add(VersionCleanupExecutionLog(
            plan_id=row.plan_id,
            plan_revision=row.plan_revision,
            batch_id=batch_id,
            season_key=row.season_key,
            action_type="rollback_move",
            file_id=row.file_id,
            source_path=rec_path,
            target_path=src_orig,
            file_identity=row.file_identity or {},
            version_key=row.version_key,
            is_complete_version=row.is_complete_version,
            status="succeeded",
            reason="回收目录逆序回滚成功",
            details={},
            created_at=now(),
            updated_at=now(),
        ))
        db.commit()
        restored += 1

    if plan:
        plan.status = "rolled_back"
        plan.updated_at = now()
        db.commit()

    return {"status": "rolled_back", "batch_id": batch_id, "restored_count": restored}
