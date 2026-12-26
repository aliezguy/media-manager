"""Persistent source-directory job queue and single event-driven processor.

Separates event ingestion / API enqueueing from NAS SHA-1 and CD2 rapid-upload
execution, enforces completion guards, manages shared CD2 account cooldowns,
and provides crash-safe recovery for finish confirmation, verification, and
retry-directory moves.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import threading
import time
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, Callable
from uuid import uuid4

import grpc
from sqlalchemy import asc
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from config.settings import load_config
from models import RssCd2Cooldown, RssCd2SourceJob, RssFeed, RssItem
from services import rss_cd2_nas_files
from services.cd2_service import CD2Client, RapidProbeResult, get_cd2_account_key
from services.qb_service import get_qb_client
from services.rss_cd2_upload_service import (
    DEFAULT_RULE_ID,
    PENDING,
    VIDEO_SUFFIXES,
    FileHostUnavailable,
    UploadSettings,
    _file_operation,
    match_upload_rule,
    record_upload_log,
    rule_config_snapshot,
    upload_error_detail,
)

logger = logging.getLogger(__name__)

_ACTIVE_FILE_STATUSES = {
    "queued", "waiting_evidence", "retrying", "running",
    "verify_pending", "finish_confirmed", "move_pending",
}
_CLAIMABLE_STATUSES = ("finish_confirmed", "move_pending", "verify_pending", "queued", "retrying")
_EVIDENCE_RANK = {
    "created": 0,
    "enumerated": 1,
    "manual": 1,
    "close_write": 2,
    "moved_in": 3,
    "qb_manifest": 4,
}
_RATE_LIMIT_RE = re.compile(r"\b(?:405|429|770004)\b|访问上限")
_TRANSIENT_GRPC_RE = re.compile(r"\b(?:UNAVAILABLE|DEADLINE_EXCEEDED|RESOURCE_EXHAUSTED|ABORTED)\b")
_BASE_RETRY_SECONDS = 120.0
_MAX_RETRY_SECONDS = 1800.0
_DEFAULT_STABILITY_DELAY = 2.0
_DEFAULT_DEBOUNCE_SECONDS = 2.0
_MAX_COALESCE_WAIT_SECONDS = 15.0


def _sha256_key(parts: list[Any]) -> str:
    raw = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _is_evidence_ready(evidence: str | None, source_completed_only: bool) -> bool:
    if not evidence:
        return False
    if source_completed_only:
        return evidence in {"created", "close_write", "moved_in", "enumerated", "manual", "qb_manifest"}
    return evidence in {"moved_in", "close_write", "qb_manifest"}


def _has_separate_retry_dir(settings: UploadSettings) -> bool:
    if settings.source_root is None or settings.scan_root is None:
        return False
    return (
        settings.source_root != settings.scan_root
        and not settings.source_root.is_relative_to(settings.scan_root)
        and not settings.scan_root.is_relative_to(settings.source_root)
    )


def _backoff_seconds(attempts: int, base: float = _BASE_RETRY_SECONDS) -> float:
    return min(base * (2 ** max(0, min(attempts - 1, 5))), _MAX_RETRY_SECONDS)


def _is_rate_limit(detail: str | None) -> bool:
    return bool(_RATE_LIMIT_RE.search(detail or ""))


def _is_transient_error(exc: Exception | None, detail: str | None) -> bool:
    if isinstance(exc, FileHostUnavailable):
        return True
    if _is_rate_limit(detail):
        return True
    return bool(_TRANSIENT_GRPC_RE.search(detail or ""))


def _log_detail(batch_id: str | None, rule_id: str, message: str) -> str:
    prefix = f"[rule={rule_id}"
    if batch_id:
        prefix += f" batch={batch_id}"
    prefix += "] "
    return prefix + message


def _reserved_rss_paths(db: Session, rule_id: str) -> set[str]:
    manifests = db.query(RssItem.raw_data).filter(
        RssItem.status == "CLEANED",
        RssItem.raw_data["cd2_upload"]["status"].as_string() == "pending",
    )
    reserved: set[str] = set()
    for (data,) in manifests:
        job = (data or {}).get("cd2_upload") or {}
        if job.get("rule_id", DEFAULT_RULE_ID) == rule_id:
            reserved.update(entry["path"] for entry in job.get("files") or [] if entry.get("status") in PENDING)
    return reserved


def _default_qb_inspector(rules: list[UploadSettings]) -> dict[str, Any]:
    cfg = load_config()
    active_configs = [c for c in (cfg.get("qb_configs") or []) if c.get("id") and c.get("active", True)]
    if not active_configs:
        return {"available": True, "incomplete_paths": set()}

    source_roots = [r.source_root for r in rules if r.source_root is not None]
    protected_paths: set[str] = set()
    for qb_cfg in active_configs:
        config_id = str(qb_cfg["id"])
        try:
            client = get_qb_client(qb_cfg)
            if client is None:
                raise ConnectionError("qB connection is unavailable")
            torrents = client.torrents_info()
        except Exception as exc:
            logger.warning("[CD2SourceJobs] qB 查询失败 config=%s: %s", config_id, type(exc).__name__)
            return {"available": False, "incomplete_paths": set(), "error": type(exc).__name__}
        for torrent in torrents:
            torrent_hash = getattr(torrent, "hash", None)
            if not torrent_hash:
                continue
            save_path_str = str(getattr(torrent, "save_path", "") or "").strip()
            if not save_path_str:
                continue
            save_path = Path(save_path_str)
            if not save_path.is_absolute() or ".." in save_path.parts:
                continue
            if not any(save_path.is_relative_to(root) or root.is_relative_to(save_path) for root in source_roots):
                continue
            try:
                files = client.torrents_files(torrent_hash=torrent_hash)
            except Exception as exc:
                logger.warning("[CD2SourceJobs] qB 文件列表查询失败 config=%s: %s", config_id, type(exc).__name__)
                return {"available": False, "incomplete_paths": set(), "error": type(exc).__name__}
            for entry in files:
                rel = PurePosixPath(entry.get("name") or ".")
                if rel.is_absolute() or ".." in rel.parts:
                    continue
                protected_paths.add(str(save_path / rel))
    return {"available": True, "incomplete_paths": protected_paths}


def _exclude_roots_for_rule(settings: UploadSettings, all_rules: list[UploadSettings]) -> list[str]:
    folder = settings.source_root
    if folder is None:
        return []
    file_host = [settings.nas_ssh_host, settings.nas_ssh_port]
    excluded: set[str] = set()
    for rule in all_rules:
        if [rule.nas_ssh_host, rule.nas_ssh_port] != file_host:
            continue
        if rule.source_root is not None and rule.rule_id != settings.rule_id and rule.source_root.is_relative_to(folder):
            excluded.add(str(rule.source_root))
        if rule.scan_root is not None and rule.scan_root.is_relative_to(folder):
            excluded.add(str(rule.scan_root))
    return sorted(excluded)


def _belongs_to_rule(source_path: str, settings: UploadSettings, all_rules: list[UploadSettings]) -> bool:
    if settings.source_root is None:
        return False
    path = Path(source_path)
    if not path.is_absolute() or ".." in path.parts or path == settings.source_root:
        return False
    if not path.is_relative_to(settings.source_root):
        return False
    # Check deepest matching source rule on the same host.
    same_host = [
        r for r in all_rules
        if [r.nas_ssh_host, r.nas_ssh_port] == [settings.nas_ssh_host, settings.nas_ssh_port]
    ]
    deepest = match_upload_rule(same_host, str(path.parent))
    if deepest is not None and deepest.rule_id != settings.rule_id:
        return False
    for ex in _exclude_roots_for_rule(settings, same_host):
        if path.is_relative_to(Path(ex)):
            return False
    return True


def _file_dedupe_key(settings: UploadSettings, source_path: str, identity: list[int] | None) -> str:
    version = identity[:4] if isinstance(identity, list) and len(identity) >= 4 else "path-only"
    return "file:" + _sha256_key([
        "file",
        settings.nas_ssh_host,
        settings.nas_ssh_port,
        settings.rule_id,
        source_path,
        version,
    ])[:60]


def _scan_dedupe_key(rule_id: str, config_version: str) -> str:
    return "scan:" + _sha256_key(["rule_scan", rule_id, config_version])[:60]


def enqueue_file_candidate(
    db: Session,
    settings: UploadSettings,
    all_rules: list[UploadSettings],
    source_path: str,
    evidence: str,
    *,
    identity: list[int] | None = None,
    batch_id: str | None = None,
    manual: bool = False,
    now: datetime | None = None,
    debounce_seconds: float = _DEFAULT_DEBOUNCE_SECONDS,
) -> tuple[RssCd2SourceJob | None, bool]:
    """Upsert a file candidate job with coalescing and version-aware deduplication."""
    if not _belongs_to_rule(source_path, settings, all_rules):
        return None, False

    ts = now or datetime.now()
    if identity is None and not settings.nas_ssh_host:
        identity = rss_cd2_nas_files._safe_identity(Path(source_path))

    config_version, snapshot = rule_config_snapshot(settings)
    ready = _is_evidence_ready(evidence, settings.source_completed_only)
    target_status = "queued" if ready else "waiting_evidence"
    desired_run_at = ts + timedelta(seconds=debounce_seconds) if ready else ts

    # Check active jobs on the same (rule_id, source_path).
    active_matches = (
        db.query(RssCd2SourceJob)
        .filter(
            RssCd2SourceJob.kind == "file",
            RssCd2SourceJob.rule_id == settings.rule_id,
            RssCd2SourceJob.source_path == source_path,
            RssCd2SourceJob.status.in_(_ACTIVE_FILE_STATUSES),
        )
        .order_by(RssCd2SourceJob.id.desc())
        .all()
    )
    for existing in active_matches:
        same_host = (
            existing.rule_snapshot.get("nas_ssh_host") == settings.nas_ssh_host
            and existing.rule_snapshot.get("nas_ssh_port") == settings.nas_ssh_port
        )
        if not same_host:
            continue
        same_version = (
            identity is None
            or existing.file_identity is None
            or identity[:4] == existing.file_identity[:4]
        )
        if existing.status in ("running", "verify_pending", "finish_confirmed", "move_pending"):
            if same_version:
                return existing, False
            # Path replaced with a new version while previous version is finishing -> allow new job.
            continue
        # Coalesce into existing queued / waiting_evidence / retrying job.
        old_rank = _EVIDENCE_RANK.get(existing.evidence or "", -1)
        new_rank = _EVIDENCE_RANK.get(evidence, -1)
        if new_rank > old_rank:
            existing.evidence = evidence
        if not same_version and identity is not None:
            existing.file_identity = identity
            receipt = dict(existing.receipt or {})
            receipt.pop("sha1", None)
            receipt.pop("sha1_identity", None)
            existing.receipt = receipt
            new_key = _file_dedupe_key(settings, source_path, identity)
            if new_key != existing.dedupe_key:
                conflict = db.query(RssCd2SourceJob).filter_by(dedupe_key=new_key).first()
                if conflict is None:
                    existing.dedupe_key = new_key
        if existing.status == "waiting_evidence" and _is_evidence_ready(existing.evidence, settings.source_completed_only):
            existing.status = "queued"
            existing.first_seen_at = ts
            existing.next_run_at = desired_run_at
        elif existing.status == "queued":
            max_due = existing.first_seen_at + timedelta(seconds=_MAX_COALESCE_WAIT_SECONDS)
            existing.next_run_at = min(desired_run_at, max_due)
        if batch_id and not existing.batch_id:
            existing.batch_id = batch_id
        existing.updated_at = ts
        db.flush()
        return existing, False

    dedupe_key = _file_dedupe_key(settings, source_path, identity)
    prior = db.query(RssCd2SourceJob).filter_by(dedupe_key=dedupe_key).first()
    if prior is not None:
        if manual and prior.status in ("retained", "failed", "paused_config_changed"):
            prior.dedupe_key = f"retired-{prior.id}-{uuid4().hex[:8]}"
            db.flush()
        else:
            return prior, False

    job = RssCd2SourceJob(
        dedupe_key=dedupe_key,
        kind="file",
        rule_id=settings.rule_id,
        config_version=config_version,
        rule_snapshot=snapshot,
        source_path=source_path,
        file_identity=identity,
        evidence=evidence,
        status=target_status,
        phase="queued",
        next_run_at=desired_run_at,
        first_seen_at=ts,
        attempts=0,
        receipt={"batch_id": batch_id} if batch_id else {},
        batch_id=batch_id,
        created_at=ts,
        updated_at=ts,
    )
    try:
        with db.begin_nested():
            db.add(job)
            db.flush()
        return job, True
    except IntegrityError:
        winner = db.query(RssCd2SourceJob).filter_by(dedupe_key=dedupe_key).first()
        return winner, False


def enqueue_rule_scan(
    db: Session,
    settings: UploadSettings,
    *,
    reason: str,
    manual: bool = False,
    batch_id: str | None = None,
    now: datetime | None = None,
) -> tuple[RssCd2SourceJob, bool]:
    """Upsert a rule-level catch-up or manual source scan job."""
    ts = now or datetime.now()
    config_version, snapshot = rule_config_snapshot(settings)
    dedupe_key = _scan_dedupe_key(settings.rule_id, config_version)
    existing = db.query(RssCd2SourceJob).filter_by(dedupe_key=dedupe_key).first()
    if existing is not None:
        if existing.status in ("queued", "running", "retrying"):
            receipt = dict(existing.receipt or {})
            if existing.status == "running":
                receipt["rescan_requested"] = True
            if manual:
                receipt["manual"] = True
            existing.receipt = receipt
            existing.updated_at = ts
            db.flush()
            return existing, False
        # Rotate completed/failed scan key so a fresh scan can be queued.
        existing.dedupe_key = f"scan-done-{existing.id}-{uuid4().hex[:8]}"
        db.flush()

    resolved_batch = batch_id or uuid4().hex[:12]
    job = RssCd2SourceJob(
        dedupe_key=dedupe_key,
        kind="rule_scan",
        rule_id=settings.rule_id,
        config_version=config_version,
        rule_snapshot=snapshot,
        source_path=str(settings.source_root) if settings.source_root is not None else None,
        file_identity=None,
        evidence="manual" if manual else reason,
        status="queued",
        phase="scan",
        next_run_at=ts,
        first_seen_at=ts,
        attempts=0,
        receipt={"reason": reason, "manual": manual, "rescan_requested": False, "batch_id": resolved_batch},
        batch_id=resolved_batch,
        created_at=ts,
        updated_at=ts,
    )
    try:
        with db.begin_nested():
            db.add(job)
            db.flush()
        return job, True
    except IntegrityError:
        winner = db.query(RssCd2SourceJob).filter_by(dedupe_key=dedupe_key).first()
        assert winner is not None
        return winner, False


def recover_interrupted_jobs(db: Session, now: datetime | None = None) -> int:
    """Restore jobs left in 'running' state after an abrupt process shutdown."""
    ts = now or datetime.now()
    interrupted = db.query(RssCd2SourceJob).filter(RssCd2SourceJob.status == "running").all()
    count = 0
    for job in interrupted:
        receipt = dict(job.receipt or {})
        if job.kind == "rule_scan":
            job.status = "queued"
            job.phase = "scan"
            job.next_run_at = ts
        elif receipt.get("finish_confirmed"):
            job.status = "finish_confirmed"
            job.phase = "delete"
            job.next_run_at = ts
        elif receipt.get("move_pending"):
            job.status = "move_pending"
            job.phase = "move"
            job.next_run_at = ts
        elif receipt.get("probe_started") or receipt.get("upload_id"):
            job.status = "verify_pending"
            job.phase = "verify"
            job.next_run_at = ts
        else:
            job.status = "queued"
            job.phase = "queued"
            job.next_run_at = ts
        job.updated_at = ts
        count += 1
    if count:
        db.commit()
    return count


def get_queue_summary(db: Session, now: datetime | None = None) -> dict[str, Any]:
    ts = now or datetime.now()
    counts: dict[str, int] = {
        "queued": 0,
        "running": 0,
        "retrying": 0,
        "waiting_evidence": 0,
        "verify_pending": 0,
        "finish_confirmed": 0,
        "move_pending": 0,
        "paused_config_changed": 0,
    }
    rows = (
        db.query(RssCd2SourceJob.status)
        .filter(RssCd2SourceJob.status.in_(tuple(counts.keys())))
        .all()
    )
    for (status,) in rows:
        if status in counts:
            counts[status] += 1
    account_key = get_cd2_account_key()
    cooldown = db.get(RssCd2Cooldown, account_key)
    cooldown_until = (
        cooldown.cooldown_until.isoformat(timespec="seconds")
        if cooldown is not None and cooldown.cooldown_until > ts
        else None
    )
    return {
        "counts": counts,
        "active_total": counts["queued"] + counts["running"] + counts["retrying"] + counts["verify_pending"] + counts["finish_confirmed"] + counts["move_pending"],
        "cooldown_until": cooldown_until,
    }


def _get_shared_cooldown(db: Session, account_key: str, now: datetime) -> datetime | None:
    row = db.get(RssCd2Cooldown, account_key)
    if row is not None and row.cooldown_until > now:
        return row.cooldown_until
    return None


def _set_shared_cooldown(db: Session, account_key: str, until: datetime, reason: str, now: datetime) -> None:
    row = db.get(RssCd2Cooldown, account_key)
    if row is None:
        db.add(RssCd2Cooldown(account_key=account_key, cooldown_until=until, reason=reason[:500], updated_at=now))
    else:
        if until > row.cooldown_until:
            row.cooldown_until = until
        row.reason = reason[:500]
        row.updated_at = now


class SourceJobProcessor:
    """Single event-driven background worker draining ``rss_cd2_source_jobs``."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Session],
        load_rules: Callable[[], list[UploadSettings]],
        upload_lock: threading.Lock | None = None,
        cd2_client_factory: Callable[[], CD2Client] = CD2Client,
        clock: Callable[[], datetime] = datetime.now,
        sleep_fn: Callable[[float], None] = time.sleep,
        stability_delay: float = _DEFAULT_STABILITY_DELAY,
        debounce_seconds: float = _DEFAULT_DEBOUNCE_SECONDS,
        qb_inspector: Callable[[list[UploadSettings]], dict[str, Any]] = _default_qb_inspector,
    ) -> None:
        self._session_factory = session_factory
        self._load_rules = load_rules
        self._upload_lock = upload_lock or threading.Lock()
        self._cd2_client_factory = cd2_client_factory
        self._clock = clock
        self._sleep = sleep_fn
        self._stability_delay = stability_delay
        self._debounce_seconds = debounce_seconds
        self._qb_inspector = qb_inspector
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self.recover_on_startup()
            self._thread = threading.Thread(target=self._loop, name="cd2-source-job-processor", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=5.0)

    def wake(self) -> None:
        self._wake.set()

    def recover_on_startup(self) -> int:
        with self._session_factory() as db:
            count = recover_interrupted_jobs(db, now=self._clock())
            if count:
                logger.info("[CD2SourceJobs] 启动恢复中断任务 %d 条", count)
                self.wake()
            return count

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                processed = self.run_once()
            except Exception:
                logger.exception("[CD2SourceJobs] 处理器主循环异常")
                self._wake.wait(timeout=5.0)
                self._wake.clear()
                continue
            if processed:
                continue
            wait_seconds = self._seconds_until_next_due()
            if wait_seconds is None:
                self._wake.wait()
            else:
                self._wake.wait(timeout=max(0.05, wait_seconds))
            self._wake.clear()

    def _seconds_until_next_due(self) -> float | None:
        now = self._clock()
        with self._session_factory() as db:
            nxt = (
                db.query(RssCd2SourceJob.next_run_at)
                .filter(RssCd2SourceJob.status.in_(_CLAIMABLE_STATUSES))
                .order_by(asc(RssCd2SourceJob.next_run_at))
                .first()
            )
            if nxt is None or nxt[0] is None:
                return None
            return max(0.0, (nxt[0] - now).total_seconds())

    def _claim_next(self) -> dict[str, Any] | None:
        now = self._clock()
        with self._session_factory() as db:
            job = (
                db.query(RssCd2SourceJob)
                .filter(
                    RssCd2SourceJob.status.in_(_CLAIMABLE_STATUSES),
                    RssCd2SourceJob.next_run_at <= now,
                )
                .order_by(asc(RssCd2SourceJob.next_run_at), asc(RssCd2SourceJob.id))
                .first()
            )
            if job is None:
                return None
            prior_status = job.status
            job.status = "running"
            job.attempts = (job.attempts or 0) + 1
            job.updated_at = now
            db.commit()
            return {
                "id": job.id,
                "kind": job.kind,
                "prior_status": prior_status,
                "rule_id": job.rule_id,
                "config_version": job.config_version,
                "rule_snapshot": deepcopy(job.rule_snapshot),
                "source_path": job.source_path,
                "file_identity": deepcopy(job.file_identity),
                "evidence": job.evidence,
                "attempts": job.attempts,
                "receipt": deepcopy(job.receipt or {}),
                "batch_id": job.batch_id,
            }

    def run_once(self) -> bool:
        """Claim and execute at most one due job. Returns True if a job was claimed."""
        claimed = self._claim_next()
        if claimed is None:
            return False
        if claimed["kind"] == "rule_scan":
            self._execute_rule_scan(claimed)
        else:
            self._execute_file_job(claimed)
        return True

    def _revalidate_rule(self, claimed: dict[str, Any], *, require_retry_match: bool = False) -> tuple[UploadSettings | None, list[UploadSettings]]:
        rules = self._load_rules()
        snap = claimed["rule_snapshot"]
        current = next((r for r in rules if r.rule_id == claimed["rule_id"]), None)
        mismatch_reason = None
        if current is None:
            mismatch_reason = "规则已禁用或删除，暂停旧任务并保留源文件。"
        elif (
            current.nas_ssh_host != snap.get("nas_ssh_host", "")
            or current.nas_ssh_port != snap.get("nas_ssh_port")
            or (str(current.source_root) if current.source_root else "") != snap.get("source_root", "")
            or current.target_dir != snap.get("target_dir", "")
        ):
            mismatch_reason = "规则 SSH 端点、源目录或目标目录已变更，暂停旧任务并保留源文件。"
        elif require_retry_match and (str(current.scan_root) if current.scan_root else "") != snap.get("scan_root", ""):
            mismatch_reason = "规则定时重试目录已变更，暂停旧移动任务并保留源文件。"

        if mismatch_reason is not None:
            now = self._clock()
            with self._session_factory() as db:
                job = db.get(RssCd2SourceJob, claimed["id"])
                if job is not None:
                    job.status = "paused_config_changed"
                    job.last_error = mismatch_reason
                    job.updated_at = now
                    record_upload_log(
                        db, origin="source", phase="job", status="failed",
                        detail=_log_detail(claimed["batch_id"], claimed["rule_id"], mismatch_reason),
                        source_path=claimed["source_path"],
                        target_path=snap.get("target_dir"),
                    )
                    db.commit()
            return None, rules
        return current, rules

    def _update_job(
        self,
        job_id: int,
        *,
        status: str | None = None,
        phase: str | None = None,
        next_run_at: datetime | None = None,
        last_error: str | None = None,
        receipt: dict[str, Any] | None = None,
        file_identity: list[int] | None = None,
        rotate_dedupe: bool = False,
        log: dict[str, Any] | None = None,
    ) -> None:
        now = self._clock()
        with self._session_factory() as db:
            job = db.get(RssCd2SourceJob, job_id)
            if job is not None:
                if status is not None:
                    job.status = status
                if phase is not None:
                    job.phase = phase
                if next_run_at is not None:
                    job.next_run_at = next_run_at
                if last_error is not None:
                    job.last_error = last_error[:1000]
                if receipt is not None:
                    job.receipt = deepcopy(receipt)
                if file_identity is not None:
                    job.file_identity = deepcopy(file_identity)
                if rotate_dedupe:
                    job.dedupe_key = f"scan-done-{job.id}-{uuid4().hex[:8]}"
                job.updated_at = now
            if log is not None:
                record_upload_log(db, **log)
            db.commit()

    def _execute_rule_scan(self, claimed: dict[str, Any]) -> None:
        settings, rules = self._revalidate_rule(claimed)
        if settings is None or settings.source_root is None:
            return
        receipt = dict(claimed["receipt"])
        manual = bool(receipt.get("manual"))
        reason = str(receipt.get("reason") or ("manual" if manual else "resync"))
        batch_id = claimed["batch_id"]
        excluded = _exclude_roots_for_rule(settings, rules)
        try:
            listed = _file_operation(
                settings,
                "list",
                settings.source_root,
                exclude_roots=excluded,
                suffixes=sorted(VIDEO_SUFFIXES),
            )["files"]
        except (OSError, ValueError, RuntimeError) as exc:
            detail = upload_error_detail(exc)
            now = self._clock()
            if _is_transient_error(exc, detail):
                retry_at = now + timedelta(seconds=_backoff_seconds(claimed["attempts"]))
                self._update_job(
                    claimed["id"], status="retrying", phase="scan", next_run_at=retry_at, last_error=detail,
                    log={
                        "origin": "source", "phase": "scan", "status": "retry",
                        "detail": _log_detail(batch_id, settings.rule_id, f"源目录补扫暂缓重试：{detail}"),
                        "source_path": str(settings.source_root), "target_path": settings.target_dir,
                    },
                )
            else:
                self._update_job(
                    claimed["id"], status="failed", phase="scan", last_error=detail, rotate_dedupe=True,
                    log={
                        "origin": "source", "phase": "scan", "status": "failed",
                        "detail": _log_detail(batch_id, settings.rule_id, f"源目录扫描失败：{detail}"),
                        "source_path": str(settings.source_root), "target_path": settings.target_dir,
                    },
                )
            return

        now = self._clock()
        enqueued = 0
        held_without_evidence = 0
        with self._session_factory() as db:
            reserved = _reserved_rss_paths(db, settings.rule_id)
            for entry in listed:
                path = entry["path"]
                if path in reserved:
                    continue
                if not settings.source_completed_only:
                    held_without_evidence += 1
                    continue
                job, created = enqueue_file_candidate(
                    db,
                    settings,
                    rules,
                    path,
                    "manual" if manual else "enumerated",
                    identity=entry.get("identity"),
                    batch_id=batch_id,
                    manual=manual,
                    now=now,
                    debounce_seconds=0.0 if manual else self._debounce_seconds,
                )
                if job is not None and created:
                    enqueued += 1

            # Check if a concurrent rescan request arrived while this scan was running.
            scan_job = db.get(RssCd2SourceJob, claimed["id"])
            if scan_job is not None:
                live_receipt = dict(scan_job.receipt or {})
                if live_receipt.get("rescan_requested"):
                    live_receipt["rescan_requested"] = False
                    scan_job.receipt = live_receipt
                    scan_job.status = "queued"
                    scan_job.phase = "scan"
                    scan_job.next_run_at = now
                else:
                    scan_job.status = "completed"
                    scan_job.phase = "done"
                    scan_job.dedupe_key = f"scan-done-{scan_job.id}-{uuid4().hex[:8]}"
                scan_job.updated_at = now

            if held_without_evidence > 0:
                record_upload_log(
                    db,
                    origin="source",
                    phase="scan",
                    status="miss",
                    source_path=str(settings.source_root),
                    target_path=settings.target_dir,
                    detail=_log_detail(
                        batch_id,
                        settings.rule_id,
                        f"混合目录（未声明仅存放已完成文件）扫描（{reason}）：发现 {held_without_evidence} 个缺少完成证据的文件，已保留原处。",
                    ),
                )
            db.commit()

        if enqueued > 0:
            self.wake()

    def _execute_file_job(self, claimed: dict[str, Any]) -> None:
        prior_status = claimed["prior_status"]
        if prior_status == "finish_confirmed":
            settings, _ = self._revalidate_rule(claimed)
            if settings is not None:
                with self._upload_lock:
                    self._finish_delete(claimed, settings)
            return

        if prior_status == "move_pending":
            settings, _ = self._revalidate_rule(claimed, require_retry_match=True)
            if settings is not None:
                with self._upload_lock:
                    self._finish_move(claimed, settings)
            return

        if prior_status == "verify_pending":
            settings, _ = self._revalidate_rule(claimed)
            if settings is not None:
                with self._upload_lock:
                    self._verify_pending(claimed, settings)
            return

        settings, rules = self._revalidate_rule(claimed)
        if settings is None or settings.source_root is None or not claimed["source_path"]:
            return

        source_path = claimed["source_path"]
        batch_id = claimed["batch_id"]
        if not _is_evidence_ready(claimed["evidence"], settings.source_completed_only):
            self._update_job(claimed["id"], status="waiting_evidence", phase="queued")
            return

        # 1) Check RSS/qB reservation before any NAS/CD2 operation.
        with self._session_factory() as db:
            reserved = _reserved_rss_paths(db, settings.rule_id)
        if source_path in reserved:
            self._update_job(
                claimed["id"],
                status="retained",
                phase="done",
                last_error="路径已由 RSS qB 完成清单预留，跳过源目录重复处理。",
            )
            return

        qb_info = self._qb_inspector(rules)
        if source_path in (qb_info.get("incomplete_paths") or set()):
            self._update_job(
                claimed["id"],
                status="waiting_evidence",
                phase="queued",
                last_error="文件仍属于 qB 任务，保留源路径并等待 qB 清单接管。",
            )
            return
        if not qb_info.get("available", True):
            retry_at = self._clock() + timedelta(seconds=_backoff_seconds(claimed["attempts"]))
            self._update_job(
                claimed["id"],
                status="retrying",
                phase="stat",
                next_run_at=retry_at,
                last_error="qB 暂不可访问，无法确认混合目录归属，暂缓处理并保留源文件。",
                log={
                    "origin": "source", "phase": "job", "status": "retry",
                    "detail": _log_detail(batch_id, settings.rule_id, "qB 暂不可访问，无法确认混合目录文件归属，暂缓处理。"),
                    "source_path": source_path, "target_path": settings.target_dir,
                },
            )
            return

        # 2) Two-stat stability verification on the single candidate file (no dir walk).
        source = Path(source_path)
        try:
            stat1 = _file_operation(settings, "stat", source)
            if not stat1.get("exists"):
                self._update_job(claimed["id"], status="completed", phase="done")
                return
            id1 = stat1["identity"]
            if self._stability_delay > 0:
                self._sleep(self._stability_delay)
            stat2 = _file_operation(settings, "stat", source)
            if not stat2.get("exists"):
                self._update_job(claimed["id"], status="completed", phase="done")
                return
            id2 = stat2["identity"]
        except (OSError, ValueError, RuntimeError) as exc:
            self._handle_nas_or_rule_error(claimed, settings, exc, phase="stat")
            return

        if id1 != id2 or id2[2] <= 0:
            receipt = dict(claimed["receipt"])
            receipt.pop("sha1", None)
            receipt.pop("sha1_identity", None)
            retry_at = self._clock() + timedelta(seconds=max(self._stability_delay, 5.0))
            self._update_job(
                claimed["id"],
                status="retrying",
                phase="stat",
                next_run_at=retry_at,
                file_identity=id2,
                receipt=receipt,
                last_error="两次 stat 期间文件仍在变化，已延后检查并丢弃旧哈希。",
            )
            return

        identity = id2
        size = identity[2]

        # 3) Check shared CD2 account cooldown BEFORE taking upload lock or computing SHA-1 unnecessarily.
        with self._upload_lock:
            now = self._clock()
            account_key = get_cd2_account_key()
            with self._session_factory() as db:
                cd_until = _get_shared_cooldown(db, account_key, now)
            if cd_until is not None:
                self._update_job(
                    claimed["id"],
                    status="retrying",
                    phase="queued",
                    next_run_at=cd_until,
                    file_identity=identity,
                    last_error="CD2 账号处于共享冷却期，等待冷却结束后恢复。",
                )
                return

            # 4) Compute SHA-1 on NAS (or reuse cached SHA-1 when identity still matches).
            receipt = dict(claimed["receipt"])
            sha1 = receipt.get("sha1") if receipt.get("sha1_identity") == identity else None
            if not sha1:
                try:
                    digest = _file_operation(settings, "digest", source)
                except (OSError, ValueError, RuntimeError) as exc:
                    self._handle_nas_or_rule_error(claimed, settings, exc, phase="upload")
                    return
                if digest["identity"] != identity:
                    receipt.pop("sha1", None)
                    receipt.pop("sha1_identity", None)
                    retry_at = self._clock() + timedelta(seconds=max(self._stability_delay, 5.0))
                    self._update_job(
                        claimed["id"],
                        status="retrying",
                        phase="hash",
                        next_run_at=retry_at,
                        file_identity=digest["identity"],
                        receipt=receipt,
                        last_error="计算 SHA-1 期间文件发生变化，已丢弃旧哈希并延后检查。",
                    )
                    return
                sha1 = digest["sha1"]

            target_path = str(PurePosixPath(settings.target_dir) / source.name)
            receipt.update({
                "sha1": sha1,
                "sha1_identity": identity,
                "identity": identity,
                "size": size,
                "target_path": target_path,
                "probe_started": True,
                "precheck_existed": False,
            })
            self._update_job(
                claimed["id"],
                phase="probe",
                file_identity=identity,
                receipt=receipt,
            )

            # 5) Run CD2 rapid-upload probe with bounded verification reads and early upload_id persistence.
            def read_range(offset: int, length: int) -> bytes:
                result = _file_operation(settings, "range", source, identity=identity, offset=offset, length=length)
                return base64.b64decode(result["data"], validate=True)

            def on_upload_started(upload_id: str, destination: str) -> None:
                receipt["upload_id"] = upload_id
                receipt["target_path"] = destination
                self._update_job(claimed["id"], phase="probe", receipt=receipt)

            try:
                with self._cd2_client_factory() as client:
                    account_key = get_cd2_account_key(client)
                    now = self._clock()
                    with self._session_factory() as db:
                        cd_until = _get_shared_cooldown(db, account_key, now)
                    if cd_until is not None:
                        receipt.pop("probe_started", None)
                        self._update_job(
                            claimed["id"],
                            status="retrying",
                            phase="queued",
                            next_run_at=cd_until,
                            receipt=receipt,
                            last_error="CD2 账号处于共享冷却期，等待冷却结束后恢复。",
                        )
                        return
                    probe_result = client.probe_rapid_upload_detailed(
                        source.name,
                        size,
                        sha1,
                        settings.target_dir,
                        read_range=read_range,
                        keep_name=True,
                        check_destination=False,
                        on_upload_started=on_upload_started,
                    )
            except (OSError, ValueError, RuntimeError, grpc.RpcError) as exc:
                detail = upload_error_detail(exc)
                if receipt.get("upload_id"):
                    self._mark_verify_pending(claimed, settings, receipt, detail)
                else:
                    self._handle_probe_failure(claimed, settings, receipt, exc, detail, account_key)
                return

            self._handle_probe_result(claimed, settings, receipt, probe_result, account_key)

    def _handle_nas_or_rule_error(self, claimed: dict[str, Any], settings: UploadSettings, exc: Exception, *, phase: str) -> None:
        detail = upload_error_detail(exc)
        now = self._clock()
        if _is_transient_error(exc, detail):
            retry_at = now + timedelta(seconds=_backoff_seconds(claimed["attempts"]))
            self._update_job(
                claimed["id"], status="retrying", phase=phase, next_run_at=retry_at, last_error=detail,
                log={
                    "origin": "source", "phase": phase, "status": "retry",
                    "detail": _log_detail(claimed["batch_id"], settings.rule_id, detail),
                    "source_path": claimed["source_path"], "target_path": settings.target_dir,
                },
            )
        else:
            self._update_job(
                claimed["id"], status="failed", phase=phase, last_error=detail,
                log={
                    "origin": "source", "phase": phase, "status": "failed",
                    "detail": _log_detail(claimed["batch_id"], settings.rule_id, detail),
                    "source_path": claimed["source_path"], "target_path": settings.target_dir,
                },
            )

    def _handle_probe_failure(
        self,
        claimed: dict[str, Any],
        settings: UploadSettings,
        receipt: dict[str, Any],
        exc: Exception | None,
        detail: str,
        account_key: str,
    ) -> None:
        now = self._clock()
        receipt.pop("probe_started", None)
        if _is_rate_limit(detail):
            cooldown_until = now + timedelta(seconds=_backoff_seconds(claimed["attempts"]))
            with self._session_factory() as db:
                _set_shared_cooldown(db, account_key, cooldown_until, detail, now)
                job = db.get(RssCd2SourceJob, claimed["id"])
                if job is not None:
                    job.status = "retrying"
                    job.phase = "upload"
                    job.next_run_at = cooldown_until
                    job.last_error = detail[:1000]
                    job.receipt = deepcopy(receipt)
                    job.updated_at = now
                record_upload_log(
                    db, origin="source", phase="upload", status="retry",
                    detail=_log_detail(claimed["batch_id"], settings.rule_id, f"触发限流共享冷却：{detail}"),
                    source_path=claimed["source_path"],
                    target_path=receipt.get("target_path") or settings.target_dir,
                )
                db.commit()
        elif _is_transient_error(exc, detail):
            retry_at = now + timedelta(seconds=_backoff_seconds(claimed["attempts"]))
            self._update_job(
                claimed["id"], status="retrying", phase="upload", next_run_at=retry_at,
                last_error=detail, receipt=receipt,
                log={
                    "origin": "source", "phase": "upload", "status": "retry",
                    "detail": _log_detail(claimed["batch_id"], settings.rule_id, detail),
                    "source_path": claimed["source_path"],
                    "target_path": receipt.get("target_path") or settings.target_dir,
                },
            )
        else:
            self._update_job(
                claimed["id"], status="failed", phase="upload", last_error=detail, receipt=receipt,
                log={
                    "origin": "source", "phase": "upload", "status": "failed",
                    "detail": _log_detail(claimed["batch_id"], settings.rule_id, detail),
                    "source_path": claimed["source_path"],
                    "target_path": receipt.get("target_path") or settings.target_dir,
                },
            )

    def _mark_verify_pending(
        self,
        claimed: dict[str, Any],
        settings: UploadSettings,
        receipt: dict[str, Any],
        detail: str,
    ) -> None:
        now = self._clock()
        self._update_job(
            claimed["id"],
            status="verify_pending",
            phase="verify",
            next_run_at=now + timedelta(seconds=5.0),
            last_error=detail,
            receipt=receipt,
            log={
                "origin": "source", "phase": "upload", "status": "retry",
                "detail": _log_detail(claimed["batch_id"], settings.rule_id, f"CD2 结果不明，转入待核对：{detail}"),
                "source_path": claimed["source_path"],
                "target_path": receipt.get("target_path") or settings.target_dir,
            },
        )

    def _handle_probe_result(
        self,
        claimed: dict[str, Any],
        settings: UploadSettings,
        receipt: dict[str, Any],
        result: RapidProbeResult,
        account_key: str,
    ) -> None:
        if result.upload_id:
            receipt["upload_id"] = result.upload_id
        if result.destination:
            receipt["target_path"] = result.destination

        if result.outcome == "finish_confirmed":
            receipt["finish_confirmed"] = True
            receipt["delete_token"] = receipt.get("delete_token") or uuid4().hex
            self._update_job(
                claimed["id"],
                status="finish_confirmed",
                phase="delete",
                receipt=receipt,
            )
            claimed["receipt"] = deepcopy(receipt)
            self._finish_delete(claimed, settings)
            return

        if result.outcome == "confirmed_miss":
            receipt.pop("probe_started", None)
            if _has_separate_retry_dir(settings):
                receipt["move_pending"] = True
                receipt["move_token"] = receipt.get("move_token") or uuid4().hex
                receipt["retry_root"] = str(settings.scan_root)
                self._update_job(
                    claimed["id"],
                    status="move_pending",
                    phase="move",
                    receipt=receipt,
                )
                claimed["receipt"] = deepcopy(receipt)
                self._finish_move(claimed, settings)
            else:
                self._update_job(
                    claimed["id"],
                    status="retained",
                    phase="done",
                    receipt=receipt,
                    log={
                        "origin": "source", "phase": "upload", "status": "miss",
                        "detail": _log_detail(claimed["batch_id"], settings.rule_id, "明确未命中秒传且未配置独立重试目录，已保留源文件。"),
                        "source_path": claimed["source_path"],
                        "target_path": receipt.get("target_path") or settings.target_dir,
                    },
                )
            return

        if result.outcome == "precheck_exists":
            receipt["precheck_existed"] = True
            receipt.pop("probe_started", None)
            detail = result.error or "CD2 目标目录已存在同名文件，已保留源文件。"
            self._update_job(
                claimed["id"],
                status="failed",
                phase="upload",
                last_error=detail,
                receipt=receipt,
                log={
                    "origin": "source", "phase": "upload", "status": "failed",
                    "detail": _log_detail(claimed["batch_id"], settings.rule_id, detail),
                    "source_path": claimed["source_path"],
                    "target_path": receipt.get("target_path") or settings.target_dir,
                },
            )
            return

        if result.outcome in ("cancel_unconfirmed", "uncertain"):
            detail = result.error or "CD2 未确认取消或完成状态"
            self._mark_verify_pending(claimed, settings, receipt, detail)
            return

        # server_failed
        detail = result.error or "CD2 上传失败"
        self._handle_probe_failure(claimed, settings, receipt, None, detail, account_key)

    def _finish_delete(self, claimed: dict[str, Any], settings: UploadSettings) -> None:
        receipt = dict(claimed["receipt"])
        identity = receipt.get("identity") or claimed["file_identity"]
        delete_token = receipt.get("delete_token") or uuid4().hex
        receipt["delete_token"] = delete_token
        source = Path(claimed["source_path"])
        try:
            res = _file_operation(
                settings,
                "delete",
                source,
                identity=identity,
                delete_token=delete_token,
            )
        except FileHostUnavailable as exc:
            detail = upload_error_detail(exc)
            retry_at = self._clock() + timedelta(seconds=_backoff_seconds(claimed["attempts"]))
            self._update_job(
                claimed["id"],
                status="finish_confirmed",
                phase="delete",
                next_run_at=retry_at,
                last_error=detail,
                receipt=receipt,
                log={
                    "origin": "source", "phase": "delete", "status": "retry",
                    "detail": _log_detail(claimed["batch_id"], settings.rule_id, f"删除源文件时 NAS 暂不可达，等待重试：{detail}"),
                    "source_path": claimed["source_path"],
                    "target_path": receipt.get("target_path") or settings.target_dir,
                },
            )
            return
        except (OSError, ValueError, RuntimeError) as exc:
            detail = upload_error_detail(exc)
            self._update_job(
                claimed["id"],
                status="retained",
                phase="delete",
                last_error=detail,
                receipt=receipt,
                log={
                    "origin": "source", "phase": "delete", "status": "failed",
                    "detail": _log_detail(claimed["batch_id"], settings.rule_id, f"源文件身份核验未通过，保留原件：{detail}"),
                    "source_path": claimed["source_path"],
                    "target_path": receipt.get("target_path") or settings.target_dir,
                },
            )
            return

        status_text = (
            "CD2 已确认完成，群晖源文件已直接删除。"
            if res.get("status") == "deleted"
            else "CD2 已确认完成，群晖源文件已不在原路径。"
        )
        self._update_job(
            claimed["id"],
            status="completed",
            phase="done",
            receipt=receipt,
            log={
                "origin": "source", "phase": "delete", "status": "success",
                "detail": _log_detail(claimed["batch_id"], settings.rule_id, status_text),
                "source_path": claimed["source_path"],
                "target_path": receipt.get("target_path") or settings.target_dir,
            },
        )

    def _finish_move(self, claimed: dict[str, Any], settings: UploadSettings) -> None:
        receipt = dict(claimed["receipt"])
        identity = receipt.get("identity") or claimed["file_identity"]
        move_token = receipt.get("move_token") or uuid4().hex
        retry_root = receipt.get("retry_root") or (str(settings.scan_root) if settings.scan_root else "")
        receipt["move_token"] = move_token
        receipt["retry_root"] = retry_root
        source = Path(claimed["source_path"])
        try:
            moved = _file_operation(
                settings,
                "move_to_retry",
                source,
                identity=identity,
                retry_root=retry_root,
                move_token=move_token,
            )
        except FileHostUnavailable as exc:
            detail = upload_error_detail(exc)
            retry_at = self._clock() + timedelta(seconds=_backoff_seconds(claimed["attempts"]))
            self._update_job(
                claimed["id"],
                status="move_pending",
                phase="move",
                next_run_at=retry_at,
                last_error=detail,
                receipt=receipt,
                log={
                    "origin": "source", "phase": "upload", "status": "retry",
                    "detail": _log_detail(claimed["batch_id"], settings.rule_id, f"移入重试目录时 NAS 暂不可达，等待重试：{detail}"),
                    "source_path": claimed["source_path"],
                    "target_path": receipt.get("target_path") or settings.target_dir,
                },
            )
            return
        except (OSError, ValueError, RuntimeError) as exc:
            detail = upload_error_detail(exc)
            self._update_job(
                claimed["id"],
                status="failed",
                phase="move",
                last_error=detail,
                receipt=receipt,
                log={
                    "origin": "source", "phase": "upload", "status": "failed",
                    "detail": _log_detail(claimed["batch_id"], settings.rule_id, f"移入重试目录失败，已保留源文件：{detail}"),
                    "source_path": claimed["source_path"],
                    "target_path": receipt.get("target_path") or settings.target_dir,
                },
            )
            return

        receipt["retry_path"] = moved["path"]
        self._update_job(
            claimed["id"],
            status="completed",
            phase="done",
            receipt=receipt,
            log={
                "origin": "source", "phase": "upload", "status": "miss",
                "detail": _log_detail(claimed["batch_id"], settings.rule_id, f"明确未命中秒传，已移入定时重试目录：{moved['path']}"),
                "source_path": claimed["source_path"],
                "target_path": receipt.get("target_path") or settings.target_dir,
            },
        )

    def _verify_pending(self, claimed: dict[str, Any], settings: UploadSettings) -> None:
        receipt = dict(claimed["receipt"])
        target_path = receipt.get("target_path")
        sha1 = str(receipt.get("sha1") or "").lower()
        size = receipt.get("size")
        upload_id = receipt.get("upload_id")

        if receipt.get("precheck_existed") or not (target_path and sha1 and size and upload_id):
            detail = "缺少可核对的上传记录或目标预检已存在，保留本地源文件。"
            self._update_job(
                claimed["id"], status="retained", phase="verify", last_error=detail, receipt=receipt,
                log={
                    "origin": "source", "phase": "upload", "status": "failed",
                    "detail": _log_detail(claimed["batch_id"], settings.rule_id, detail),
                    "source_path": claimed["source_path"], "target_path": target_path or settings.target_dir,
                },
            )
            return

        dest = PurePosixPath(target_path)
        try:
            with self._cd2_client_factory() as client:
                files = client.get_sub_files(str(dest.parent), force_refresh=True)
        except (OSError, RuntimeError, grpc.RpcError) as exc:
            detail = upload_error_detail(exc)
            if _is_transient_error(exc, detail):
                retry_at = self._clock() + timedelta(seconds=_backoff_seconds(claimed["attempts"]))
                self._update_job(
                    claimed["id"], status="verify_pending", phase="verify", next_run_at=retry_at,
                    last_error=detail, receipt=receipt,
                    log={
                        "origin": "source", "phase": "upload", "status": "retry",
                        "detail": _log_detail(claimed["batch_id"], settings.rule_id, f"核对云端目录失败，暂缓重试：{detail}"),
                        "source_path": claimed["source_path"], "target_path": target_path,
                    },
                )
            else:
                self._update_job(
                    claimed["id"], status="retained", phase="verify", last_error=detail, receipt=receipt,
                    log={
                        "origin": "source", "phase": "upload", "status": "failed",
                        "detail": _log_detail(claimed["batch_id"], settings.rule_id, f"核对云端目录失败，保留本地源文件：{detail}"),
                        "source_path": claimed["source_path"], "target_path": target_path,
                    },
                )
            return

        exact_matches = [
            f for f in files
            if f.get("fileType") == "file" and f.get("name") == dest.name and f.get("size") == size
        ]
        if any(str(f.get("sha1") or "").lower() == sha1 for f in exact_matches):
            receipt["finish_confirmed"] = True
            receipt["delete_token"] = receipt.get("delete_token") or uuid4().hex
            self._update_job(
                claimed["id"], status="finish_confirmed", phase="delete", receipt=receipt,
            )
            claimed["receipt"] = deepcopy(receipt)
            self._finish_delete(claimed, settings)
            return

        if exact_matches:
            detail = "云端仅存在同名同大小文件但缺少或未匹配 SHA-1，已保留本地源文件。"
        else:
            detail = "结果不明且无法通过现有 RPC 确认旧会话已终止并排除生效，已保留本地源文件待人工核对。"
        self._update_job(
            claimed["id"], status="retained", phase="verify", last_error=detail, receipt=receipt,
            log={
                "origin": "source", "phase": "upload", "status": "failed",
                "detail": _log_detail(claimed["batch_id"], settings.rule_id, detail),
                "source_path": claimed["source_path"], "target_path": target_path,
            },
        )
