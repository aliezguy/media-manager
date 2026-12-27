"""Single scheduler consumer. Persist intent before each non-idempotent request."""
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import case
from sqlalchemy.exc import IntegrityError

from database import SessionLocal
from models import VarietyBinding as Binding, VarietyJob as Job
from services import danmu_service as api, emby_service as emby, telegram_notify as telegram
from services.automation import Variety, ZONE, digest, job_lock, next_time, now, read, write
from services.variety_export import mapped, publish, render
from services.variety_match import Review, library, lookup, same_source

logger = logging.getLogger(__name__)


def server_id():
    server = emby.variety_get("System/Info")["Id"]
    if not server:
        raise ValueError("服务器标识缺失")
    return str(server)


def configure(db, config):
    schedule = read(db, "schedule")
    old = Variety(**read(db, "variety"))
    at = now()
    if config.enabled and config.libraries:
        server = server_id()
        if not old.enabled or server != schedule.get("server") or set(config.libraries) != set(old.libraries):
            schedule = dict(server=server, since=at.replace(tzinfo=ZONE).astimezone(timezone.utc).isoformat())
        for key in ("missing", "history_cron"):
            schedule[key] = next_time(getattr(config, key), at).isoformat()
    if old.history and not config.history:
        for batch in db.query(Job).filter_by(kind="scan", trigger="history").filter(
                Job.status.notin_(("done", "cancelled", "failed"))):
            batch.data = dict(batch.data, previous=batch.status)
            batch.status, batch.due = "cancelled", None
    write(db, "schedule", schedule)
    write(db, "variety", config.model_dump())


def add(db, server, item, kind, trigger, due, batch=None, **data):
    identity = digest(server, str(item), kind, batch if kind == "preview" else "")
    job = db.query(Job).filter_by(identity=identity).first()
    if not job:
        job = Job(identity=identity, server=server, item=str(item), kind=kind, trigger=trigger,
                  status="queued", created=now(), due=due, data=data, batch=batch)
        db.add(job)
        db.flush()
    elif kind == "scope" and job.status in ("done", "failed"):
        job.status, job.due, job.data, job.attempts = "queued", due, data, 0
    return job


def webhook(payload):
    try:
        with SessionLocal() as db:
            config = Variety(**read(db, "variety"))
            if not config.enabled or not config.libraries:
                return
            item = payload.get("Item") or {}
            server = read(db, "schedule")["server"]
            incoming = (payload.get("Server") or {}).get("Id") or item.get("ServerId")
            if incoming and str(incoming) != server:
                return
            if not re.fullmatch(r"[\w-]{1,128}", str(item.get("Id") or "")):
                return
            kind = "episode" if item.get("Type") == "Episode" else "scope"
            add(db, server, item["Id"], kind, "webhook", now()+timedelta(minutes=config.delay))
            db.commit()
    except IntegrityError:
        pass  # Another producer inserted the same identity.
    except Exception:
        logger.warning("综艺事件入队失败，请检查自动追更任务")


def scan(db, config, trigger, series="", season=None, missing=True):
    schedule = read(db, "schedule")
    parents = [series] if series else config.libraries
    return add(db, schedule["server"], uuid4().hex, "scan", trigger, now(),
               parents=parents, season=season, missing=missing, offset=0)


def recent(item, since):
    created = item.get("DateCreated")
    if not created:
        return False
    timestamp = datetime.fromisoformat(created.replace("Z", "+00:00"))
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp >= datetime.fromisoformat(since)


def page(db, job, schedule, config):
    info = job.data.copy()
    if job.kind == "scope":
        parent = emby.variety_item(job.item)
        if parent["Type"] == "Episode":
            add(db, job.server, job.item, "episode", job.trigger, now())
            job.status, job.due = "done", None
            return
        if parent["Type"] not in ("Season", "Series"):
            job.status, job.due = "ignored", None
            return
        info["parents"] = [job.item]
    index = info.get("index", 0)
    offset = info.get("offset", 0)
    since = schedule["since"] if job.trigger in ("webhook", "missing") else None
    result = emby.variety_page(info["parents"][index], offset, since)
    items = result["Items"]
    for item in items:
        if since and not recent(item, since):
            continue
        if info.get("season") is not None and item.get("ParentIndexNumber") != info["season"]:
            continue
        info["seen"] = True
        if job.trigger in ("preview", "history"):
            add(db, job.server, item["Id"], "preview", job.trigger, now(), job.identity)
        else:
            add(db, job.server, item["Id"], "episode", job.trigger, now())
    offset += len(items)
    if not items or offset >= result.get("TotalRecordCount", offset+1):
        index += 1
        offset = 0
    job.data = dict(info, index=index, offset=offset)
    job.due = now() + timedelta(seconds=3)
    if index >= len(info["parents"]):
        if not info.get("seen") and job.kind == "scope":
            job.data = {}
            raise ValueError("等待 Emby 新集")
        job.status = "preparing" if job.trigger in ("preview", "history") else "done"
        job.due = None


