"""按剧集保存不可变方案。只有授权的确认请求和独立调度器可以执行。"""
import logging
import re
from datetime import timedelta
from pathlib import PurePosixPath as Path
from threading import RLock
from typing import Literal
from uuid import uuid4

from config.settings import load_config
from database import SessionLocal
from models import AutoTaskFlow, OrganizeJob as Job
from services import emby_service, qb_service, telegram_notify
from services.automation import Settings, digest, now, read, write
from services.cd2_service import get_client, get_cd2_account_key
from services.organize_preview import build_plan, PREVIEW_CATEGORIES, _content, season_files
from services.organize_service import get_tv_details
from services.task_flow_service import _VIDEO_EXTENSIONS, _strip_trailing_category

log = logging.getLogger(__name__)
lock = RLock()
Mode = Literal["preview", "manual", "auto"]


class Options(Settings):
    drama: Mode = "preview"
    variety: Mode = "preview"
    watch: bool = False
    qb_id: str = ""
    qb_root: str = ""
    cleanup: bool = False

    def mode(self, category):
        return {"国产剧": self.drama, "综艺": self.variety}[category]


def options(db):
    return Options(**read(db, "organize"))


def roots(category):
    cfg = load_config()
    paths = []
    for key in ("cd2_organized_dir", "cd2_media_dir"):
        base = Path(_strip_trailing_category(cfg.get(key) or "", category))
        if not base.is_absolute() or len(base.parts) < 3 or ".." in base.parts:
            raise ValueError("请核对 CD2 根目录")
        paths.append(base / category)
    src, dst = paths
    if src.parts[1] != dst.parts[1] or src.is_relative_to(dst) or dst.is_relative_to(src):
        raise ValueError("仅支持同一网盘内相互独立的根目录")
    return src, dst


def listing(client, path):
    result = {}
    for item in client.get_sub_files(str(path), force_refresh=True):
        name = item["name"]
        if not name or name in (".", "..") or "/" in name or "\\" in name or name in result:
            raise ValueError("目录存在异常或重名条目")
        result[name] = item
    return result


def check_roots(client, src, dst):
    for base in (src.parent, dst.parent):
        if not listing(client, base.parent).get(base.name, {}).get("isDirectory"):
            raise ValueError("未找到配置的 CD2 根目录，暂停整理")


def identity(item):
    return [item.get(k) for k in ("id", "size", "sha1", "writeTime")]


class Snapshot:
    """只读快照，复用预览的解析逻辑并记录执行所需的原始文件身份。"""
    def __init__(self, client, listings=None):
        self.client = client
        self.tree = dict(listings or {})

    def get_sub_files(self, path):
        if path not in self.tree:
            self.tree[path] = listing(self.client, path)
        return self.tree[path].values()


def snapshot(category, year, tmdb_id, client, previous=None, listings=None):
    if category not in PREVIEW_CATEGORIES or not re.fullmatch(r"\d{4}", year):
        raise ValueError("分类或年份无效")
    src, dst = roots(category)
    if listings is None:
        check_roots(client, src, dst)
    snap = Snapshot(client, listings)
    shows = []
    for base in (src, dst):
        names = [f["name"] for f in snap.get_sub_files(str(base / year))
                 if f.get("isDirectory") and re.search(rf"\{{tmdb\s*=\s*{tmdb_id}\}}", f["name"], re.I)]
        if len(names) > 1 or (not names and base == src):
            raise ValueError("来源不存在或剧集匹配不唯一")
        shows.append(base / year / (names[0] if names else shows[0].name))
    source, media = shows
    for show in shows:
        for item in snap.get_sub_files(str(show)):
            if item.get("isDirectory") and re.match(r"^Season\s+\d+\b", item["name"], re.I):
                for _ in season_files(snap, str(show), item["name"]):
                    pass
    inventory = sorted((str(Path(parent) / name), identity(f), f.get("readOnly"), f.get("isForbidden"))
                       for parent, files in snap.tree.items()
                       if parent not in (str(src / year), str(dst / year)) for name, f in files.items())
    stamp = digest(get_cd2_account_key(client), str(source), str(media), inventory)
    if previous and previous.data.get("stamp") == stamp:
        return None
    details = get_tv_details(tmdb_id) if category == "国产剧" else {}
    if details is None:
        raise RuntimeError("TMDB 暂不可用")
    rows = build_plan(snap, str(src / year), str(dst / year), tmdb_id, category,
                      details, _VIDEO_EXTENSIONS | {".strm"})
    signature = digest(stamp, rows)
    snap.stamp = stamp
    return signature, source, media, rows, snap


