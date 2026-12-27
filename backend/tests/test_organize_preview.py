import pytest

from services import task_flow_service as flow


SHOW = "测试(2026) {tmdb=123}"


@pytest.fixture
def preview(monkeypatch):
    monkeypatch.setattr(flow, "load_config", lambda: {"cd2_media_dir": "/库", "cd2_organized_dir": "/源"})
    monkeypatch.setattr(flow, "_drain_pending_tasks_for_show", lambda *_: pytest.fail("预览不能执行历史任务"))

    def run(source, media, category="国产剧", total=3, ongoing=False):
        tree = {}
        for base, seasons in [("/库", media), ("/源", source)]:
            year = f"{base}/{category.strip()}/2026"
            tree[year] = [{"name": SHOW, "isDirectory": True}] if seasons else []
            path = f"{year}/{SHOW}"
            tree[path] = []
            for folder, names in seasons.items():
                tree[path].append({"name": folder, "isDirectory": True})
                tree[f"{path}/{folder}"] = [{"name": f"{n}.mkv", "size": 10} for n in names]

        class ReadOnly:
            def get_sub_files(self, path, **kwargs):
                return tree[path]

        monkeypatch.setattr(flow, "get_cd2_client", ReadOnly)
        monkeypatch.setattr(flow, "get_tv_details", lambda _: {
            "seasons": [{"season_number": 1, "episode_count": total}],
            "next_episode_to_air": {"season_number": 1} if ongoing else None,
        })
        result = flow.auto_process_show(SHOW, category=category)
        assert result["stage"] == "preview" and result["task_id"] is None
        return result["details"]["plan"]
    return run


def test_never_combine_versions_or_count_duplicates(preview):
    rows = preview({"Season 1": ["E01-ADWeb", "E02-ADWeb", "E03-HHWEB", "E03-HHWEB"]}, {})
    assert len(rows) == 2
    assert rows[0]["missing"] == ["E03"]
    assert rows[1]["missing"] == ["E01", "E02"]
    assert rows[1]["action"] == "人工确认"


def test_replace_only_matching_incomplete_version(preview):
    rows = preview({"Season 1-ADWeb": ["E01-E03"]},
                   {"Season 1-ADWeb": ["E01"], "Season 1-HHWEB": ["E01-E03"]})
    assert [r["action"] for r in rows] == ["建议替换", "保留"]
    assert rows[0]["add"] == ["E02", "E03"]


@pytest.mark.parametrize("names,total,ongoing,action", [
    (["E01", "E03"], 3, False, "等待补全"),
    (["E01-E03"], 3, False, "建议入库"),
    (["E01-E03"], 3, True, "等待完结"),
    (["E01-E03"], 0, False, "人工确认"),
    (["E01-E03", "花絮"], 3, False, "人工确认"),
    (["S02E01-E03"], 3, False, "人工确认"),
])
def test_drama(preview, names, total, ongoing, action):
    assert preview({"Season 1-ADWeb": names}, {}, total=total, ongoing=ongoing)[0]["action"] == action


def test_variety_preserves_extras_and_other_seasons(preview):
    rows = preview({"Season 1": ["第一期上", "第一期下"]},
                   {"Season 1": ["第一期上", "第一期加更"], "Season 2": ["第1期"]}, "综艺")
    assert rows[0]["action"] == "建议补入"
    assert rows[0]["add"] == ["第1期下"]
    assert rows[0]["keep"] == ["第1期加更"]
    assert rows[1]["action"] == "保留"


def test_no_whole_show_delete_even_when_both_incomplete(preview):
    rows = preview({"Season 1": ["E01"]}, {"Season 1": ["E02"]}, "综艺")
    assert rows[0]["keep"] == ["E02"]
    assert rows[0]["action"] == "建议补入"


def test_specials_and_unidentified_content(preview):
    rows = preview({"Season 0": ["E01"], "Season 1": ["收官宴"]}, {}, "综艺")
    assert [r["action"] for r in rows] == ["保留", "人工确认"]


def test_scan_uses_directory_category_and_records_preview(monkeypatch, preview):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from models import ScheduledTask, ScanRunLog
    from services import scheduler_service as scheduler

    engine = create_engine("sqlite://")
    ScheduledTask.__table__.create(engine)
    ScanRunLog.__table__.create(engine)
    root = "/源/综艺/2026"
    with Session(engine) as db:
        db.add(ScheduledTask(id=1, directory_path=root, cron_expression="0 1 * * *"))
        db.commit()

    class Scan:
        def get_sub_files(self, path):
            assert path == root
            return [{"name": SHOW, "isDirectory": True, "fullPathName": f"{path}/{SHOW}"}]

    expected = preview({"Season 1": ["第1期下"]}, {}, "综艺")
    monkeypatch.setattr(scheduler, "_get_db", lambda: Session(engine))
    monkeypatch.setattr(scheduler, "get_cd2_client", Scan)
    monkeypatch.setattr(flow, "resolve_category", lambda _: "其他")
    scheduler.execute_scan(1, "CRON")
    with Session(engine) as db:
        item = db.query(ScanRunLog).one().details["items"][0]
        assert item["stage"] == "preview"
        assert item["plan"] == expected


def test_preview_endpoint_cannot_execute_other_categories(preview):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routers.organize_router import router

    expected = preview({"Season 1": ["第1期下"]}, {}, "综艺")
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    payload = {"torrent_name": SHOW, "category": "综艺"}
    response = client.post("/organize/preview", json=payload)
    assert response.status_code == 200
    assert response.json()["details"]["plan"] == expected
    payload["category"] = "其他"
    assert client.post("/organize/preview", json=payload).status_code == 400


def test_resolution_is_not_an_episode_range(preview):
    row = preview({"Season 1": ["S01E01-1080p-ADWeb"]}, {})[0]
    assert row["source"] == ["E01"]


def test_unknown_folders_never_merge_into_a_complete_version(preview):
    rows = preview({"Season 1 版本甲": ["E01"], "Season 1 版本乙": ["E02", "E03"]}, {})
    assert len(rows) == 2
    assert all(row["action"] == "等待补全" for row in rows)


def test_no_implicit_cross_version_replacement(preview):
    rows = preview({"Season 1": ["E01-E03"]}, {"Season 1": ["E01"]})
    assert rows[0]["action"] == "人工确认"


def test_conflict_identifies_the_actual_files(preview):
    row = preview({"Season 1-ADWeb": ["E01", "E02新版", "E03"]},
                  {"Season 1-ADWeb": ["E01", "E02旧版", "E03"]})[0]
    assert row["action"] == "人工确认"
    assert row["conflicts"] == ["E02"]
    assert row["source_files"] == ["E01.mkv", "E02新版.mkv", "E03.mkv"]
    assert "E02旧版.mkv" in row["media_files"]


def test_variety_distinguishes_editions_without_tmdb(preview):
    rows = preview({"Season 1": ["第十二期会员加更", "第12期纯享", "第12期下"]},
                   {"Season 1": ["第12期上"]}, "综艺", total=0)
    assert set(rows[0]["add"]) == {"第12期会员加更", "第12期纯享", "第12期下"}
    assert rows[0]["keep"] == ["第12期上"]


def test_category_whitespace_never_bypasses_preview(preview):
    rows = preview({"Season 1": ["E01"]}, {}, "国产剧 ")
    assert rows[0]["action"] == "等待补全"