def metadata(job, config):
    item = emby.variety_item(job.item)
    if str(item["Id"]) != job.item or item["Type"] != "Episode" or str(item.get("ServerId", job.server)) != job.server:
        raise Review("条目或服务器不符")
    ancestors = emby.variety_get(f"Items/{job.item}/Ancestors")
    if not ancestors:
        raise ValueError("等待媒体库归属")
    if not any(str(a["Id"]) in config.libraries for a in ancestors):
        job.status, job.due, job.reason = "ignored", None, "不在监控库"
        return
    if not item.get("SeriesId"):
        raise ValueError("等待父剧")
    series = emby.variety_item(item["SeriesId"])
    job.show, job.season, job.number = series["Name"], item.get("ParentIndexNumber"), item.get("IndexNumber")
    if job.season is None or job.number is None:
        raise ValueError("缺少季集")
    season_key = digest(job.server, item["SeriesId"], job.season)
    old = job.data.get("meta")
    if old and (job.season_key != season_key or old["number"] != job.number):
        raise Review("Emby 季集已变更，请核实映射")
    job.season_key = season_key
    versions = item.get("MediaSources") or [item]
    seconds = (item.get("RunTimeTicks") or versions[0].get("RunTimeTicks", 0))/10000000
    if not seconds or not item.get("Name") or not job.show:
        raise ValueError("等待标题与片长")
    meta = dict(names=list(dict.fromkeys(n for n in [job.show, series.get("OriginalTitle"),
                *[x for x in series.get("Aliases") or [] if isinstance(x, str)]] if n)),
                series=item["SeriesId"], tmdb=(series.get("ProviderIds") or {}).get("Tmdb"),
                years=[str(y) for y in (series.get("ProductionYear"), (item.get("PremiereDate") or "")[:4]) if y],
                title=item["Name"], season=job.season, number=job.number,
                air=(item.get("PremiereDate") or "")[:10], seconds=seconds,
                versions=[{"id": v.get("Id"), "seconds": (v.get("RunTimeTicks") or 0)/10000000} for v in versions])
    job.data = dict(job.data, meta=meta)
    if job.season <= 0 or job.number <= 0 or item.get("IndexNumberEnd") not in (None, job.number):
        raise Review("特别篇或多集文件，无法验证切分点")
    if any((not v["seconds"] and len(versions) > 1) or
           (v["seconds"] and abs(v["seconds"]-seconds) > 60) for v in meta["versions"]):
        raise Review("多版本片长冲突或缺失")
    paths = [v.get("Path") for v in versions]
    if (item.get("Path") or "").lower().endswith(".strm"):
        paths = list(dict.fromkeys([item["Path"]] + [
            p for p in paths if p and p.lower().endswith(".strm") and p.startswith("/")]))
    elif len(paths) == 1 and not paths[0]:
        paths = [item.get("Path")]
    return meta, paths


def verified(operation):
    return bool(os.getenv(operation)) and os.getenv(operation) == api.get_danmu_config()["base_url"]


def finish(db, job, status, reason):
    job.status, job.reason, job.due = status, reason, None
    if job.kind == "preview" or job.batch:
        return
    success = status == "success"
    result = job.data.get("result", {})
    label = f"{telegram.clean(job.show or job.item)} S{job.season}E{job.number}"
    if success:
        reason = (f"{telegram.clean(result['provider'])} · {telegram.clean(result['title'])} · "
                  f"{result['count']} 条 · 100% · {int((now()-job.created).total_seconds())} 秒")
    else:
        reason += " · 媒体弹幕管理 → 匹配管理"
    delivery = telegram.enqueue(db, "danmu_ok" if success else "danmu_error",
                                (job.identity, status, result.get("mediaId")), f"弹幕 {label} · {reason}")
    job.data = dict(job.data, delivery=delivery)