def moves_for(row, source, media, snap, recycle, variety):
    action = row["action"]
    if action not in ("建议入库", "建议替换", "建议补入", "疑似重复"):
        return []
    if len(row["source_dirs"]) != 1 or len(row["media_dirs"]) > 1:
        raise ValueError("版本跨多个目录")
    src = source / row["source_dirs"][0]
    dst = media / (row["media_dirs"] or row["source_dirs"])[0]
    files = snap.tree[str(src)]
    old = snap.tree.get(str(dst), {})
    steps = []

    def move(path, target, item, kind):
        if not (item.get("id") or item.get("sha1")) or item.get("isForbidden") or item.get("readOnly"):
            raise ValueError("文件缺少身份信息或不可移动")
        steps.append(dict(src=str(path), dst=str(target), identity=identity(item), kind=kind))

    if action == "疑似重复":
        for name in row["source_files"]:
            other = old.get(name, {})
            sha = files[name].get("sha1") or ""
            if not re.fullmatch("[0-9a-fA-F]{40}", sha) or sha != other.get("sha1") or files[name]["size"] != other["size"]:
                raise ValueError("重复资源缺少一致的 SHA1 与大小")
            move(src / name, recycle / "duplicates" / src.relative_to(source) / name, files[name], "重复暂存")
            steps[-1]["retained"] = str(dst / name)
        return steps
    if action == "建议替换":
        for name in row["media_files"]:
            move(dst / name, recycle / "original" / dst.relative_to(media) / name, old[name], "旧版暂存")
    for name in row["source_files"]:
        keys = set(_content(name, row["season"], variety))
        if variety and not keys.intersection(row["add"]):
            continue
        if variety and not keys.issubset(row["add"]):
            raise ValueError("单个文件同时包含新旧期数")
        if name in old and not (action == "建议替换" and name in row["media_files"]):
            raise ValueError("目标存在同名文件")
        move(src / name, dst / name, files[name], "入库")
    return steps


def inspect_show(db, category, year, tmdb_id, incremental=False, listings=None):
    with lock:
        client = get_client()
        mode = options(db).mode(category)
        current = db.query(Job).filter_by(active=tmdb_id).first()
        if current and current.status in ("running", "checking", "blocked", "reversing", "cleaning", "rolled_back", "failed"):
            return current
        cached = current if incremental and current and current.data["mode"] == mode and current.status != "stabilizing" else None
        result = snapshot(category, year, tmdb_id, client, cached, listings)
        if result is None:
            return current
        signature, source, media, rows, snap = result
        if current and current.status == "done" and not any(
                r["source_files"] or any(not issue.endswith(" 未读到视频") for issue in r["issues"]) for r in rows):
            return current
        if current:
            if current.signature == signature and current.data["mode"] == mode:
                if current.status == "stabilizing" and now() >= current.created + timedelta(minutes=10):
                    change(db, current, "ready", due=now() if mode == "auto" else None)
                return current
            current.active = None
            if current.status not in ("done", "rolled_back", "failed"):
                current.status = "superseded"
            db.flush()
        if not any(r["source_files"] or r["issues"] for r in rows):
            db.commit()
            return None
        recycle = source.parents[2] / ".organize-recycle" / uuid4().hex
        steps = []
        review = False
        for row in rows:
            try:
                steps += moves_for(row, source, media, snap, recycle, category == "综艺")
            except ValueError as exc:
                row.update(action="人工确认", reason=str(exc))
            review |= row["action"] == "人工确认"
        if len({s["dst"] for s in steps}) != len(steps):
            raise ValueError("多个版本指向同一目标文件")
        status = "review" if review else "waiting"
        if steps and not review:
            status = "preview" if mode == "preview" else "stabilizing"
        at = now()
        job = Job(category=category, tmdb_id=tmdb_id, active=tmdb_id, year=year, title=source.name,
                  signature=signature, created=at, updated=at, status=status, journal=[],
                  data=dict(mode=mode, stamp=snap.stamp, rows=rows, moves=steps, account=get_cd2_account_key(client),
                            source=str(source), media=str(media)),
                  due=at + timedelta(minutes=10) if status == "stabilizing" else None)
        db.add(job)
        db.flush()
        change(db, job, status, due=job.due)
        return job


def change(db, job, status, note="", due=None):
    job.status, job.note, job.due, job.updated = status, note, due, now()
    if status in ("failed", "blocked", "review"):
        telegram_notify.enqueue(db, "organize_error", f"{job.id}/{status}",
                                f"整理 #{job.id} {telegram_notify.clean(job.title)} · {note or '需要人工确认'}")
    db.commit()


