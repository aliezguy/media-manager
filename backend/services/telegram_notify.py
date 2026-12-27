"""Read committed audit rows independently of the upload/download transactions."""
import json
import logging
import re
import urllib.error
import urllib.request
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func

from config.settings import load_config
from database import SessionLocal
from models import RssCd2UploadLog as Upload, RssItem, RssItemAuditEvent as Audit, TelegramDelivery as Delivery
from services.automation import Telegram, delivery_lock, digest, now, read, secret, write
from services.rss_cd2_upload_service import get_upload_rules

logger = logging.getLogger(__name__)
MERGE = 60
DISCONNECT = 180
UNCERTAIN = 3600


def rules():
    return {r["id"]: r.get("name") or r["id"] for r in get_upload_rules(load_config()) if r.get("id")}


def configure(db, config):
    old = Telegram(**read(db, "telegram"))
    if not config.enabled or not old.enabled or old.chat != config.chat:
        db.query(Delivery).filter_by(status="pending").update({"status": "cancelled"})
        write(db, "recipient", {"generation": uuid4().hex})
        write(db, "cursor", {"rss": db.query(func.max(Audit.id)).scalar() or 0,
                             "cd2": db.query(func.max(Upload.id)).scalar() or 0})
    write(db, "telegram", config.model_dump())


def clean(value):
    label = re.split(r"[?#&]|\w+://|\w+=", str(value))[0].replace("\\", "/").split("/")[-1]
    label = re.sub(r"\d+:[\w-]{15,}|\S+@\S+|[\r\n]", "", label)
    token = secret("TELEGRAM_BOT_TOKEN")
    return (label.replace(token, "") if token else label)[:150]


def enqueue(db, event, key, message, rule="", at=None):
    config = Telegram(**read(db, "telegram"))
    if not config.enabled or rule in config.muted or not config.events.get(event, event == "test"):
        return
    generation = read(db, "recipient")["generation"]
    business = digest(generation, event, key)
    row = db.query(Delivery).filter_by(business_key=business).first()
    if not row:
        at = at or now()
        delay = MERGE if event in ("cd2_ok", "cd2_move") else 0
        row = Delivery(generation=generation, business_key=business, event=event, rule=rule,
                       message=message[:3500], created=at, due=at + timedelta(seconds=delay), status="pending")
        db.add(row)
        db.flush()
    return row.id


def collect_rss(db, state, at):
    waiting = state.setdefault("waiting", {})
    for row in db.query(Audit).filter(Audit.id > state["rss"]).order_by(Audit.id).limit(500):
        state["rss"] = row.id
        key = str(row.item_id)
        if not row.item_id or row.to_status not in ("SUBMITTED", "SUBMIT_FAILED", "SUBMISSION_UNCERTAIN"):
            continue
        if row.to_status == "SUBMISSION_UNCERTAIN":
            if row.from_status != row.to_status:
                waiting.setdefault(key, [row.created_at.isoformat(), row.id])
            continue
        waiting.pop(key, None)
        item = db.get(RssItem, row.item_id)
        title = clean(item.title) if item else key
        if row.to_status == "SUBMITTED":
            enqueue(db, "rss_ok", key, f"RSS 已确认进入 qB · {title}", at=at)
        elif row.from_status != row.to_status:
            enqueue(db, "rss_error", row.id, f"RSS 投递失败 · {title}", at=at)
    for key, (start, audit) in list(waiting.items()):
        if (at - at.fromisoformat(start)).total_seconds() >= UNCERTAIN:
            item = db.get(RssItem, int(key))
            if item and item.status == "SUBMISSION_UNCERTAIN" and not item.qb_hash:
                enqueue(db, "rss_error", audit, f"RSS 超过一小时仍待核实 · {clean(item.title)}", at=at)
            del waiting[key]


def collect_cd2(db, state, at):
    faults = state.setdefault("faults", {})
    for row in db.query(Upload).filter(Upload.id > state["cd2"]).order_by(Upload.id).limit(500):
        state["cd2"] = row.id
        match = re.match(r"\[rule=([\w-]+)", row.detail)
        rule = row.rule_id or (match[1] if match else "default")
        name = clean(row.source_path or "目录任务")
        if "实时监听" in row.detail:
            continue
        if row.status in ("success", "miss"):
            faults.pop(rule, None)
        if row.status == "success":
            local = "本地已删除" if "删除" in row.detail else "本地已不在原路径"
            enqueue(db, "cd2_ok", row.id, f"CD2 已确认，{local} · {name}", rule, at)
        elif row.status == "miss":
            if "已移入定时重试目录" in row.detail and row.origin != "scan":
                enqueue(db, "cd2_move", row.id, f"未命中，已移入定时重试目录 · {name}", rule, at)
        elif row.status in ("failed", "retry"):
            count = faults.get(rule, 0) + 1
            faults[rule] = count
            movement = "移入重试目录失败" in row.detail
            if count < 3 and row.phase != "delete" and not movement:
                continue
            if count > 3:
                continue
            faults[rule] = 4
            reason = ("云端已确认，本地清理失败" if row.phase == "delete" else
                      "未命中，移动失败，请核实原件" if movement else
                      "连续异常，云端结果未确认")
            enqueue(db, "cd2_error", row.id, f"CD2 {reason} · {name}", rule, at)


