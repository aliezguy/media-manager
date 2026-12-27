"""
Scheduler Service — APScheduler 集成 + 定时目录扫描逻辑。

- 启动时加载所有 is_active=True 的 ScheduledTask 并注册 Cron 任务
- 扫描函数通过 BFS（最大深度 4）遍历 CD2 目录树，按规则识别候选剧集目录
- 候选目录严格串行处理（逐个 auto_process_show + 3s 缓冲），单目录失败不中止后续
- 提供 add/update/remove 方法供 CRUD 路由同步调度器状态
"""

import logging
import re
import threading
import time
import traceback
from collections import deque
from datetime import datetime
from threading import Lock

import grpc
from apscheduler.jobstores.base import JobLookupError
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy.orm import Session

from database import SessionLocal
from models import ScheduledTask, ScanRunLog
from services.cd2_service import get_client as get_cd2_client
from services.task_flow_service import auto_process_show
from services.organize_preview import PREVIEW_CATEGORIES

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
_MAX_SCAN_DEPTH = 4                # BFS 最大扫描深度
_MAX_TOTAL_VISITED = 5000          # BFS 最大访问目录数（安全阀，防死循环）
_SEQUENTIAL_BUFFER_SECONDS = 3     # 串行处理间隔（秒）
_YEAR_RE = re.compile(r'^\d{4}$')  # 匹配四位数字年份

# ---------------------------------------------------------------------------
# 全局调度器实例（单例）
# ---------------------------------------------------------------------------
scheduler = AsyncIOScheduler()
_rss_cd2_upload_lock = Lock()
_rss_cd2_scan_retry_at = 0.0


def _get_db() -> Session:
    """获取一个新的数据库会话。"""
    return SessionLocal()


# ---------------------------------------------------------------------------
# 候选目录识别
# ---------------------------------------------------------------------------
def _is_candidate(dir_name: str, parent_name: str) -> bool:
    """判定一个子目录是否为「待洗版电视剧目录」。

    满足以下 **任一** 条件即命中：
    1. 目录名包含 ``tmdb``（不区分大小写），例如 ``主角 {tmdb=284110}``。
    2. 该目录的**直接父目录**名称是一个四位年份，例如父目录名为 ``2024``。
    """
    if 'tmdb' in dir_name.lower():
        return True
    if _YEAR_RE.match(parent_name):
        return True
    return False


def _collect_candidates(root_path: str, cd2) -> tuple[list[dict], int, int]:
    """BFS 遍历 CD2 目录树，收集所有候选剧集目录。

    参数：
        root_path: CD2 起始路径。
        cd2: 已连接的 CD2Client 实例。

    返回：
        (candidates, total_visited, max_depth_reached)

        candidates — 按发现顺序排列的候选列表，每个元素包含：
            name, full_path, parent_name, depth
        total_visited — BFS 访问过的目录总数（用于统计）。
        max_depth_reached — 实际到达的最大深度。

    遍历规则：
    - 最大深度 ``_MAX_SCAN_DEPTH``（4 层），防止无限递归。
    - 使用 ``visited`` 集合按规范化路径去重，防止符号链接或挂载点导致的环路。
    - 命中候选后**不再深入该子树**（避免把 Season 1 等子目录误扫）。
    """
    candidates: list[dict] = []
    visited: set[str] = set()
    # BFS 队列: (path, parent_name, depth) — 使用 deque 实现 O(1) popleft
    queue: deque[tuple[str, str, int]] = deque()
    queue.append((root_path, "", 0))
    visited.add(root_path.rstrip("/"))

    total_visited = 0
    max_depth_reached = 0

    while queue:
        current_path, parent_name, depth = queue.popleft()
        max_depth_reached = max(max_depth_reached, depth)

        if depth >= _MAX_SCAN_DEPTH:
            continue

        # ---- 获取当前目录下的子文件/子目录 ----
        try:
            sub_files = cd2.get_sub_files(current_path)
        except Exception as e:
            logger.warning(
                "[Scheduler] CD2 get_sub_files('%s') 失败: %s", current_path, e
            )
            continue

        for f in sub_files:
            if not f.get("isDirectory"):
                continue

            dir_name: str = f.get("name", "")
            full_path: str = f.get("fullPathName", "")
            if not dir_name or not full_path:
                continue

            # 去重（规范化尾部斜杠）
            normalized = full_path.rstrip("/")
            if normalized in visited:
                continue
            visited.add(normalized)
            total_visited += 1

            # 安全阀：防止目录结构异常膨胀导致资源耗尽
            if total_visited > _MAX_TOTAL_VISITED:
                logger.warning(
                    "[Scheduler] BFS 已访问 %d 个目录（超过上限 %d），停止遍历",
                    total_visited, _MAX_TOTAL_VISITED,
                )
                queue.clear()
                break

            if _is_candidate(dir_name, parent_name):
                candidates.append({
                    "name": dir_name,
                    "full_path": full_path,
                    "parent_name": parent_name,
                    "depth": depth + 1,
                })
                # 命中候选 → 不深入子树
            else:
                # 未命中 → 继续向下探索
                if depth + 1 < _MAX_SCAN_DEPTH:
                    queue.append((full_path, dir_name, depth + 1))

    return candidates, total_visited, max_depth_reached