def ensure_dir(client, path):
    if len(path.parts) < 3:
        return
    ensure_dir(client, path.parent)
    existing = listing(client, path.parent).get(path.name)
    if existing and existing.get("isDirectory"):
        return
    if existing or not client.create_folder(str(path.parent), path.name).get("success"):
        raise ValueError("目标目录创建失败")


def matches(client, path, expected):
    item = listing(client, path.parent).get(path.name)
    if not item or item.get("isDirectory") or item["size"] != expected[1]:
        return False
    return item.get("sha1") == expected[2] if expected[2] else (
        bool(expected[0]) and item.get("id") == expected[0] and item.get("writeTime") == expected[3])


def transfer(client, src, dst, expected):
    ensure_dir(client, dst.parent)
    if dst.name in listing(client, dst.parent) or not matches(client, src, expected):
        raise ValueError("文件变化或目标重名")
    result = client.move_files([str(src)], str(dst.parent), conflict_policy=2)
    if not result.get("success") or src.name in listing(client, src.parent) or not matches(client, dst, expected):
        raise ValueError("移动后校验失败")


def claim(db, job, allowed, status):
    if job.status not in allowed or db.query(Job).filter(
            Job.id == job.id, Job.status == job.status, Job.active == job.tmdb_id
    ).update({"status": status, "due": None, "updated": now()}, synchronize_session=False) != 1:
        db.rollback()
        raise ValueError("方案已失效或正在处理")
    db.commit()
    db.refresh(job)


def execute(db, job, skip_conflicts=False):
    with lock:
        allowed = {"review"} if skip_conflicts else {"ready"}
        if job.status not in allowed or now() < job.created + timedelta(minutes=10):
            raise ValueError("请等待 10 分钟稳定期结束并核对方案状态")
        mode = options(db).mode(job.category)
        if mode == "preview" or mode != job.data["mode"] or not job.data["moves"]:
            raise ValueError("当前模式不允许执行此方案")
        if db.query(AutoTaskFlow).filter(AutoTaskFlow.tmdb_id == job.tmdb_id,
                AutoTaskFlow.status.in_(["INIT", "WAITING_FOR_DELETE_WEBHOOK",
                                         "WAITING_FOR_SEASON_DELETE_WEBHOOK", "WAITING_FOR_NEW_WEBHOOK"])).first():
            raise ValueError("存在未结束的旧洗版任务")
        client = get_client()
        if snapshot(job.category, job.year, job.tmdb_id, client)[0] != job.signature:
            raise ValueError("文件或元数据发生变化，请重新扫描")
        config = options(db)
        if config.qb_id and config.qb_root:
            hashes = qb_matches(job, config, protect=True)
            job.data = {**job.data, "qb": hashes if config.cleanup else [], "binding": qb_binding(config)}
            db.flush()
        claim(db, job, allowed, "running")
        try:
            for step in job.data["moves"]:
                # 先持久化移动意图，进程中断时由两端文件身份判断实际结果。
                job.updated = now()
                job.journal = job.journal + [step]
                db.commit()
                transfer(client, Path(step["src"]), Path(step["dst"]), step["identity"])
            change(db, job, "checking", "等待 Emby 确认", now() + timedelta(minutes=1))
        except Exception:
            log.exception("整理失败 #%s", job.id)
            db.rollback()
            rollback(db, job, failed=True)


def rollback(db, job, failed=False):
    with lock:
        client = get_client()
        if get_cd2_account_key(client) != job.data["account"] or not job.journal:
            raise ValueError("连接已变化或没有可回滚记录")
        check_roots(client, Path(job.data["source"]).parents[1], Path(job.data["media"]).parents[1])
        if job.status == "done" and job.active is None:
            if any(j.journal for j in db.query(Job).filter(Job.tmdb_id == job.tmdb_id, Job.id > job.id)):
                raise ValueError("存在后续执行记录，请先核对")
            newer = db.query(Job).filter_by(active=job.tmdb_id).first()
            if newer and newer.status in ("running", "checking", "blocked", "reversing", "cleaning"):
                raise ValueError("存在后续进行中的任务")
            if newer:
                newer.active, newer.status = None, "superseded"
                db.flush()
            job.active = job.tmdb_id
            db.flush()
        claim(db, job, {"running"} if failed else {"done", "blocked", "checking"}, "reversing")
        try:
            while job.journal:
                step = job.journal[-1]
                src, dst = Path(step["src"]), Path(step["dst"])
                if not (matches(client, src, step["identity"]) and dst.name not in listing(client, dst.parent)):
                    transfer(client, dst, src, step["identity"])
                job.updated = now()
                job.journal = job.journal[:-1]
                db.commit()
            change(db, job, "failed" if failed else "rolled_back",
                   "执行失败，已恢复文件" if failed else "文件已恢复，未重建已清理的种子")
        except Exception:
            db.rollback()
            change(db, job, "blocked", "回滚遇到文件变化或连接异常，已停止，请核实两端")


