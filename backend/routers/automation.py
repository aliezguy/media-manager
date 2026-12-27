"""Authenticated administration only. No arbitrary message or destination endpoint."""
import hmac
import os
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import case, func

from database import get_db
from models import TelegramDelivery as Delivery, VarietyBinding as Binding, VarietyJob as Job
from services import organize_jobs as organize
from services import danmu_service, emby_service, telegram_notify as tg, variety_worker as worker
from services.automation import (Settings, Telegram, Variety, delivery_lock, job_lock,
                                 now, read, secret)
from services.variety_export import mapped


def authorize(x_automation_key: str = Header("")):
    key = secret("AUTOMATION_ADMIN_KEY")
    if not key or not hmac.compare_digest(key.encode(), x_automation_key.encode()):
        raise HTTPException(403, "请配置并输入自动化管理密钥")


router = APIRouter(prefix="/automation", dependencies=[Depends(authorize)])


@router.get("")
def settings(db=Depends(get_db)):
    return dict(telegram=Telegram(**read(db, "telegram")), variety=Variety(**read(db, "variety")),
                schedule=read(db, "schedule"), rules=tg.rules(), token=bool(secret("TELEGRAM_BOT_TOKEN")),
                proxy_override=bool(secret("TELEGRAM_PROXY")), root=os.getenv("DANMU_EXPORT_ROOT", ""),
                append=worker.verified("MISAKA_EDITED_APPEND_URL"),
                refresh=worker.verified("MISAKA_SAFE_REFRESH_URL"))


@router.get("/sources")
def sources():
    result = {}
    try:
        result["libraries"] = {str(r["ItemId"]): r["Name"] for r in emby_service.variety_get(
            "Library/VirtualFolders") if r.get("ItemId")}
    except Exception:
        result["libraries"] = None
    try:
        result["providers"] = danmu_service.enabled_providers()
    except Exception:
        result["providers"] = None
    return result


@router.put("/telegram")
def save_telegram(config: Telegram, db=Depends(get_db)):
    if config.enabled and not config.chat:
        raise HTTPException(422, "请填写 Chat ID")
    with delivery_lock:
        tg.configure(db, config)
        db.commit()


@router.post("/test")
def send_test(db=Depends(get_db)):
    with delivery_lock:
        if not Telegram(**read(db, "telegram")).enabled or not secret("TELEGRAM_BOT_TOKEN"):
            raise HTTPException(409, "请先启用并配置机器人")
        if db.query(Delivery).filter(Delivery.event == "test", Delivery.created > now()-timedelta(minutes=1)).first():
            raise HTTPException(429, "每分钟限一次")
        tg.enqueue(db, "test", now().isoformat(), "Media Manager 测试通知")
        db.commit()


@router.post("/retry/{row_id}")
def retry(row_id: int, db=Depends(get_db)):
    with delivery_lock:
        row = db.get(Delivery, row_id)
        if not row or row.status != "failed" or row.generation != read(db, "recipient").get("generation"):
            raise HTTPException(409, "仅能重试当前收件人的失败通知")
        row.status, row.attempts, row.due = "pending", 0, now()
        db.commit()


@router.put("/variety")
def save_variety(config: Variety, db=Depends(get_db)):
    with job_lock:
        try:
            worker.configure(db, config)
        except Exception:
            raise HTTPException(409, "无法核实 Emby 服务器或时间计划")
        db.commit()


@router.post("/mapping")
def mapping(config: Variety, path: str):
    try:
        return [str(mapped(config, path, fmt)) for fmt in ("xml", "ass") if getattr(config, fmt)]
    except (ValueError, OSError):
        raise HTTPException(422, "路径无效、目录不存在或不在允许范围")


@router.post("/preview")
def preview(series: str = "", season: int | None = None, missing: bool = True, db=Depends(get_db)):
    config = Variety(**read(db, "variety"))
    if not config.enabled or not config.libraries:
        raise HTTPException(409, "请先启用并选择监控库")
    batch = worker.scan(db, config, "preview", series, season, missing)
    db.commit()
    return batch.identity