# ---------------------------------------------------------------------------
# 扫描核心逻辑（同步函数 — 在线程中运行，避免阻塞 event loop）
# ---------------------------------------------------------------------------
def execute_scan(task_id: int, trigger_type: str = "MANUAL") -> None:
    """执行一次目录扫描（同步，在线程中运行）。

    流程：
    1. 从 DB 加载 ScheduledTask。
    2. BFS 遍历 directory_path（最大深度 4），按规则收集候选剧集目录。
    3. **严格串行**处理每个候选目录：逐个调用 auto_process_show，
       每个之间间隔 ``_SEQUENTIAL_BUFFER_SECONDS`` 秒。
    4. 记录 ScanRunLog（含遍历统计 + 串行处理清单）。

    单个目录解析失败 **不会** 导致整个扫描任务崩溃，
    缓冲等待在异常时同样生效，确保后续剧集正常执行。
    """
    db: Session = _get_db()
    task: ScheduledTask | None = None
    log_entry: ScanRunLog | None = None

    try:
        # ================================================================
        # 阶段 1：加载任务
        # ================================================================
        task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
        if task is None:
            logger.error("[Scheduler] Task id=%s not found, aborting scan", task_id)
            return

        directory_path = task.directory_path
        logger.info(
            "[Scheduler] ===== 开始扫描 task=%d path='%s' trigger=%s =====",
            task_id, directory_path, trigger_type,
        )

        # ================================================================
        # 阶段 2：创建 ScanRunLog（preliminary）
        # ================================================================
        log_entry = ScanRunLog(
            task_id=task_id,
            status="RUNNING",
            trigger_type=trigger_type,
            scanned_count=0,
            processed_count=0,
            details={},
        )
        db.add(log_entry)
        db.commit()
        db.refresh(log_entry)

        # ================================================================
        # 阶段 3：BFS 收集候选目录
        # ================================================================
        try:
            cd2 = get_cd2_client()
        except Exception as e:
            logger.error("[Scheduler] 无法连接 CD2: %s", e)
            log_entry.status = "FAILED"
            log_entry.details = {"error": f"CD2 连接失败: {str(e)}"}
            db.commit()
            return

        try:
            candidates, total_visited, max_depth = _collect_candidates(
                directory_path, cd2
            )
        except Exception as e:
            logger.error(
                "[Scheduler] BFS 遍历失败 '%s': %s\n%s",
                directory_path, e, traceback.format_exc(),
            )
            log_entry.status = "FAILED"
            log_entry.details = {"error": f"BFS 遍历失败: {str(e)}"}
            db.commit()
            return

        candidate_count = len(candidates)
        log_entry.scanned_count = candidate_count

        logger.info(
            "[Scheduler] task=%d BFS 完成: 访问了 %d 个目录（最大深度 %d），"
            "命中 %d 个候选剧集",
            task_id, total_visited, max_depth, candidate_count,
        )

        if candidate_count == 0:
            log_entry.status = "SUCCESS"
            log_entry.processed_count = 0
            log_entry.details = {
                "traversal": {
                    "total_visited": total_visited,
                    "max_depth_reached": max_depth,
                },
                "candidates": 0,
                "processed": 0,
                "errors": 0,
                "mode": "sequential",
                "items": [],
            }
            db.commit()
            task.last_run_at = datetime.now()
            db.commit()
            logger.info("[Scheduler] task=%d 无候选目录，扫描结束", task_id)
            return

        # ================================================================
        # 阶段 4：严格串行处理
        # ================================================================
        detail_items: list[dict] = []
        processed_count = 0
        error_count = 0

        for idx, cand in enumerate(candidates, start=1):
            dir_name = cand["name"]
            logger.info(
                "[Scheduler] task=%d [%d/%d] 开始处理: '%s' (depth=%d, parent='%s')",
                task_id, idx, candidate_count, dir_name,
                cand["depth"], cand["parent_name"],
            )

            item_result = {
                "order": idx,
                "dir_name": dir_name,
                "full_path": cand["full_path"],
                "depth": cand["depth"],
                "parent_name": cand["parent_name"],
                "success": False,
                "stage": "error",
                "message": "",
            }

            try:
                # 分类目录优先，防止 TMDB 误分类让预览进入旧洗版流程。
                category = next((part for part in reversed(cand["full_path"].split("/")[:-1])
                                 if part in PREVIEW_CATEGORIES), "")
                r = auto_process_show(
                    torrent_name=dir_name,
                    tmdb_id=None,
                    qb_config_id="",
                    category=category,
                    db=db,
                )
                item_result["success"] = r.get("success", False)
                item_result["stage"] = r.get("stage", "unknown")
                item_result["message"] = r.get("message", "")
                item_result["task_id"] = r.get("task_id")
                item_result["tmdb_id"] = r.get("tmdb_id")

                if r.get("stage") == "preview":
                    item_result["plan"] = r["details"]["plan"]

                if r.get("success"):
                    processed_count += 1
                    logger.info(
                        "[Scheduler] task=%d [%d/%d] '%s' → OK stage=%s "
                        "task_flow_id=%s",
                        task_id, idx, candidate_count, dir_name,
                        item_result["stage"], r.get("task_id"),
                    )
                else:
                    error_count += 1
                    logger.warning(
                        "[Scheduler] task=%d [%d/%d] '%s' → FAILED stage=%s: %s",
                        task_id, idx, candidate_count, dir_name,
                        item_result["stage"], item_result["message"],
                    )
            except Exception as e:
                error_count += 1
                item_result["success"] = False
                item_result["stage"] = "exception"
                item_result["message"] = str(e)
                logger.error(
                    "[Scheduler] task=%d [%d/%d] '%s' → 异常: %s\n%s",
                    task_id, idx, candidate_count, dir_name,
                    e, traceback.format_exc(),
                )

            detail_items.append(item_result)

            # ---- 串行缓冲：无论成功/失败/异常，都等待后再处理下一个 ----
            if idx < candidate_count:
                logger.debug(
                    "[Scheduler] task=%d 等待 %ds 后处理下一个...",
                    task_id, _SEQUENTIAL_BUFFER_SECONDS,
                )
                time.sleep(_SEQUENTIAL_BUFFER_SECONDS)

        # ================================================================
        # 阶段 5：更新日志最终状态
        # ================================================================
        log_entry.processed_count = processed_count
        log_entry.status = "SUCCESS"  # 扫描流程本身完成（即使部分 item 失败）
        log_entry.details = {
            "traversal": {
                "total_visited": total_visited,
                "max_depth_reached": max_depth,
            },
            "candidates": candidate_count,
            "processed": processed_count,
            "errors": error_count,
            "mode": "sequential",
            "buffer_seconds": _SEQUENTIAL_BUFFER_SECONDS,
            "items": detail_items,
        }
        db.commit()

        # ---- 更新任务 last_run_at ----
        task.last_run_at = datetime.now()
        db.commit()

        logger.info(
            "[Scheduler] ===== task=%d 扫描完成 candidates=%d processed=%d "
            "errors=%d =====",
            task_id, candidate_count, processed_count, error_count,
        )

    except Exception as e:
        logger.error(
            "[Scheduler] task=%d 扫描崩溃: %s\n%s",
            task_id, e, traceback.format_exc(),
        )
        if log_entry is not None:
            try:
                log_entry.status = "FAILED"
                log_entry.details = log_entry.details or {}
                log_entry.details["fatal_error"] = str(e)
                db.commit()
            except Exception:
                pass
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 调度器生命周期管理
# ---------------------------------------------------------------------------
def _build_job_id(task_id: int) -> str:
    """为 ScheduledTask 生成唯一的 APScheduler job ID。"""
    return f"scheduled_scan_{task_id}"