def emby_visible(job):
    series = emby_service.search_series_by_tmdb(job.tmdb_id)
    if not series:
        return False
    paths = set()
    start = 0
    while True:
        response = emby_service.variety_get("Items", ParentId=series["Id"], Recursive=True,
                    IncludeItemTypes="Episode", Fields="MediaSources,Path", StartIndex=start, Limit=200)
        items = response["Items"]
        for item in items:
            for entry in [item, *(item.get("MediaSources") or [])]:
                paths.add((str(entry.get("Path") or "").replace("\\", "/"), entry.get("Size")))
        start += len(items)
        if not items or start >= response.get("TotalRecordCount", start):
            break
    for step in job.journal:
        if step["kind"] == "旧版暂存":
            continue
        target = Path(step.get("retained") or step["dst"])
        suffix = "/" + str(target.relative_to(Path(job.data["media"]).parent))
        if not any(path.endswith(suffix) and size == step["identity"][1] for path, size in paths):
            return False
    return True


def process(db, job):
    if job.status == "stabilizing":
        job = inspect_show(db, job.category, job.year, job.tmdb_id)
    if not job:
        return
    if job.status == "ready" and options(db).mode(job.category) == "auto":
        execute(db, job)
    elif job.status == "checking":
        if emby_visible(job):
            finish(db, job)
        else:
            retry(db, job, "Emby 暂未匹配全部文件")


def retry(db, job, note):
    job.attempts += 1
    if job.attempts >= 6:
        change(db, job, "blocked" if job.journal else "failed", note + "，已暂停")
    else:
        change(db, job, job.status, note, now() + timedelta(minutes=min(30, 2 ** job.attempts)))


def qb_config(opts):
    return next((cfg for cfg in load_config().get("qb_configs", []) if cfg.get("id") == opts.qb_id), {})


def qb_binding(opts):
    cfg = qb_config(opts)
    return digest(opts.qb_id, opts.qb_root, cfg.get("host"), cfg.get("port"), cfg.get("username"))


def qb_client(opts):
    cfg = qb_config(opts)
    client = qb_service.get_qb_client(cfg) if cfg else None
    if not client:
        raise RuntimeError("qB 连接失败")
    return client


def qb_matches(job, opts, client=None, protect=False):
    """仅匹配明确映射的已完结根目录，种子内每个文件必须被本方案覆盖。"""
    client = client or qb_client(opts)
    root = Path(opts.qb_root)
    if not opts.qb_id or not root.is_absolute() or ".." in root.parts or root == Path("/"):
        raise ValueError("请指定 qB 实例及已完结目录映射")
    base = Path(job.data["source"]).parents[2]
    expected = {str(root / Path(s["src"]).relative_to(base)): s["identity"][1]
                for s in job.data["moves"] if s["kind"] != "旧版暂存"}
    matches_by_hash = {}
    for t in client.torrents_info():
        parent = Path(t.get("save_path") or "")
        if not t.get("hash") or not any(Path(p).is_relative_to(parent) for p in expected):
            continue
        files = client.torrents_files(torrent_hash=t["hash"])
        if protect and (not files or any(str(parent / (f.get("name") or "")) in expected and
                                         (t.get("progress") != 1 or f.get("progress") != 1) for f in files)):
            raise ValueError("qB 文件列表不可用或存在重叠的未完成下载")
        if t.get("progress") != 1 or not files or not all(f.get("progress") == 1 and f.get("name") and
               not Path(f["name"]).is_absolute() and ".." not in Path(f["name"]).parts and
               expected.get(str(parent / f["name"])) == f.get("size", -1) for f in files):
            continue
        matches_by_hash[t["hash"]] = {str(parent / f["name"]) for f in files}
    return sorted(h for h, paths in matches_by_hash.items()
                  if not any(paths & other for key, other in matches_by_hash.items() if h != key))