@router.get("/list")
def records(view: Literal["telegram", "episode", "scan", "preview", "group"], status: str = "",
            event: str = "", show: str = "", season: int | None = None, number: int | None = None,
            start: datetime | None = None, end: datetime | None = None, batch: str = "",
            season_key: str = "", page: int = Query(1, ge=1), db=Depends(get_db)):
    table = Delivery if view == "telegram" else Job
    query = db.query(table)
    if table is Job:
        query = query.filter_by(kind="episode" if view == "group" else view)
        for field, value in (("season", season), ("number", number), ("batch", batch), ("season_key", season_key)):
            if value is not None and value != "":
                query = query.filter_by(**{field: value})
        if show:
            query = query.filter(Job.show.contains(show, autoescape=True))
    elif event:
        query = query.filter_by(event=event)
    if status:
        query = query.filter_by(status=status)
    if start:
        query = query.filter(table.created >= start)
    if end:
        query = query.filter(table.created <= end)
    if view == "group":
        query = query.with_entities(Job.season_key, Job.show, Job.season, func.count().label("total"),
            func.sum(case((Job.status.in_(("success", "export_failed")), 1), else_=0)).label("matched"),
            func.sum(case((Job.status == "review", 1), else_=0)).label("review")).filter(
                Job.season_key.isnot(None)).group_by(Job.season_key, Job.show, Job.season).order_by(Job.show, Job.season)
    else:
        query = query.order_by(table.id.desc())
    rows = []
    for row in query.offset((page-1)*30).limit(30):
        if view == "group":
            entry = dict(row._mapping)
            binding = db.get(Binding, row.season_key)
            entry["binding"] = binding.data if binding else {}
        else:
            entry = {k: v for k, v in vars(row).items() if not k.startswith("_") and k not in ("business_key", "generation")}
            if table is Job and row.data.get("delivery"):
                delivery = db.get(Delivery, row.data["delivery"])
                entry["notification"] = delivery.status if delivery else None
            if view == "scan":
                children = db.query(Job).filter_by(batch=row.identity, kind="preview")
                entry["count"] = children.count()
                if row.data.get("missing"):
                    entry["count"] -= children.filter_by(status="existing").count()
                entry["count"] -= children.filter_by(status="ignored").count()
        rows.append(entry)
    return {"total": query.count(), "rows": rows}


class Action(Settings):
    action: Literal["retry", "ignore", "rematch", "select", "start", "cancel", "resume"]
    index: int = -1


@router.post("/job/{job_id}")
def action(job_id: int, body: Action, db=Depends(get_db)):
    with job_lock:
        row = db.get(Job, job_id)
        if not row:
            raise HTTPException(404)
        op = body.action
        if row.kind == "scan":
            if op == "retry" and row.status == "failed":
                row.status, row.due, row.attempts = "queued", now(), 0
            elif op == "cancel" and row.status not in ("done", "cancelled"):
                row.data = dict(row.data, previous=row.status)
                row.status, row.due = "cancelled", None
            elif op == "resume" and row.status == "cancelled":
                row.status = row.data["previous"]
                if row.status in ("queued", "missing"):
                    row.due = now()
            elif op == "start" and row.status == "ready":
                row.status = "running"
            else:
                raise HTTPException(409, "批次状态已变化")
        elif row.kind == "episode" and op in ("retry", "ignore", "rematch", "select"):
            if op == "ignore":
                if row.data.get("sent"):
                    raise HTTPException(409, "外部任务对账中")
                row.status, row.due = "ignored", None
            else:
                if op != "retry":
                    if row.data.get("sent"):
                        raise HTTPException(409, "请先对账")
                    info = {k: v for k, v in row.data.items() if k not in (
                        "selection", "choice", "match", "result", "meta", "task", "progress", "exports", "delivery")}
                    if op == "select":
                        candidates = info.get("candidates", [])
                        if not 0 <= body.index < len(candidates) or "episodeId" not in candidates[body.index]:
                            raise HTTPException(422)
                        info["choice"] = candidates[body.index]
                    row.data = info
                row.status, row.due, row.attempts, row.trigger = "queued", now(), 0, "manual"
                row.batch = None
        else:
            raise HTTPException(409)
        db.commit()