def monitor(db, state, at, hosts):
    outages = state.setdefault("outages", {})
    watched = set()
    for host in hosts:
        for rule in host.get("configured_rules") or [""]:
            key = digest(host["host"], rule)
            watched.add(key)
            connected = host["state"] == "connected" or (
                host["state"] == "partial_failure" and rule in host.get("active_rules", []))
            if connected:
                outage = outages.pop(key, None)
                if outage and outage["sent"]:
                    enqueue(db, "monitor", ("up", outage["start"], key), "群晖监控已恢复", rule, at)
                elif outage:
                    logger.info("群晖监控短暂断开后已恢复，规则 %s", rule)
                continue
            outage = outages.setdefault(key, {"start": at.isoformat(), "sent": False})
            if not outage["sent"] and (at - at.fromisoformat(outage["start"])).total_seconds() >= DISCONNECT:
                outage["sent"] = bool(enqueue(db, "monitor", ("down", outage["start"], key),
                                               "群晖监控持续断开或部分失效", rule, at))
    state["outages"] = {k: v for k, v in outages.items() if k in watched}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def send(config, message):
    token = secret("TELEGRAM_BOT_TOKEN")
    if not token:
        return "未配置机器人", None
    proxy = secret("TELEGRAM_PROXY") or config.proxy
    try:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"https": proxy} if proxy else {}), NoRedirect())
        request = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=json.dumps({"chat_id": config.chat, "text": message}).encode(),
            headers={"Content-Type": "application/json"})
        try:
            with opener.open(request, timeout=10) as response:
                result = json.load(response)
                return ("", None) if result.get("ok") else ("接口拒绝", None)
        except urllib.error.HTTPError as error:
            if error.code == 429:
                return "限流", max(1, int(json.load(error)["parameters"]["retry_after"]))
            return f"HTTP {error.code}", 0 if error.code >= 500 else None
    except Exception:
        return "网络超时或响应无效", 0


def dispatch(db, config, at):
    recipient = read(db, "recipient")
    if not config.enabled or recipient.get("blocked", "") > at.isoformat():
        return
    pending = db.query(Delivery).filter_by(status="pending", generation=recipient["generation"])
    row = pending.filter(Delivery.due <= at).order_by(Delivery.id).first()
    if not row:
        return
    if row.rule in config.muted or not config.events.get(row.event, row.event == "test"):
        row.status = "cancelled"
        return
    group = [row]
    prefix = f"【{clean(rules().get(row.rule, row.rule))}】" if row.rule else ""
    message = prefix + row.message
    if row.event in ("cd2_ok", "cd2_move") and not row.attempts:
        for other in pending.filter_by(event=row.event, rule=row.rule, attempts=0).filter(
                Delivery.id > row.id, Delivery.created <= row.due).order_by(Delivery.id):
            if len(message) + len(other.message) > 3500:
                break
            group.append(other)
            message += "\n" + other.message
    error, delay = send(config, message)
    at = max(at, now())
    if delay:
        write(db, "recipient", dict(recipient, blocked=(at + timedelta(seconds=delay)).isoformat()))
    for entry in group:
        entry.attempts += 1
        entry.error = error
        if not error:
            entry.status = "sent"
        elif delay is None or entry.attempts >= 5:
            entry.status = "failed"
        else:
            entry.due = at + timedelta(seconds=delay or 15 * 2 ** (entry.attempts - 1))


def tick():
    from services.scheduler_service import _source_watch_manager
    with delivery_lock, SessionLocal() as db:
        config = Telegram(**read(db, "telegram"))
        if not config.enabled:
            return
        state, at = read(db, "cursor"), now()
        collect_rss(db, state, at)
        collect_cd2(db, state, at)
        monitor(db, state, at, _source_watch_manager.get_status()["hosts"])
        if state != read(db, "cursor"):
            write(db, "cursor", state)
        db.commit()
        dispatch(db, config, now())
        db.commit()