async def _cron_job_wrapper(task_id: int):
    """Cron 触发时的包装函数 — 在线程中运行 execute_scan 避免阻塞 event loop。"""
    import asyncio
    logger.info("[Scheduler] Cron 触发 task=%d", task_id)
    await asyncio.to_thread(execute_scan, task_id, "CRON")


def add_job(task: ScheduledTask) -> None:
    """为已持久化的 ScheduledTask 注册 Cron 任务。"""
    job_id = _build_job_id(task.id)
    try:
        scheduler.add_job(
            _cron_job_wrapper,
            trigger=CronTrigger.from_crontab(task.cron_expression),
            args=[task.id],
            id=job_id,
            replace_existing=True,
        )
        logger.info(
            "[Scheduler] 已注册 job=%s cron='%s' path=%s",
            job_id, task.cron_expression, task.directory_path,
        )
    except Exception as e:
        logger.error(
            "[Scheduler] 注册 job=%s 失败 (cron='%s'): %s",
            job_id, task.cron_expression, e,
        )


def remove_job(task_id: int) -> None:
    """从调度器中移除指定任务的 Cron 作业。"""
    job_id = _build_job_id(task_id)
    try:
        scheduler.remove_job(job_id)
        logger.info("[Scheduler] 已移除 job=%s", job_id)
    except Exception:
        # Job may not exist in scheduler
        pass