def finish(db, job):
    client = get_client()
    if get_cd2_account_key(client) != job.data["account"] or not all(
            matches(client, Path(step["dst"]), step["identity"]) and
            (not step.get("retained") or matches(client, Path(step["retained"]), step["identity"]))
            for step in job.journal):
        raise ValueError("移动后的文件与记录不一致")
    opts = options(db)
    note = "Emby 已确认，未清种"
    if opts.cleanup and opts.mode(job.category) == job.data["mode"] != "preview" and job.data.get("qb") and job.data["binding"] == qb_binding(opts):
        qb = qb_client(opts)
        hashes = qb_matches(job, opts, qb)
        if hashes and hashes == job.data["qb"]:
            claim(db, job, {"checking"}, "cleaning")
            try:
                qb.torrents_delete(torrent_hashes=hashes, delete_files=False)
                note = f"Emby 已确认，已提交移除 {len(hashes)} 个种子，保留下载文件"
            except Exception:
                change(db, job, "blocked", "qB 请求结果不确定，请人工核对")
                return
    change(db, job, "done", note)


def scan(db, full=False):
    errors = 0
    count = 0
    client = get_client()
    for category in sorted(PREVIEW_CATEGORIES):
        source, media = roots(category)
        check_roots(client, source, media)
        for year, folder in listing(client, source).items():
            if not folder.get("isDirectory") or not re.fullmatch(r"\d{4}", year):
                continue
            listings = {str(base / year): listing(client, base / year) for base in (source, media)}
            for name, item in listings[str(source / year)].items():
                tag = re.search(r"\{tmdb\s*=\s*(\d+)\}", name, re.I)
                if not item.get("isDirectory") or not tag:
                    continue
                try:
                    inspect_show(db, category, year, int(tag[1]), incremental=not full, listings=listings)
                    count += 1
                except Exception:
                    db.rollback()
                    log.exception("整理扫描失败 tmdb=%s", tag[1])
                    errors += 1
    return count, errors


def daily(db, at):
    yesterday = (at - timedelta(days=1)).date()
    start = at.replace(hour=0, minute=0, second=0, microsecond=0)
    rows = db.query(Job.status).filter(Job.updated >= start - timedelta(days=1), Job.updated < start).all()
    if rows:
        statuses = [s for s, in rows]
        telegram_notify.enqueue(db, "organize_daily", str(yesterday),
            f"{yesterday} 整理日报 · 更新 {len(rows)} 项，完成 {statuses.count('done')}，"
            f"待确认 {statuses.count('review') + statuses.count('ready')}，"
            f"异常 {statuses.count('blocked') + statuses.count('failed')}")


def tick():
    with SessionLocal() as db:
        at = now()
        state = read(db, "organize_clock")
        opts = options(db)
        if state.get("day") != str(at.date()):
            daily(db, at)
            state.update(day=str(at.date()), full=True)
        if opts.watch and not state.get("paused"):
            try:
                if opts.qb_id:
                    completed = digest(sorted((t["hash"], t.get("completion_on")) for t in
                                       qb_client(opts).torrents_info(filter="completed") if t.get("progress") == 1))
                    if completed != state.get("completed"):
                        state.update(completed=completed, scan=True)
                if state.get("scan") or state.get("full") or state.get("next", "") <= at.isoformat():
                    count, errors = scan(db, full=state.get("full", False))
                    state.update(count=count, errors=errors, last=at.isoformat(), scan=False, full=False,
                                 next=(at + timedelta(minutes=30)).isoformat())
                    if errors:
                        raise RuntimeError("目录读取失败")
                state["failures"] = 0
            except Exception:
                db.rollback()
                log.exception("整理发现异常")
                state["failures"] = state.get("failures", 0) + 1
                state["scan"] = True
                if state["failures"] >= 3:
                    state["paused"] = True
                    telegram_notify.enqueue(db, "organize_error", at.isoformat(), "整理扫描连续失败三次，已暂停自动发现和执行")
        write(db, "organize_clock", state)
        db.commit()
        with lock:
            for interrupted in db.query(Job).filter(Job.status.in_(["running", "cleaning", "reversing"]),
                                                    Job.updated < at - timedelta(hours=1)).all():
                change(db, interrupted, "blocked", "执行中断，核对两端和 qB 后再恢复")
        ids = [i for i, in db.query(Job.id).filter(Job.active.isnot(None), Job.due <= at)]
        for job_id in ids:
            with lock:
                db.expire_all()
                job = db.get(Job, job_id)
                if not job.active or not job.due or job.due > at:
                    continue
                if job.status != "checking" and (state.get("paused") or (job.data["mode"] == "auto" and not options(db).watch)):
                    continue
                try:
                    process(db, job)
                except Exception:
                    log.exception("整理重试 #%s", job_id)
                    db.rollback()
                    db.refresh(job)
                    retry(db, job, "校验未通过或服务不可用")