class Season(Settings):
    provider: str = ""
    mediaId: str = ""
    animeId: int | None = None
    paused: bool = False
    exclude: str | None = None


@router.put("/season/{key}")
def bind(key: str, body: Season, expected: int, db=Depends(get_db)):
    with job_lock:
        rows = db.query(Job).filter_by(season_key=key, kind="episode").all()
        if not rows or len(rows) != expected or any(row.data.get("sent") for row in rows):
            raise HTTPException(409, "范围已变更或任务对账中，请刷新")
        if bool(body.provider) != bool(body.mediaId):
            raise HTTPException(422, "请同时指定来源和节目 ID")
        db.merge(Binding(key=key, data=dict(body.model_dump(exclude_none=True), method="人工")))
        for row in rows:
            if row.status == "ignored":
                continue
            if body.paused:
                row.status, row.due = "paused", None
            else:
                row.data = {k: v for k, v in row.data.items() if k not in ("selection", "match", "result")}
                row.status, row.due, row.attempts = "queued", now(), 0
        db.commit()


@router.get("/organize")
def organize_list(status: str = "", page: int = Query(1, ge=1), db=Depends(get_db)):
    job = organize.Job
    query = db.query(job)
    counts = dict(db.query(job.status, func.count(job.id)).group_by(job.status).all())
    if status:
        query = query.filter_by(status=status)
    rows = query.order_by(job.updated.desc(), job.id.desc()).offset((page-1)*20).limit(20)
    return dict(settings=organize.options(db), clock=read(db, "organize_clock"), counts=counts,
                instances={c["id"]: c.get("name") or c["id"] for c in
                           organize.load_config().get("qb_configs", []) if c.get("id")},
                total=query.count(), rows=[dict(id=j.id, category=j.category, title=j.title,
                    status=j.status, active=bool(j.active), note=j.note, created=j.created, updated=j.updated, due=j.due,
                    attempts=j.attempts, rows=j.data["rows"], moves=j.data["moves"],
                    journal=j.journal, mode=j.data["mode"]) for j in rows])


@router.put("/organize")
def configure_organize(config: organize.Options, db=Depends(get_db)):
    if (config.cleanup or (config.qb_id and config.qb_root)) and (not organize.qb_config(config) or not config.qb_root.startswith("/")
                           or config.qb_root.strip("/") == "" or ".." in config.qb_root.split("/")):
        raise HTTPException(422, "清种需指定有效实例和对应已完结根目录的 qB 绝对路径")
    with organize.lock:
        organize.write(db, "organize", config.model_dump())
        organize.write(db, "organize_clock", {"scan": True, "full": True})
        db.commit()


@router.post("/organize/scan")
def organize_scan(db=Depends(get_db)):
    try:
        count, errors = organize.scan(db, full=True)
        return {"count": count, "errors": errors}
    except Exception:
        raise HTTPException(409, "无法扫描，请核对 CD2 根目录及连接")


@router.post("/organize/{job_id}/{operation}")
def organize_action(job_id: int, operation: Literal["execute", "partial", "rollback", "retry"], db=Depends(get_db)):
    with organize.lock:
        job = db.get(organize.Job, job_id)
        if not job:
            raise HTTPException(404, "方案不存在")
        try:
            if operation in ("execute", "partial"):
                organize.execute(db, job, skip_conflicts=operation == "partial")
            elif operation == "rollback":
                organize.rollback(db, job)
            elif job.status == "blocked" and job.journal and job.note.startswith("Emby"):
                job.attempts = 0
                organize.change(db, job, "checking", "重新核验 Emby", now())
            elif job.active and job.status in ("failed", "rolled_back") and not job.journal:
                job.active = None
                db.flush()
                new = organize.inspect_show(db, job.category, job.year, job.tmdb_id)
                return {"status": new.status if new else "waiting", "note": "已重新检查"}
            else:
                raise ValueError("当前状态不能重试")
            return {"status": job.status, "note": job.note}
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        except Exception:
            raise HTTPException(409, "操作未完成，请刷新查看日志并核对连接")