def update_job(task: ScheduledTask) -> None:
    """更新调度任务：先移除旧作业，再根据当前状态注册。"""
    remove_job(task.id)
    if task.is_active:
        add_job(task)
    else:
        logger.info("[Scheduler] task=%d is_active=False, 跳过注册", task.id)


def sync_rss_cleanup_job() -> None:
    """Register or remove the optional RSS non-free retention audit job."""
    from config.settings import load_config
    from croniter import croniter

    job_id = "rss_non_free_cleanup"
    try:
        scheduler.remove_job(job_id)
    except Exception:
        pass
    cfg = load_config().get("rss_cleanup_job", {}) or {}
    cron_expression = str(cfg.get("cron_expression") or "")
    if not cfg.get("is_active") or not croniter.is_valid(cron_expression):
        logger.info("[Scheduler] RSS 非免费记录保留检查未启用")
        return
    scheduler.add_job(
        _rss_cleanup_job,
        trigger=CronTrigger.from_crontab(cron_expression),
        id=job_id,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=60,
    )
    logger.info("[Scheduler] 已注册 RSS 非免费记录保留检查 cron='%s'", cron_expression)


async def _rss_cleanup_job():
    """Cron entrypoint for reviewing and retaining non-free RSS records."""
    import asyncio
    from services.rss_service import cleanup_non_free_items

    def _run():
        db = _get_db()
        try:
            result = cleanup_non_free_items(db)
            logger.info("[Scheduler] RSS 非免费记录保留检查完成: %s", result)
        except Exception:
            db.rollback()
            logger.exception("[Scheduler] RSS 非免费记录保留检查失败")
        finally:
            db.close()

    await asyncio.to_thread(_run)


def _load_cd2_upload_rules():
    from config.settings import load_config
    from services.rss_cd2_upload_service import get_upload_settings

    return get_upload_settings(load_config())


