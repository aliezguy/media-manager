"""No live endpoints. Persist across sessions in a throwaway SQLite database."""
import io
from datetime import timedelta
from types import SimpleNamespace
from urllib.error import HTTPError
from xml.etree import ElementTree

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateTable

from database import Base, _run_migrations, get_db
from models import (RssItem, RssItemAuditEvent as Audit, TelegramDelivery as Delivery,
                    VarietyBinding, VarietyJob as Job)
from routers import automation, emby
from services import telegram_notify as tg, variety_worker as worker
from services.automation import Telegram, Variety, now, read, write
from services.rss_cd2_upload_service import record_upload_log
from services.variety_export import mapped, publish, render
from services.variety_match import Review, lookup

ORIGINAL_REQUEST = worker.api._danmu_request


@pytest.fixture
def factory(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/app.db")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(worker, "SessionLocal", factory)
    monkeypatch.setattr(tg, "SessionLocal", factory)
    monkeypatch.setattr(tg, "rules", lambda: {"r": "当前规则"})
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:fake-private-token")
    monkeypatch.setenv("AUTOMATION_ADMIN_KEY", "admin")
    monkeypatch.delenv("MISAKA_SAFE_REFRESH_URL", raising=False)
    monkeypatch.delenv("MISAKA_EDITED_APPEND_URL", raising=False)
    monkeypatch.setattr(tg.urllib.request, "build_opener", lambda *args: pytest.fail("real Telegram"))
    monkeypatch.setattr(worker.api, "_danmu_request", lambda *a, **kw: pytest.fail("real Misaka"))
    monkeypatch.setattr(worker.api, "get_danmu_config", lambda: {"base_url":"https://fixture"})
    monkeypatch.setattr(worker.emby, "variety_get", lambda *a, **kw: pytest.fail("real Emby"))
    yield factory
    engine.dispose()


def client(factory):
    app = FastAPI()
    app.include_router(automation.router)
    app.include_router(emby.router)

    def override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override
    return TestClient(app)


def test_upgrade(factory):
    engine = factory.kw["bind"]
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE rss_cd2_upload_logs DROP COLUMN rule_id"))
        conn.execute(text("INSERT INTO rss_cd2_upload_logs (origin,status,phase,detail,created_at) "
                          "VALUES ('rss','success','delete','legacy',CURRENT_TIMESTAMP)"))
    for _ in range(2):
        _run_migrations(engine)
        Base.metadata.create_all(engine)
    assert "rule_id" in {x["name"] for x in inspect(engine).get_columns("rss_cd2_upload_logs")}
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT detail FROM rss_cd2_upload_logs")) == "legacy"
    for table in Base.metadata.sorted_tables:
        if table.name.startswith(("variety", "automation", "telegram", "rss_cd2_upload")):
            assert "CREATE TABLE" in str(CreateTable(table).compile(dialect=mysql.dialect()))
    with factory() as db:
        assert not Variety(**read(db, "variety")).enabled
        assert not Telegram(**read(db, "telegram")).enabled


def test_authorization_and_rate(factory):
    c = client(factory)
    assert c.post("/automation/test").status_code == 403
    c.headers["X-Automation-Key"] = "admin"
    assert c.post("/automation/test").status_code == 409
    assert c.put("/automation/telegram", json={"chat":"-12","enabled":True}).is_success
    assert "fake-private" not in c.get("/automation").text
    assert c.post("/automation/test", json={"text":"injected","chat":"new"}).is_success
    assert c.post("/automation/test").status_code == 429
    history = c.get("/automation/list?view=telegram")
    assert history.json()["total"] == 1 and "injected" not in history.text


def test_commit_baseline_merge_and_recipient(factory, monkeypatch):
    sent = []
    monkeypatch.setattr(tg, "send", lambda cfg, msg: (sent.append(msg) or "", None))
    config = Telegram(enabled=True, chat="-9")
    at = now()
    with factory() as db:
        def log(name):
            record_upload_log(db, origin="source", phase="delete", status="success",
                              detail="已删除", rule_id="r", source_path="/secret/"+name+"?token=x")
        log("old")
        db.commit()
        tg.configure(db, config)
        db.commit()
        log("rollback")
        db.rollback()
        log("E1")
        log("E2")
        db.commit()
        tg.collect_cd2(db, read(db, "cursor"), at)
        assert db.query(Delivery).count() == 2
        tg.dispatch(db, config, at+timedelta(seconds=59))
        assert not sent
        db.commit()
    with factory() as db:
        tg.dispatch(db, config, at+timedelta(seconds=60))
        assert sent == ["【当前规则】CD2 已确认，本地已删除 · E1\nCD2 已确认，本地已删除 · E2"]
        db.commit()
        tg.enqueue(db, "cd2_ok", 999, "stale")
        tg.configure(db, Telegram(enabled=True, chat="2"))
        assert db.query(Delivery).filter_by(status="cancelled").count() == 1


def test_fault_disconnect_recovery(factory):
    with factory() as db:
        tg.configure(db, Telegram(enabled=True, chat="1"))
        state, at = read(db, "cursor"), now()
        for i in range(5):
            record_upload_log(db, origin="source", phase="upload", status="retry", detail="failed")
        db.flush()
        tg.collect_cd2(db, state, at)
        assert db.query(Delivery).count() == 1
        for seconds, status in [(0,"connecting"),(100,"connected"),(110,"reconnecting"),(290,"reconnecting"),
                                (350,"reconnecting"),(400,"connected"),(410,"connected")]:
            tg.monitor(db, state, at+timedelta(seconds=seconds), [{"host":"a","state":status}])
            write(db, "cursor", state)
            db.commit()
            state = read(db, "cursor")
        assert db.query(Delivery).filter_by(event="monitor").count() == 2


def test_rss_uncertain_and_success(factory):
    with factory() as db:
        at = now()
        assert not tg.enqueue(db, "rss_error", 1, "disabled")
        config = Telegram(enabled=True, chat="1")
        tg.configure(db, config)
        assert not tg.enqueue(db, "rss_ok", 1, "filtered")
        config.events["rss_ok"] = True
        tg.configure(db, config)
        item = RssItem(id=1, feed_id=2, fingerprint="x", status="SUBMISSION_UNCERTAIN")
        db.add(item)
        db.add(Audit(item_id=1, feed_id=2, event_type="submit", to_status=item.status, created_at=at))
        db.commit()
        state = read(db, "cursor")
        tg.collect_rss(db, state, at+timedelta(seconds=3599))
        assert not db.query(Delivery).count()
        tg.collect_rss(db, state, at+timedelta(seconds=3600))
        assert "待核实" in db.query(Delivery).one().message
        for _ in range(2):
            item.status = "SUBMITTED"
            db.add(Audit(item_id=1, feed_id=2, event_type="verify", to_status=item.status))
        db.commit()
        tg.collect_rss(db, state, at+timedelta(hours=2))
        assert db.query(Delivery).filter_by(event="rss_ok").count() == 1


def test_rate_limit_timeout_restart(factory, monkeypatch, caplog):
    def fail(*a, **kw):
        raise HTTPError("secret", 429, "secret", {}, io.BytesIO(b'{"parameters":{"retry_after":91}}'))

    opener = SimpleNamespace(open=fail)
    monkeypatch.setattr(tg.urllib.request, "build_opener", lambda *a: opener)
    config, at = Telegram(enabled=True, chat="9"), now()
    with factory() as db:
        tg.configure(db, config)
        tg.enqueue(db, "test", 1, "test", at=at)
        tg.dispatch(db, config, at)
        db.commit()
    with factory() as db:
        row = db.query(Delivery).one()
        assert row.due >= at+timedelta(seconds=91)
        opener.open = lambda *a, **kw: (_ for _ in ()).throw(TimeoutError("fake-private-token"))
        for i in range(4):
            tg.dispatch(db, config, row.due)
            db.commit()
        assert row.status == "failed" and row.attempts == 5
        assert "fake-private" not in caplog.text + str(vars(row))


@pytest.fixture
def media(factory, monkeypatch):
    api = worker.api
    original_import = api.import_edited
    item = dict(Id="6", Type="Episode", Name="第六期", SeriesId="show", ParentIndexNumber=3,
                IndexNumber=6, RunTimeTicks=1000000000, PremiereDate="2026-10-10", Path="/media/test.strm")
    series = dict(Name="综艺", ProviderIds={"Tmdb":"12"}, ProductionYear=2024)
    work = dict(title="综艺第三季", season=3, year=2026, provider="tv", mediaId="stable", result_index=4)
    video = dict(title="第6期", provider="tv", episodeId="v6", episodeIndex=9)
    videos = [dict(video, title="加更", episodeId=str(i)) for i in range(8)] + [video]
    entries = [dict(title=f"第{i}期", episodeIndex=i, episodeId=100+i) for i in range(1,6)]
    anime = dict(title="综艺", season=3, animeId=88)
    comments = [{"p":"10.51,1,255,tv","m":"<&{x}"}]
    requests = []
    monkeypatch.setattr(worker, "server_id", lambda:"host")
    monkeypatch.setattr(worker.emby, "variety_item", lambda i:series if i=="show" else item)
    monkeypatch.setattr(worker.emby, "variety_get", lambda path:[{"Id":"lib"}])
    monkeypatch.setattr(api, "enabled_providers", lambda:["tv"])
    monkeypatch.setattr(api, "get_library", lambda:[anime])
    monkeypatch.setattr(api, "get_anime_detail", lambda i:{"tmdbId":"12"})
    monkeypatch.setattr(api, "get_anime_sources", lambda i:[dict(providerName="tv",mediaId="stable",sourceId=10)])
    monkeypatch.setattr(api, "get_source_episodes", lambda i:entries)
    monkeypatch.setattr(api, "comments", lambda i:dict(count=len(comments),comments=comments))
    monkeypatch.setattr(api, "search", lambda *a:dict(searchId="search",results=[work]))
    monkeypatch.setattr(api, "get_search_episodes", lambda *a:videos)
    monkeypatch.setattr(api, "import_edited", lambda *a, **kw:requests.append(a) or {"taskId":"task"})
    monkeypatch.setattr(api, "get_task", lambda i:{"status":"completed"})
    config = Variety(enabled=True, libraries=["lib"], delay=0)
    with factory() as db:
        worker.configure(db, config)
        db.commit()
    return SimpleNamespace(**locals())


def enqueue(media):
    worker.webhook({"Item":media.item})
    worker.tick()


def test_webhook_scope_dedupe_and_sinicize(media, monkeypatch):
    calls = []
    monkeypatch.setattr(emby, "_handle_library_new_for_sinicize", lambda p:calls.append(p))
    c = client(media.factory)
    for event in ("library.new", "item.created"):
        assert c.post("/webhook/emby", json={"Event":event,"Item":media.item}).is_success
    assert len(calls) == 2
    worker.webhook({"Item":{"Id":"season","Type":"Season"}})
    monkeypatch.setattr(worker.emby, "variety_item", lambda i:{"Type":"Season"} if i=="season" else media.item)
    monkeypatch.setattr(worker.emby, "variety_page", lambda *a:{"Items":[dict(media.item,DateCreated="2099-01-01T00:00:00Z")],"TotalRecordCount":1})
    with media.factory() as db:
        scope = db.query(Job).filter_by(kind="scope").one()
        worker.page(db, scope, read(db, "schedule"), media.config)
        worker.add(db, "host", "6", "episode", "batch", now(), "b")
        assert db.query(Job).filter_by(kind="episode").count() == 1


@pytest.mark.parametrize("change,status", [("foreign","ignored"),("unknown","missing"),("special","review"),
                                           ("multi","review"),("cut","review"),("unsafe","review")])
def test_safety(media, change, status, monkeypatch):
    if change == "foreign":
        monkeypatch.setattr(worker.emby, "variety_get", lambda path:[{"Id":"other"}])
    elif change == "unknown":
        del media.item["ParentIndexNumber"]
    elif change == "special":
        media.item["ParentIndexNumber"] = 0
    elif change == "multi":
        media.item["IndexNumberEnd"] = 7
    elif change == "cut":
        media.item["MediaSources"] = [{"RunTimeTicks":10**9},{"RunTimeTicks":10**10}]
    enqueue(media)
    with media.factory() as db:
        assert db.query(Job).one().status == status
    assert not media.requests


def test_edited_and_export_retry(media, monkeypatch, tmp_path):
    monkeypatch.setenv("MISAKA_EDITED_APPEND_URL", "https://fixture")
    monkeypatch.setenv("DANMU_EXPORT_ROOT", str(tmp_path))
    media.config.xml = True
    media.config.prefix = "/media"
    media.config.directory = str(tmp_path/"unavailable")
    with media.factory() as db:
        worker.configure(db, media.config)
        db.commit()
    enqueue(media)
    assert media.requests[0][3] == [dict(media.video,episodeIndex=6)]
    previous = list(media.entries)
    media.entries.append(dict(episodeId=106,episodeIndex=6,title="第6期"))
    with media.factory() as db:
        job = db.query(Job).one()
        assert job.status == "checking" and job.data["task"] == "task"
        worker.episode(db, job, media.config)
        assert job.status == "export_failed"
        (tmp_path/"unavailable").mkdir()
        worker.episode(db, job, media.config)
        assert job.status == "success" and job.data["result"]["count"] == 1
        worker.episode(db, job, media.config)
        assert "保留" in job.reason and len(media.requests) == 1
    assert media.entries[:5] == previous


@pytest.mark.parametrize("case", ["failed","timeout","zero","season","expired"])
def test_reconcile(media, case, monkeypatch):
    monkeypatch.setenv("MISAKA_EDITED_APPEND_URL", "https://fixture")
    if case == "expired":
        def expired(*a, **kw):
            raise worker.api.DanmuUpstreamError("expired", 410)
        monkeypatch.setattr(worker.api, "import_edited", expired)
    enqueue(media)
    with media.factory() as db:
        job = db.query(Job).one()
        if case == "expired":
            assert job.status == "missing" and job.data["choice"]["episodeId"] == "v6"
            media.video.update(episodeId="changed")
        else:
            media.entries.append(dict(episodeId=106,episodeIndex=6,title="第6期"))
        if case == "failed":
            monkeypatch.setattr(worker.api, "get_task", lambda i:{"status":"failed"})
        elif case == "timeout":
            job.data = dict(job.data, sent=(now()-timedelta(minutes=16)).isoformat())
            monkeypatch.setattr(worker.api, "get_task", lambda i:{"status":"pending"})
        elif case == "zero":
            media.comments.clear()
        elif case == "season":
            media.anime.update(season=1)
        worker.process(db, job, media.config, {})
        assert job.status == ("checking" if case in ("zero","season") else "review")
        if case == "timeout":
            assert job.data["reconciled"]["count"] == 1
        assert len(media.requests) <= 1


def test_candidates_and_binding(media):
    meta = dict(season=3, number=6, tmdb="12", names=["综艺"], years=["2026"], air="2026-10-10",
                seconds=100, title="第六期")
    def match(binding=None):
        return lookup(meta, binding or {}, None, media.config, [])
    assert match()[3]["episodeIndex"] == 6
    media.work["season"] = 2
    with pytest.raises(Review):
        match()
    media.work["season"] = 3
    media.video["title"] = "20261010"
    assert match()
    media.video["title"] = "第六期 20261011"
    with pytest.raises(Review):
        match()
    media.video["title"] = "第六期（上）"
    with pytest.raises(Review):
        match()
    meta["title"] = "第6期上"
    assert match()
    media.videos.append(dict(media.video,episodeId="other"))
    with pytest.raises(Review):
        match()
    assert not match({"provider":"tv","mediaId":"manual"})


def test_export(tmp_path, monkeypatch):
    monkeypatch.setenv("DANMU_EXPORT_ROOT", str(tmp_path))
    config = Variety(prefix="/media",directory=str(tmp_path))
    comments = [{"p":"10.51,1,255,tv","m":"<&{x}"}]
    xml = render(comments,"xml",100)
    assert ElementTree.fromstring(xml)[0].text == "<&{x}"
    ass = render(comments,"ass",100).decode()
    assert "0:00:10.51,0:00:16.51" in ass and "｛x｝" in ass
    path = mapped(config, "/media/节目.strm", "xml")
    assert publish(path,xml) == "已导出"
    assert "跳过" in publish(path,b"overwrite") and path.read_bytes() == xml
    (tmp_path/"link").symlink_to(tmp_path.parent, target_is_directory=True)
    for unsafe in ("/media/../x.mp4", "/media/link/x.mp4", "https://example/video"):
        with pytest.raises(ValueError):
            mapped(config,unsafe,"ass")
    with pytest.raises(ValueError):
        render(comments,"ass",2)


def test_preview_cancel_resume_confirm_summary(media, monkeypatch):
    c = client(media.factory)
    c.headers["X-Automation-Key"] = "admin"
    monkeypatch.setattr(worker.emby, "variety_page", lambda *a:{"Items":[media.item],"TotalRecordCount":1})
    with media.factory() as db:
        tg.configure(db, Telegram(enabled=True, chat="99"))
        db.commit()
    batch = c.post("/automation/preview?season=3").json()
    worker.tick()
    url = "/automation/list?view=scan"
    row = c.get(url).json()["rows"][0]
    action = f"/automation/job/{row['id']}"
    assert c.post(action, json={"action":"cancel"}).is_success
    worker.tick()
    detail = "/automation/list?view=preview&batch="+batch
    assert c.get(detail).json()["rows"][0]["status"] == "queued"
    assert c.post(action, json={"action":"resume"}).is_success
    worker.tick()
    worker.tick()
    assert c.get(detail).json()["rows"][0]["status"] == "matched"
    assert c.get(url).json()["rows"][0]["status"] == "ready"
    assert not media.requests
    assert c.post(action, json={"action":"start"}).is_success
    worker.tick()
    worker.tick()
    worker.tick()
    assert c.get(url).json()["rows"][0]["status"] == "done"
    history = c.get("/automation/list?view=telegram").json()
    assert history["total"] == 1 and "批量" in history["rows"][0]["message"]


def test_season_management_and_manual_priority(media):
    enqueue(media)
    c = client(media.factory)
    c.headers["X-Automation-Key"] = "admin"
    row = c.get("/automation/list?view=group").json()["rows"][0]
    assert row["total"] == row["review"] == 1
    url = "/automation/season/"+row["season_key"]
    assert c.put(url+"?expected=2",json={}).status_code == 409
    source = {"mediaId":"manual","provider":"tv"}
    assert c.put(url+"?expected=1",json=dict(source,paused=True)).is_success
    assert c.put(url+"?expected=1",json=source).is_success
    worker.tick()
    with media.factory() as db:
        assert db.query(VarietyBinding).one().data["mediaId"] == "manual"
        assert db.query(Job).one().status == "missing"
    assert not media.requests


def test_muted_rule_and_move_result(factory):
    with factory() as db:
        config = Telegram(enabled=True, chat="-3", muted=["quiet"])
        config.events["cd2_move"] = True
        tg.configure(db, config)
        for rule, message in [("quiet","已移入定时重试目录"), ("r","已保留"), ("r","已移入定时重试目录")]:
            record_upload_log(db,origin="rss",phase="upload",rule_id=rule,status="miss",detail=message)
        db.flush()
        tg.collect_cd2(db, read(db, "cursor"), now())
        assert db.query(Delivery).one().event == "cd2_move"


def test_recent_page_and_scheduling(media, monkeypatch):
    pages = []
    def page(parent, offset, since):
        pages.append(offset)
        date = "2000-01-01T00:00:00Z" if not offset else "2099-01-01T00:00:00Z"
        return {"Items":[dict(media.item, Id=str(offset), DateCreated=date)], "TotalRecordCount":2}
    monkeypatch.setattr(worker.emby, "variety_page", page)
    with media.factory() as db:
        batch = worker.scan(db, media.config, "missing")
        schedule = read(db, "schedule")
        for _ in range(2):
            worker.page(db, batch, schedule, media.config)
        assert pages == [0,1]
        assert db.query(Job).filter_by(kind="episode").one().item == "1"


def test_wire_contract_append_only(media, monkeypatch):
    """Exercise the real HTTP adapter against a fake service keyed by the search result."""
    adapter = worker.api
    monkeypatch.setenv("MISAKA_EDITED_APPEND_URL", "https://fixture")
    monkeypatch.setattr(adapter, "get_danmu_config", lambda:{"base_url":"https://fixture","api_key":"fixture"})
    monkeypatch.setattr(adapter, "import_edited", media.original_import)
    monkeypatch.setattr(adapter, "_danmu_request", ORIGINAL_REQUEST)
    previous = list(media.entries)
    calls = []

    def post(method, url, **kwargs):
        assert method == "POST" and url == "https://fixture/api/control/import/edited"
        body = kwargs["json"]
        calls.append(body)
        assert body["searchId"] == "search" and body["result_index"] == media.work["result_index"]
        assert body["tmdbId"] == "12" and media.work["season"] == media.anime["season"] == 3
        assert len(body["episodes"]) == 1
        video = body["episodes"][0]
        assert video["episodeId"] == "v6" and video["episodeIndex"] == 6
        media.entries.append(dict(video,episodeId=106))
        return SimpleNamespace(status_code=202, content=b"{}", json=lambda:{"taskId":"accepted"})

    monkeypatch.setattr(adapter.requests, "request", post)
    enqueue(media)
    with media.factory() as db:
        job = db.query(Job).one()
        assert job.status == "checking" and job.data["task"] == "accepted"
        job.due = now()
        db.commit()
    worker.tick()
    with media.factory() as db:
        assert db.query(Job).one().status == "success"
    assert len(calls) == 1 and media.entries[:5] == previous


def test_unauthorized_season_and_empty_results(media, monkeypatch):
    monkeypatch.setenv("MISAKA_EDITED_APPEND_URL", "https://fixture")
    del media.work["season"]
    enqueue(media)
    with media.factory() as db:
        job = db.query(Job).one()
        assert job.status == "review"
        media.work["season"] = 1
        worker.process(db, job, media.config, {})
        assert job.status == "review"
        media.work["season"] = 3
        media.videos.clear()
        worker.process(db, job, media.config, {})
        assert job.status == "missing" and job.due > now()+timedelta(minutes=29)
    assert not media.requests
