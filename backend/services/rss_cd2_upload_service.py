"""Rapidly upload completed RSS downloads and delete the NAS source after CD2 confirms."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import shlex
import subprocess
import time
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Callable
from uuid import uuid4

import grpc
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy.orm import Session

from models import RssCd2ScanReceipt, RssCd2UploadLog, RssItem
from services.cd2_service import CD2Client
from services.qb_service import get_torrent_files
from services import rss_cd2_nas_files
from services.rss_audit_service import sanitize_rss_audit_value

logger = logging.getLogger(__name__)
VIDEO_SUFFIXES = {".mkv", ".mp4", ".ts", ".m2ts", ".avi", ".mov", ".wmv", ".mpg", ".mpeg", ".webm", ".m4v", ".rmvb"}
PENDING = {"queued", "uploaded", "verified"}
DEFAULT_RULE_ID = "default"


@dataclass(frozen=True)
class UploadSettings:
    source_root: Path | None
    target_dir: str
    nas_ssh_host: str = ""
    nas_ssh_port: int | None = None
    scan_root: Path | None = None
    cron: CronTrigger | None = None
    rule_id: str = DEFAULT_RULE_ID
    scan_source: bool = False
    source_completed_only: bool = False


def rule_config_snapshot(settings: UploadSettings) -> tuple[str, dict]:
    snapshot = {
        "rule_id": settings.rule_id,
        "source_root": str(settings.source_root) if settings.source_root is not None else "",
        "scan_root": str(settings.scan_root) if settings.scan_root is not None else "",
        "target_dir": settings.target_dir,
        "nas_ssh_host": settings.nas_ssh_host,
        "nas_ssh_port": settings.nas_ssh_port,
        "scan_source": settings.scan_source,
        "source_completed_only": settings.source_completed_only,
    }
    digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    return digest, snapshot


class FileHostUnavailable(RuntimeError):
    pass


def get_upload_rules(cfg: dict) -> list[dict]:
    section = cfg.get("rss_cd2_upload") or {}
    return section["rules"] if "rules" in section else [{**section, "id": DEFAULT_RULE_ID}]


def get_upload_settings(cfg: dict) -> list[UploadSettings]:
    rules = get_upload_rules(cfg)
    ids = [rule.get("id", "") for rule in rules]
    if len(set(ids)) != len(ids) or any(not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", rule_id) for rule_id in ids):
        raise ValueError("秒传规则 ID 无效或重复。")
    settings = [_parse_rule(rule) for rule in rules if rule.get("enabled") is True]
    sources = [rule.source_root for rule in settings if rule.source_root is not None]
    scans = [(rule.nas_ssh_host, rule.nas_ssh_port, rule.scan_root) for rule in settings if rule.cron and rule.scan_root]
    if len(set(sources)) != len(sources):
        raise ValueError("多条已启用规则不能使用同一个 RSS 下载目录。")
    if len(set(scans)) != len(scans):
        raise ValueError("同一群晖上的定时扫描目录不能重复。")
    return settings


def _parse_rule(section: dict) -> UploadSettings:
    source_path = str(section.get("source_root") or "").strip()
    source = Path(source_path) if source_path else None
    target = PurePosixPath(str(section.get("target_dir") or "").strip())
    if source is not None and (source.anchor != "/" or source == Path("/") or ".." in source.parts):
        raise ValueError("RSS 下载目录必须是群晖上的绝对路径。")
    if target.anchor != "/" or len(target.parts) < 3 or ".." in target.parts:
        raise ValueError("115 目标目录须填写含网盘名称的 CD2 绝对路径。")

    host = str(section.get("nas_ssh_host") or "").strip()
    if host and (host.startswith("-") or not re.fullmatch(r"(?:[a-zA-Z0-9_.-]+@)?[a-zA-Z0-9_.:-]+", host)):
        raise ValueError("RSS CD2 needs an SSH alias or user@host for the Synology NAS.")
    raw_port = section.get("nas_ssh_port")
    port = None
    if raw_port not in ("", None):
        if not host or not str(raw_port).isascii() or not str(raw_port).isdecimal() or not 1 <= int(raw_port) <= 65535:
            raise ValueError("RSS CD2 needs a valid NAS SSH host and port.")
        port = int(raw_port)
    scan_path = str(section.get("scan_root") or "").strip()
    scan_root = Path(scan_path) if scan_path else None
    if scan_root is not None and (scan_root.anchor != "/" or scan_root == Path("/") or ".." in scan_root.parts):
        raise ValueError("定时扫描目录必须是群晖上的绝对路径。")
    cron_expression = str(section.get("cron_expression") or "").strip()
    try:
        cron = CronTrigger.from_crontab(cron_expression, timezone="Asia/Shanghai") if cron_expression else None
    except ValueError as exc:
        raise ValueError("定时检查需要有效的五段 Cron 表达式。") from exc
    if source is None and (scan_root is None or cron is None):
        raise ValueError("请填写 RSS 下载目录，或同时填写定时扫描目录与 Cron。")
    if not host:
        if source is not None:
            source = source.resolve()
        if scan_root is not None:
            scan_root = scan_root.resolve()
    scan_source = section.get("scan_source") is True
    source_completed_only = section.get("source_completed_only") is True
    if scan_source and source is None:
        raise ValueError("开启源目录实时监控需要填写源目录。")
    if scan_source and scan_root is not None and (
        cron is None or source.is_relative_to(scan_root) or scan_root.is_relative_to(source)
    ):
        raise ValueError("同时配置源目录监控与定时重试目录时，两个目录须互不重叠并填写有效的重试 Cron。")
    return UploadSettings(
        source, str(target), host, port, scan_root, cron, section["id"], scan_source, source_completed_only
    )


def match_upload_rule(rules: list[UploadSettings], save_path: str) -> UploadSettings | None:
    path = Path(save_path or ".")
    if not path.is_absolute() or ".." in path.parts:
        return None
    matches = [rule for rule in rules if rule.source_root is not None and path.is_relative_to(rule.source_root)]
    return max(matches, key=lambda rule: len(rule.source_root.parts), default=None)


def queue_completed_download(item: RssItem, config_id: str, torrent: dict, settings: UploadSettings) -> bool:
    """Capture the file list before qB removes the completed torrent record."""
    data = dict(item.raw_data or {})
    if (data.get("cd2_upload") or {}).get("qb_hash") == item.qb_hash:
        return True
    if str(torrent.get("state", "")).casefold() == "missingfiles":
        return True
    save_path = Path(torrent.get("save_path") or ".")
    if not save_path.is_absolute() or not save_path.is_relative_to(settings.source_root) or ".." in save_path.parts:
        return True

    downloaded = get_torrent_files(config_id, item.qb_hash)
    if not downloaded:
        logger.warning("RSS item %s: cannot capture qB file list yet", item.id)
        return False
    files = []
    for entry in downloaded:
        name = PurePosixPath(entry.get("name") or ".")
        if name.is_absolute() or ".." in name.parts or name.suffix.lower() not in VIDEO_SUFFIXES:
            continue
        if entry.get("progress") == 1 and isinstance(entry.get("size"), int) and entry["size"] > 0:
            files.append({"path": str(save_path / name), "size": entry["size"], "status": "queued"})
    if files:
        data["cd2_upload"] = {"status": "pending", "qb_hash": item.qb_hash, "rule_id": settings.rule_id, "files": files}
        item.raw_data = data
    return True


def _file_operation(settings: UploadSettings, operation: str, source: Path, **kwargs) -> dict:
    request = {"source_root": str(settings.source_root), "operation": operation, "path": str(source), **kwargs}
    if not settings.nas_ssh_host:
        try:
            return rss_cd2_nas_files.execute(request)
        except rss_cd2_nas_files.SourceRootUnavailable as exc:
            raise FileHostUnavailable(str(exc)) from exc

    command = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10",
               "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3"]
    if settings.nas_ssh_port is not None:
        command.extend(["-p", str(settings.nas_ssh_port)])
    program = Path(rss_cd2_nas_files.__file__).read_text(encoding="utf-8")
    command.extend(["--", settings.nas_ssh_host, "python3 -c " + shlex.quote(program)])
    try:
        completed = subprocess.run(
            command, input=json.dumps(request), capture_output=True, encoding="utf-8",
            timeout=1800 if operation == "digest" else 45,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise FileHostUnavailable(f"NAS SSH {operation} could not finish: {type(exc).__name__}") from exc
    if completed.returncode:
        detail = completed.stderr.strip()[:400]
        raise FileHostUnavailable(f"NAS SSH {operation} failed ({completed.returncode}): {detail}")
    try:
        response = json.loads(completed.stdout)
    except ValueError as exc:
        raise FileHostUnavailable("NAS SSH returned an invalid response.") from exc
    if not isinstance(response, dict):
        raise FileHostUnavailable("NAS SSH returned an invalid response.")
    if "unavailable" in response:
        raise FileHostUnavailable(response["unavailable"])
    if "error" in response:
        raise RuntimeError(response["error"])
    if not isinstance(response.get("result"), dict):
        raise FileHostUnavailable("NAS SSH returned an invalid response.")
    return response["result"]


def _save(db: Session, item: RssItem, job: dict) -> None:
    item.raw_data = {**(item.raw_data or {}), "cd2_upload": deepcopy(job)}
    db.commit()


def _resume_verified(entry: dict, settings: UploadSettings, client: CD2Client, save: Callable[[], None]) -> None:
    source = Path(entry["path"])
    receipt = {"identity": entry["identity"], "delete_token": entry.get("delete_token")}
    state = _file_operation(settings, "state", source, **receipt)["status"]
    if state == "absent":
        entry["status"] = "source_absent"
        return

    # Older verified entries may not contain a saved SHA-1 or deletion token.
    if not entry.get("sha1"):
        digest = _file_operation(settings, "digest", source)
        if digest["identity"][:len(entry["identity"])] != entry["identity"]:
            raise RuntimeError("RSS source changed after cloud verification.")
        entry.update(digest)
    path = PurePosixPath(entry["cloud_path"])
    try:
        if not any(f["name"] == path.name and f["size"] == entry["size"] and f.get("sha1") == entry["sha1"]
                   for f in client.get_sub_files(str(path.parent), force_refresh=True)):
            raise RuntimeError("The previously verified cloud file could not be rechecked.")
    except (grpc.RpcError, RuntimeError):
        if state == "staged":
            _file_operation(settings, "restore", source, **receipt)
        raise
    entry["delete_token"] = entry.get("delete_token") or uuid4().hex
    save()
    _delete_source(entry, settings)


def _delete_source(entry: dict, settings: UploadSettings) -> None:
    entry["status"] = _file_operation(
        settings, "delete", Path(entry["path"]), identity=entry["identity"], delete_token=entry["delete_token"],
    )["status"]


def _process_file(entry: dict, settings: UploadSettings, client: CD2Client, save: Callable[[], None]) -> None:
    source = Path(entry["path"])
    if entry["status"] in ("uploaded", "verified"):
        if entry.get("file_host", ["", None]) != [settings.nas_ssh_host, settings.nas_ssh_port]:
            raise ValueError("RSS file host changed after upload confirmation.")
        if entry["status"] == "verified":
            _resume_verified(entry, settings, client, save)
        else:
            _delete_source(entry, settings)
        return

    digest = _file_operation(settings, "digest", source)
    identity = digest["identity"]
    if identity[2] != entry["size"]:
        raise RuntimeError("NAS file size differs from the recorded size.")
    if entry.get("scan_identity") and identity != entry["scan_identity"]:
        raise RuntimeError("NAS file changed after the directory scan.")

    def read_range(offset: int, length: int) -> bytes:
        result = _file_operation(settings, "range", source, identity=identity, offset=offset, length=length)
        return base64.b64decode(result["data"], validate=True)

    cloud_path = client.probe_rapid_upload_from_hash(
        source.name, entry["size"], digest["sha1"], settings.target_dir,
        read_range=read_range, keep_name=True, check_destination=False,
    )
    if not cloud_path:
        if settings.scan_source and settings.scan_root is not None:
            try:
                moved = _file_operation(settings, "move_to_retry", source, identity=identity, retry_root=str(settings.scan_root))
            except (OSError, ValueError, RuntimeError) as exc:
                exc.add_note("move_to_retry")
                raise
            entry.update(status="moved_to_retry", retry_path=moved["path"])
            return
        entry["status"] = "retained"
        return
    entry.update(
        status="uploaded", identity=identity, sha1=digest["sha1"], cloud_path=cloud_path,
        file_host=[settings.nas_ssh_host, settings.nas_ssh_port], delete_token=uuid4().hex,
    )
    save()
    _delete_source(entry, settings)


def _retry_later(exc: Exception, detail: str | None) -> bool:
    return isinstance(exc, FileHostUnavailable) or bool(re.search(r"\b(?:405|429|770004)\b|访问上限", detail or ""))


def upload_error_detail(exc: Exception) -> str:
    if isinstance(exc, grpc.RpcError):
        return f"{exc.code()}: {exc.details() or 'CD2 未返回错误详情'}"
    return str(exc) or type(exc).__name__


def record_upload_log(
    db: Session, *, origin: str, phase: str, status: str, detail: str, rule_id: str = "",
    rss_item_id: int | None = None, source_path: str | None = None, target_path: str | None = None,
) -> RssCd2UploadLog:
    try:
        clean_detail = sanitize_rss_audit_value(detail)
    except ValueError:
        clean_detail = None
    record = RssCd2UploadLog(
        rule_id=rule_id or None, origin=origin, phase=phase, status=status, rss_item_id=rss_item_id, source_path=source_path,
        target_path=target_path, detail=clean_detail or "外部服务未返回可记录的错误详情",
    )
    db.add(record)
    log = logger.warning if status in {"failed", "retry"} else logger.info
    log("RSS CD2 | origin=%s phase=%s status=%s path=%s detail=%s", origin, phase, status, source_path, record.detail)
    return record


def _attempt_upload(
    db: Session, entry: dict, settings: UploadSettings, client: CD2Client, save: Callable[[], None],
    *, origin: str, rss_item_id: int | None = None,
) -> bool:
    try:
        _process_file(entry, settings, client, save)
    except (OSError, ValueError, RuntimeError, grpc.RpcError) as exc:
        detail = upload_error_detail(exc)
        status = "retry" if _retry_later(exc, detail) else "failed"
        if "move_to_retry" in getattr(exc, "__notes__", ()):
            detail = f"移入重试目录失败，需核实本地状态：{detail}"
        phase = "delete" if entry["status"] in {"verified", "uploaded"} else "upload"
    else:
        if entry["status"] == "moved_to_retry":
            status, phase = "miss", "upload"
            detail = f"秒传未命中，已移入定时重试目录：{entry['retry_path']}"
        elif entry["status"] == "retained":
            status, phase = "miss", "upload"
            detail = "CD2 请求的数据超出秒传校验范围，已取消上传并保留源文件。"
        else:
            status, phase = "success", "delete"
            detail = ("CD2 已确认完成，群晖源文件已删除。" if entry["status"] == "deleted"
                      else "CD2 已确认完成，群晖源文件已不在原路径。")

    path = entry["path"]
    record = record_upload_log(
        db, origin=origin, rule_id=settings.rule_id, phase=phase, status=status, detail=detail, rss_item_id=rss_item_id,
        source_path=path, target_path=entry.get("cloud_path") or str(PurePosixPath(settings.target_dir) / Path(path).name),
    )
    if status == "failed":
        entry.update(status="retained", error=record.detail[:500])
    return status != "retry"


def run_pending_uploads(db: Session, settings: UploadSettings | None, *, retry_retained: bool = False) -> bool:
    """Drain RSS uploads. Return false when the NAS or 115 needs a cooldown."""
    if settings is None or settings.source_root is None:
        return True

    def should_retry(entry: dict) -> bool:
        return retry_retained and entry["status"] == "retained" and not entry.get("error")

    statuses = ("pending", "finished") if retry_retained else ("pending",)
    items = db.query(RssItem).filter(
        RssItem.status == "CLEANED", RssItem.raw_data["cd2_upload"]["status"].as_string().in_(statuses),
    ).order_by(RssItem.id).all()
    items = [item for item in items if item.raw_data["cd2_upload"].get("rule_id", DEFAULT_RULE_ID) == settings.rule_id]
    if any(item.raw_data["cd2_upload"].get("retry_at", 0) > time.time() for item in items):
        return False
    jobs = []
    for item in items:
        job = item.raw_data["cd2_upload"]
        if job["status"] == "pending" or (job.get("qb_hash") == item.qb_hash and any(map(should_retry, job["files"]))):
            jobs.append((item, deepcopy(job)))
    if not jobs:
        return True
    with CD2Client() as client:
        for item, job in jobs:
            if job.get("qb_hash") != item.qb_hash:
                job["status"] = "finished"
                _save(db, item, job)
                continue
            eligible = [entry for entry in job["files"] if entry["status"] in PENDING or should_retry(entry)]
            job["status"] = "pending"
            for entry in eligible:
                if entry["status"] == "retained":
                    entry["status"] = "queued"
                ready = _attempt_upload(db, entry, settings, client, lambda: _save(db, item, job),
                                        origin="rss", rss_item_id=item.id)
                if not ready:
                    job["retry_at"] = time.time() + 120
                _save(db, item, job)
                if not ready:
                    return False
            job["status"] = "finished"
            _save(db, item, job)
    return True


def run_scheduled_scan(
    db: Session,
    settings: UploadSettings,
    rules: list[UploadSettings] | None = None,
    *,
    first_attempt: bool = False,
    manual: bool = False,
) -> bool:
    folder = settings.source_root if first_attempt else settings.scan_root
    if folder is None or (first_attempt and not settings.scan_source and not manual):
        return True
    move_on_miss = bool(
        first_attempt
        and settings.scan_root is not None
        and not folder.is_relative_to(settings.scan_root)
        and not settings.scan_root.is_relative_to(folder)
    )
    scan_settings = replace(settings, source_root=folder, scan_source=move_on_miss)
    origin = "source" if first_attempt else "scan"
    file_host = [settings.nas_ssh_host, settings.nas_ssh_port]
    receipts = db.query(RssCd2ScanReceipt).filter_by(source_root=str(folder)).all()
    pending = {receipt.entry["path"]: receipt for receipt in receipts
               if receipt.entry["file_host"] == file_host and receipt.entry.get("rule_id", DEFAULT_RULE_ID) == settings.rule_id}
    excluded = set()
    for rule in rules or [settings]:
        if [rule.nas_ssh_host, rule.nas_ssh_port] != file_host:
            continue
        if rule.source_root is not None and (not first_attempt or (
            rule.rule_id != settings.rule_id and rule.source_root.is_relative_to(folder)
        )):
            excluded.add(str(rule.source_root))
        if (rule.scan_root is not None and rule.scan_root.is_relative_to(folder)
                and (first_attempt or rule.rule_id != settings.rule_id and rule.cron)):
            excluded.add(str(rule.scan_root))
    try:
        files = _file_operation(scan_settings, "list", folder, exclude_roots=sorted(excluded),
                                suffixes=sorted(VIDEO_SUFFIXES))["files"]
    except (OSError, ValueError, RuntimeError) as exc:
        record_upload_log(db, origin=origin, rule_id=settings.rule_id, phase="scan", status="failed", detail=upload_error_detail(exc),
                          source_path=str(folder), target_path=settings.target_dir)
        db.commit()
        return True
    if first_attempt and files:
        manifests = db.query(RssItem.raw_data).filter(RssItem.raw_data["cd2_upload"]["status"].as_string() == "pending")
        reserved = set()
        for (data,) in manifests:
            job = data["cd2_upload"]
            if job.get("rule_id", DEFAULT_RULE_ID) == settings.rule_id:
                reserved.update(entry["path"] for entry in job["files"] if entry["status"] in PENDING)
        files = [entry for entry in files if entry["path"] not in reserved]
    if not pending and not files:
        return True

    def process(entry: dict, receipt: RssCd2ScanReceipt, client: CD2Client) -> bool:
        def save():
            receipt.entry = deepcopy(entry)
            db.add(receipt)
            db.commit()

        ready = _attempt_upload(db, entry, scan_settings, client, save, origin=origin)
        if ready and receipt.id is not None:
            db.delete(receipt)
        db.commit()
        return ready

    with CD2Client() as client:
        for receipt in pending.values():
            if not process(deepcopy(receipt.entry), receipt, client):
                return False
        for entry in files:
            if entry["path"] in pending:
                continue
            entry.update(status="queued", scan_identity=entry.pop("identity"), rule_id=settings.rule_id)
            if not process(entry, RssCd2ScanReceipt(source_root=str(folder)), client):
                return False
    return True