def _on_source_watch_event(event: dict) -> None:
    from services.rss_cd2_source_jobs import enqueue_file_candidate, enqueue_rule_scan
    from services.rss_cd2_upload_service import record_upload_log

    kind = event.get("event")
    rules = _load_cd2_upload_rules()
    by_id = {r.rule_id: r for r in rules}
    db = _get_db()
    woke = False
    try:
        if kind == "ready":
            for rule_id in event.get("rules") or []:
                target = by_id.get(rule_id)
                if target is not None and target.scan_source and target.source_root is not None:
                    enqueue_rule_scan(db, target, reason="ready")
                    woke = True
            for failed in event.get("failed_rules") or []:
                rid = failed.get("rule_id") or ""
                target = by_id.get(rid)
                record_upload_log(
                    db, origin="source", phase="scan", status="failed",
                    detail=f"[rule={rid}] 实时监听注册失败 ({failed.get('code') or 'watch_error'})：{failed.get('reason') or ''}",
                    source_path=str(target.source_root) if target and target.source_root else None,
                    target_path=target.target_dir if target else None,
                )
        elif kind == "rule_ready":
            target = by_id.get(event.get("rule_id") or "")
            if target is not None and target.scan_source and target.source_root is not None:
                enqueue_rule_scan(db, target, reason="rule_ready")
                woke = True
        elif kind == "rule_failed":
            rid = event.get("rule_id") or ""
            target = by_id.get(rid)
            record_upload_log(
                db, origin="source", phase="scan", status="failed",
                detail=f"[rule={rid}] 实时监听异常 ({event.get('code') or 'watch_error'})：{event.get('reason') or ''}",
                source_path=str(target.source_root) if target and target.source_root else None,
                target_path=target.target_dir if target else None,
            )
        elif kind == "resync_required":
            reason = str(event.get("reason") or "resync_required")
            for rule_id in event.get("rules") or []:
                target = by_id.get(rule_id)
                if target is not None and target.scan_source and target.source_root is not None:
                    enqueue_rule_scan(db, target, reason=reason)
                    woke = True
        elif kind in ("created", "close_write", "moved_in"):
            target = by_id.get(event.get("rule_id") or "")
            path = event.get("path")
            if target is not None and target.scan_source and target.source_root is not None and path:
                job, _ = enqueue_file_candidate(
                    db, target, rules, str(path), kind, identity=event.get("identity"),
                )
                if job is not None and job.status == "queued":
                    woke = True
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("[Scheduler] 处理源目录监听事件失败 event=%s", kind)
    finally:
        db.close()

    if woke:
        _source_job_processor.wake()


from services.rss_cd2_source_jobs import SourceJobProcessor, enqueue_rule_scan, get_queue_summary
from services.rss_cd2_source_watcher import SourceWatchManager

_source_watch_manager = SourceWatchManager(on_event=_on_source_watch_event)
_source_job_processor = SourceJobProcessor(
    session_factory=_get_db,
    load_rules=_load_cd2_upload_rules,
    upload_lock=_rss_cd2_upload_lock,
)


def start_rss_cd2_source_processor() -> None:
    _source_job_processor.start()


def stop_rss_cd2_source_watchers() -> None:
    _source_watch_manager.stop_all()
    _source_job_processor.stop()


def get_rss_cd2_source_status() -> dict:
    db = _get_db()
    try:
        queue = get_queue_summary(db)
    finally:
        db.close()
    return {
        "watcher": _source_watch_manager.get_status(),
        "queue": queue,
    }


def sync_rss_cd2_upload_job() -> None:
    rules = _load_cd2_upload_rules()
    prefix = "rss_cd2_timed_upload_"
    jobs = {prefix + rule.rule_id: rule for rule in rules if rule.cron is not None}
    for job in scheduler.get_jobs():
        if job.id.startswith(prefix) and job.id not in jobs:
            try:
                scheduler.remove_job(job.id)
            except JobLookupError:
                pass
    for job_id, rule in jobs.items():
        scheduler.add_job(
            _rss_cd2_timed_upload_job, trigger=rule.cron, args=[rule.rule_id], id=job_id,
            replace_existing=True, max_instances=1, coalesce=True, misfire_grace_time=60,
        )
    _source_watch_manager.sync_watchers(rules)