def export(db, job, config, paths, comments):
    exports = {}
    for index, path in enumerate(paths):
        for fmt in ("xml", "ass"):
            if not getattr(config, fmt):
                continue
            key = f"{index+1}.{fmt}"
            try:
                target = mapped(config, path, fmt)
                exports[key] = publish(target, render(comments, fmt, job.data["meta"]["seconds"]))
            except Exception:
                exports[key] = "失败，请检查映射、权限和时间轴"
    job.data = dict(job.data, exports=exports)
    if any(v.startswith("失败") for v in exports.values()):
        job.status, job.reason = "export_failed", "弹幕已入库，导出失败"
        job.attempts += 1
        job.due = now()+timedelta(minutes=config.retry) if job.attempts < config.limit else None
        if not job.due:
            finish(db, job, job.status, job.reason)
        return
    finish(db, job, "success", "已回查作品、季、来源、集号与弹幕")
    due = now()+timedelta(hours=config.refresh_hours)
    if due <= datetime.fromisoformat(job.data["first"])+timedelta(days=config.refresh_days):
        job.due = due


def submit(db, job, candidate, request):
    job.data = dict(job.data, selection=candidate, sent=now().isoformat(), task=None, progress=0)
    job.status, job.due = "checking", now()+timedelta(seconds=15)
    db.commit()
    try:
        response = request()
    except api.DanmuUpstreamError as error:
        if error.status_code in (404, 410) and candidate.get("episodeId"):
            job.data = dict(job.data, sent=None, choice=candidate)
        raise
    job.data = dict(job.data, task=response["taskId"])


def episode(db, job, config):
    details = metadata(job, config)
    if not details:
        return
    meta, paths = details
    bound = db.get(Binding, job.season_key)
    binding = bound.data if bound else {}
    if binding.get("paused"):
        job.status, job.reason, job.due = "paused", "整季暂停", None
        return
    selection = job.data.get("selection") or job.data.get("choice") or {}
    if selection:
        binding = {**binding, **selection, "manual": bool(job.data.get("choice"))}
    sent, task = job.data.get("sent"), job.data.get("task")
    unconfirmed = bool(sent and not task)
    if sent and task:
        try:
            state = api.get_task(task)
        except api.DanmuUpstreamError:
            state = {}
        job.data = dict(job.data, progress=state.get("progress"))
        if state.get("status") in ("失败", "failed", "cancelled", "已取消"):
            job.data = dict(job.data, sent=None)
            raise Review("外部任务失败，请核查后重试")
        if state.get("status") not in ("completed", "已完成", "success"):
            if now()-datetime.fromisoformat(sent) < timedelta(minutes=15):
                job.status, job.due = "checking", now()+timedelta(seconds=15)
                return
            unconfirmed = True
    existing = library(meta, binding, config)
    if unconfirmed:
        if existing:
            job.data = dict(job.data, reconciled=existing[0])
        raise Review("外部任务超时或受理结果不明，已回查，等待确认终态")
    if existing:
        result, comments = existing
        if job.kind == "preview":
            job.data = dict(job.data, result=result)
            job.status, job.reason, job.due = "existing", "已有有效弹幕", None
            return
        if job.status == "success" and not sent:
            if not verified("MISAKA_SAFE_REFRESH_URL"):
                job.reason, job.due = "未验证安全刷新，保留原弹幕", None
                return
            submit(db, job, result, lambda: api.refresh_episode(result["libraryEpisode"]))
            return
        if not bound and config.auto_bind and not job.data.get("choice"):
            db.add(Binding(key=job.season_key, data={**{k: result[k] for k in ("provider", "mediaId", "animeId")},
                                                      "method": "自动"}))
        job.data = dict(job.data, result=result, sent=None, progress=100, first=job.data.get("first") or now().isoformat())
        export(db, job, config, paths, comments)
        return
    if sent:
        raise ValueError("等待已完成任务入库")
    if job.data.get("result"):
        raise Review("库内结果缺失，禁止重复提交")
    candidates = []
    try:
        match = lookup(meta, binding, job.data.get("choice"), config, candidates)
    finally:
        job.data = dict(job.data, candidates=candidates)
    if not match:
        if job.kind == "preview":
            job.status, job.reason, job.due = "missing", "暂无正片", None
            return
        raise ValueError("未上线")
    candidate, search_id, index, video = match
    job.data = dict(job.data, match=candidate)
    if not candidate.get("season") or int(candidate["season"]) != job.season:
        raise Review("搜索结果缺少明确目标季，禁止写入")
    if job.kind == "preview":
        job.status, job.reason, job.due = "matched", candidate["reason"], None
        return
    if not (binding.get("mediaId") or config.auto_bind):
        raise Review("请先绑定整季")
    if not verified("MISAKA_EDITED_APPEND_URL"):
        raise Review("尚未验证目标服务按搜索季追加单集")
    other = db.query(Job).filter(Job.season_key == job.season_key, Job.number == job.number,
                                 Job.kind == "episode", Job.id != job.id).all()
    if any(same_source(candidate, x.data.get("selection") or x.data.get("result") or {})
           and (x.data.get("sent") or x.data.get("result")) for x in other):
        raise Review("相同季集来源正在对账")
    # A search may take tens of seconds. Recheck mutable Emby metadata before writing.
    if server_id() != job.server:
        raise Review("服务器发生变化")
    latest = metadata(job, config)
    if not latest:
        return
    if latest[0] != meta:
        raise Review("搜索期间条目发生变化")
    if not bound and not job.data.get("choice"):
        db.merge(Binding(key=job.season_key, data={**binding, "provider": candidate["provider"],
                 "mediaId": candidate["mediaId"], "method": "自动"}))
    submit(db, job, candidate, lambda: api.import_edited(search_id, index, None, [video],
                                                        single_attempt=True, tmdbId=meta["tmdb"]))