def trigger_manual_source_scan(rule_id: str | None = None) -> dict:
    rules = _load_cd2_upload_rules()
    targets = [
        rule for rule in rules
        if rule.source_root is not None and (rule_id is None or rule.rule_id == rule_id)
    ]
    if not targets:
        if rule_id is not None:
            raise ValueError("未找到对应的已启用源目录规则，请确认规则已启用、已保存且填写了源目录。")
        raise ValueError("当前没有已启用且配置了源目录的秒传规则。")

    scan_ids: list[int] = []
    rule_ids: list[str] = []
    created_count = 0
    db = _get_db()
    try:
        for target in targets:
            job, created = enqueue_rule_scan(db, target, reason="manual", manual=True)
            scan_ids.append(job.id)
            rule_ids.append(target.rule_id)
            if created:
                created_count += 1
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    _source_job_processor.wake()
    if created_count:
        message = f"已将 {len(rule_ids)} 条规则的源目录扫描加入队列，请稍后在秒传记录中查看结果"
    else:
        message = f"{len(rule_ids)} 条规则的源目录扫描已在队列或执行中，已复用现有任务"
    return {
        "status": "queued",
        "rule_ids": rule_ids,
        "scan_ids": scan_ids,
        "message": message,
    }


def _run_rss_cd2_uploads(db: Session, *, rule_id: str | None = None) -> None:
    from config.settings import load_config
    from services.rss_cd2_upload_service import (
        get_upload_settings, record_upload_log, run_pending_uploads, run_scheduled_scan, upload_error_detail,
    )

    global _rss_cd2_scan_retry_at
    with _rss_cd2_upload_lock:
        if time.time() < _rss_cd2_scan_retry_at:
            return
        rules = get_upload_settings(load_config())
        for settings in rules:
            if rule_id is not None and (settings.rule_id != rule_id or settings.cron is None):
                continue
            origin = "rss"
            try:
                if not run_pending_uploads(db, settings, retry_retained=rule_id is not None):
                    _rss_cd2_scan_retry_at = time.time() + 120
                    return
                if rule_id is not None:
                    origin = "scan"
                    if not run_scheduled_scan(db, settings, rules):
                        _rss_cd2_scan_retry_at = time.time() + 120
            except (OSError, ValueError, RuntimeError, grpc.RpcError) as exc:
                db.rollback()
                source_root = settings.scan_root if origin == "scan" else settings.source_root
                record_upload_log(db, origin=origin, rule_id=settings.rule_id, phase="job", status="failed", detail=upload_error_detail(exc),
                                  source_path=str(source_root) if source_root else None, target_path=settings.target_dir)
                db.commit()


async def _rss_cd2_timed_upload_job(rule_id: str):
    import asyncio

    def _run():
        db = _get_db()
        try:
            _run_rss_cd2_uploads(db, rule_id=rule_id)
        except Exception:
            db.rollback()
            logger.exception("[Scheduler] RSS CD2 定时秒传检查失败")
        finally:
            db.close()

    await asyncio.to_thread(_run)


async def _rss_completed_cleanup_job():
    """Remove completed qB records and process any queued RSS CD2 uploads."""
    import asyncio
    from services.rss_download_cleanup_service import cleanup_completed_rss_downloads

    def _run():
        db = _get_db()
        try:
            result = cleanup_completed_rss_downloads(db)
            logger.info("[Scheduler] RSS qB 完成任务清理完成: %s", result)
            _run_rss_cd2_uploads(db)
        except Exception:
            db.rollback()
            logger.exception("[Scheduler] RSS qB 完成任务清理失败")
        finally:
            db.close()

    await asyncio.to_thread(_run)


async def _rss_free_deadline_pause_job():
    """Stop incomplete RSS downloads shortly before freeleech expires."""
    import asyncio
    from services.rss_free_deadline_service import pause_expiring_rss_downloads

    def _run():
        db = _get_db()
        try:
            result = pause_expiring_rss_downloads(db)
            if result["paused"] or result["failed"] or result["unmatched"]:
                logger.info("[Scheduler] RSS 免费截止保护: %s", result)
        finally:
            db.close()

    await asyncio.to_thread(_run)


def load_all_tasks() -> None:
    """启动时从数据库加载所有活跃任务并注册。"""
    db: Session = _get_db()
    try:
        tasks = db.query(ScheduledTask).filter(ScheduledTask.is_active == True).all()
        for t in tasks:
            add_job(t)
        logger.info("[Scheduler] 已从数据库加载 %d 个活跃任务", len(tasks))
    except Exception as e:
        logger.error("[Scheduler] 加载任务失败: %s", e)
    finally:
        db.close()

    from services.organize_jobs import tick as organize_tick
    scheduler.add_job(organize_tick, trigger="interval", seconds=60, id="organize_jobs",
                      max_instances=1, coalesce=True, replace_existing=True)

    # ---- 注册 Case C 超时兜底检查任务（每 60 秒执行一次）----
    try:
        scheduler.add_job(
            _season_delete_timeout_job,
            trigger="interval",
            seconds=60,
            id="season_delete_timeout_check",
            replace_existing=True,
        )
        logger.info("[Scheduler] 已注册 Case C 超时兜底检查 (interval=60s)")
    except Exception as e:
        logger.error("[Scheduler] 注册超时检查任务失败: %s", e)

    # ---- 注册可配置的汉化/审计定时任务（config.yaml 中 localization_job/audit_job）----
    try:
        from services.maintenance_jobs import load_maintenance_jobs
        load_maintenance_jobs()
    except Exception as e:
        logger.error("[Scheduler] 注册维护任务失败: %s", e)

    # ---- 注册 RSS 全量轮询（每 30 分钟执行一次）----
    try:
        # Import locally to avoid the RSS router/service import cycle at startup.
        from services.rss_service import poll_all_feeds

        scheduler.add_job(
            poll_all_feeds,
            trigger="interval",
            minutes=30,
            id="rss_poll_all",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=60,
        )
        logger.info("[Scheduler] 已注册 RSS 全量轮询 (interval=30m)")
    except Exception as e:
        logger.error("[Scheduler] 注册 RSS 全量轮询失败: %s", e)

    try:
        scheduler.add_job(
            _rss_completed_cleanup_job,
            trigger="interval",
            seconds=60,
            id="rss_completed_cleanup",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=60,
        )
        logger.info("[Scheduler] 已注册 RSS qB 完成任务清理 (interval=60s)")
    except Exception as e:
        logger.error("[Scheduler] 注册 RSS qB 完成任务清理失败: %s", e)

    try:
        scheduler.add_job(
            _rss_free_deadline_pause_job,
            trigger="interval",
            seconds=60,
            id="rss_free_deadline_pause",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=60,
        )
        logger.info("[Scheduler] 已注册 RSS 免费截止保护 (interval=60s)")
    except Exception as e:
        logger.error("[Scheduler] 注册 RSS 免费截止保护失败: %s", e)

    try:
        sync_rss_cleanup_job()
    except Exception as e:
        logger.error("[Scheduler] 注册 RSS 非免费记录保留检查失败: %s", e)

    try:
        sync_rss_cd2_upload_job()
    except Exception as e:
        logger.error("[Scheduler] 注册 RSS CD2 定时秒传检查失败: %s", e)


async def _season_delete_timeout_job():
    """超时兜底检查 — 在线程中运行以支持同步 DB 操作。"""
    import asyncio
    from services.task_flow_service import resolve_season_delete_timeouts

    def _run():
        db: Session = _get_db()
        try:
            count = resolve_season_delete_timeouts(db)
            if count > 0:
                logger.info("[TimeoutCheck] 处理了 %d 个超时的 pending Season", count)
        except Exception as e:
            logger.error("[TimeoutCheck] 执行失败: %s", e)
        finally:
            db.close()

    await asyncio.to_thread(_run)