def batch_step(db, batch):
    children = db.query(Job).filter_by(batch=batch.identity)
    if batch.status == "preparing":
        if children.filter(Job.due.isnot(None)).count():
            return
        batch.status = "ready" if batch.trigger == "preview" else "running"
    if batch.status != "running":
        return
    previews = children.filter_by(kind="preview")
    for row in previews.filter(Job.status.notin_(("applied", "skipped"))).limit(50):
        if row.status == "ignored" or batch.data["missing"] and row.status == "existing":
            row.status = "skipped"
            continue
        target = add(db, row.server, row.item, "episode", "batch", now(), batch.identity)
        if target.batch != batch.identity and target.status in ("failed", "missing", "review", "success") and not target.data.get("sent"):
            target.batch, target.trigger, target.due, target.attempts = batch.identity, "batch", now(), 0
            target.status = "queued"
        row.status = "applied" if target.batch == batch.identity else "skipped"
    db.flush()
    if previews.filter(Job.status.notin_(("applied", "skipped"))).count():
        return
    work = children.filter_by(kind="episode")
    if work.filter(Job.due.isnot(None), Job.status != "success").count():
        return
    total, success = work.count(), work.filter_by(status="success").count()
    batch.status, batch.reason = "done", f"批量补全共 {total} 集，成功 {success} 集，其余 {total-success} 集"
    telegram.enqueue(db, "danmu_ok" if total == success else "danmu_error", batch.identity, batch.reason)


def process(db, job, config, schedule):
    try:
        if job.kind in ("scope", "scan"):
            page(db, job, schedule, config)
        else:
            episode(db, job, config)
    except Review as error:
        finish(db, job, "review", str(error))
    except Exception as exc:
        logger.warning("综艺任务 %s 等待重试 (%s)", job.id, type(exc).__name__)
        job.attempts += 1
        if job.attempts >= config.limit:
            if job.data.get("sent"):
                finish(db, job, "review", "外部任务未对账，禁止重复提交")
            else:
                finish(db, job, "failed", "元数据、正片或服务不可用，已达重试上限")
        else:
            job.reason = "等待元数据、正片或上游服务"
            job.status = "checking" if job.data.get("sent") else "missing"
            job.due = now()+timedelta(minutes=config.retry)


def tick():
    with job_lock, SessionLocal() as db:
        config = Variety(**read(db, "variety"))
        if not config.enabled or not config.libraries:
            return
        schedule, at = read(db, "schedule"), now()
        jobs = db.query(Job).filter_by(server=schedule["server"])
        for key, trigger in (("missing", "missing"), ("history_cron", "history")):
            if key == "history_cron" and not config.history:
                continue
            if schedule[key] <= at.isoformat():
                if not jobs.filter_by(kind="scan", trigger=trigger).filter(Job.status.notin_(("done", "failed", "cancelled"))).first():
                    scan(db, config, trigger)
                schedule[key] = next_time(getattr(config, key), at).isoformat()
                write(db, "schedule", schedule)
        for batch in jobs.filter_by(kind="scan").filter(Job.status.in_(("preparing", "running"))):
            batch_step(db, batch)
        db.commit()
        stopped = db.query(Job.identity).filter_by(kind="scan", status="cancelled")
        priority = case((Job.status == "checking", 0), (Job.trigger.in_(("manual", "webhook")), 1), else_=2)
        job = jobs.filter(Job.due <= at, Job.batch.is_(None) | ~Job.batch.in_(stopped)).order_by(
            priority, Job.due, Job.id).first()
        if job:
            try:
                server = server_id()
            except Exception:
                logger.warning("无法核实 Emby 服务器，暂缓自动追更")
                return
            if server != job.server:
                logger.warning("Emby 服务器与监控配置不符，暂缓自动追更")
                return
            process(db, job, config, schedule)
            db.commit()
