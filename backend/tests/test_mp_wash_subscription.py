"""MoviePilot 洗版 POST 结果记录与回查确认测试。"""
import asyncio
import os
import subprocess
import sys
import time
import textwrap

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services import mp_service as mp


class FakeResponse:
    def __init__(self, status_code=200, json_data=None, text=None, json_error=None):
        self.status_code = status_code
        self._json_data = {} if json_data is None else json_data
        self._json_error = json_error
        self.text = text if text is not None else ""

    def json(self):
        if self._json_error:
            raise self._json_error
        return self._json_data


def _mock_subscription_detail(monkeypatch, payload):
    monkeypatch.setattr(mp, "load_config", lambda: {"mp_host": "http://mp.test"})
    monkeypatch.setattr(mp, "get_mp_token", lambda: "test-token")
    monkeypatch.setattr(
        mp.requests,
        "get",
        lambda *args, **kwargs: FakeResponse(200, json_data=payload),
    )


def test_get_subscription_unwraps_success_data_envelope(monkeypatch):
    subscription = {"id": 513, "name": "喜人奇妙夜", "filter_groups": []}
    _mock_subscription_detail(
        monkeypatch,
        {"success": True, "message": "ok", "data": subscription},
    )

    assert mp.get_subscription(513) == subscription


def test_get_subscription_keeps_direct_subscription_response(monkeypatch):
    subscription = {"id": 513, "name": "喜人奇妙夜", "filter_groups": []}
    _mock_subscription_detail(monkeypatch, subscription)

    assert mp.get_subscription(513) == subscription


def test_new_subscription_writes_rule_when_detail_is_wrapped(monkeypatch):
    subscription = {
        "id": 513,
        "name": "喜人奇妙夜",
        "season": 1,
        "best_version": 0,
        "media_category": "综艺",
        "filter_groups": [],
    }
    _mock_subscription_detail(
        monkeypatch,
        {"success": True, "message": "ok", "data": subscription},
    )
    monkeypatch.setattr(mp, "get_mp_token", lambda: "test-token")
    monkeypatch.setattr(
        mp,
        "load_config",
        lambda: {
            "mp_host": "http://mp.test",
            "subscribe_schemes": [
                {
                    "name": "综艺",
                    "keywords": ["综艺"],
                    "filter_groups": ["追更综艺"],
                    "downloader": "qb网盘追更",
                    "sites": [1, 16],
                }
            ],
        },
    )
    put_requests = []

    def fake_put(url, json, headers, timeout):
        put_requests.append((url, json))
        return FakeResponse(200, json_data={"success": True, "message": "ok"})

    monkeypatch.setattr(mp.requests, "put", fake_put)
    monkeypatch.setattr(mp, "save_history", lambda *args, **kwargs: None)

    asyncio.run(
        mp.handle_new_subscription(
            {
                "id": 513,
                "name": "喜人奇妙夜",
                "tmdbid": 257161,
                "season": 1,
                "type": "tv",
                "category": "综艺",
                "total_episode": 23,
            }
        )
    )

    assert len(put_requests) == 1
    assert put_requests[0][0] == "http://mp.test/api/v1/subscribe/"
    assert put_requests[0][1]["id"] == 513
    assert put_requests[0][1]["filter_groups"] == ["追更综艺"]


def test_update_subscription_rejects_api_failure_with_http_200(monkeypatch):
    monkeypatch.setattr(mp, "load_config", lambda: {"mp_host": "http://mp.test"})
    monkeypatch.setattr(mp, "get_mp_token", lambda: "test-token")
    monkeypatch.setattr(
        mp.requests,
        "put",
        lambda *args, **kwargs: FakeResponse(
            200,
            json_data={"success": False, "message": "订阅不存在"},
        ),
    )

    assert mp.update_subscription({"id": 513, "filter_groups": ["追更综艺"]}) is False


def test_moviepilot_logs_reach_root_file_handler_under_uvicorn(tmp_path):
    log_path = tmp_path / "app.log"
    backend_dir = os.path.dirname(os.path.dirname(mp.__file__))
    script = textwrap.dedent(
        """
        import logging
        import logging.config
        import sys

        from uvicorn.config import LOGGING_CONFIG

        logging.config.dictConfig(LOGGING_CONFIG)
        root_logger = logging.getLogger()
        root_logger.setLevel(logging.INFO)
        handler = logging.FileHandler(sys.argv[1], encoding="utf-8")
        root_logger.addHandler(handler)

        from services import mp_service

        mp_service.logger.info("moviepilot-file-log-probe")
        handler.flush()
        root_logger.removeHandler(handler)
        handler.close()
        """
    )

    result = subprocess.run(
        [sys.executable, "-c", script, str(log_path)],
        cwd=backend_dir,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "moviepilot-file-log-probe" in log_path.read_text(encoding="utf-8")


def test_sanitize_response_body_redacts_nested_json_secrets():
    body = '{"success":false,"data":{"access_token":"abc","PASSWORD":"p"}}'
    safe = mp._sanitize_response_body(body)
    assert "abc" not in safe
    assert '"access_token": "[REDACTED]"' in safe
    assert '"PASSWORD": "[REDACTED]"' in safe


def test_sanitize_response_body_redacts_plain_text_secrets():
    safe = mp._sanitize_response_body("token=secret-value")
    assert "secret-value" not in safe
    assert safe == "token=[REDACTED]"


def test_sanitize_response_body_caps_total_length():
    safe = mp._sanitize_response_body("x" * 5000)
    assert safe.endswith("...[TRUNCATED]")
    assert len(safe) == 4096


def test_get_mp_token_reports_missing_configuration_without_login(monkeypatch):
    monkeypatch.setattr(mp, "load_config", lambda: {"mp_host": "http://mp"})
    calls = []
    monkeypatch.setattr(mp.requests, "post", lambda *args, **kwargs: calls.append(args))

    result = mp.get_mp_token()

    assert result.token is None
    assert result.error_code == "config_missing"
    assert calls == []


def test_get_mp_token_retries_transient_timeout_then_succeeds(monkeypatch):
    monkeypatch.setattr(
        mp,
        "load_config",
        lambda: {"mp_host": "http://mp", "mp_username": "u", "mp_password": "p"},
    )
    responses = iter([
        mp.requests.exceptions.Timeout("temporary timeout"),
        FakeResponse(200, {"access_token": "token"}, '{"access_token":"token"}'),
    ])
    calls = []

    def fake_post(*args, **kwargs):
        calls.append((args, kwargs))
        response = next(responses)
        if isinstance(response, Exception):
            raise response
        return response

    sleeps = []
    monkeypatch.setattr(mp.requests, "post", fake_post)
    monkeypatch.setattr(time, "sleep", lambda seconds: sleeps.append(seconds))

    result = mp.get_mp_token()

    assert result.token == "token"
    assert result.error_code is None
    assert len(calls) == 2
    assert sleeps == [1]


def test_get_mp_token_does_not_retry_unauthorized_login(monkeypatch):
    monkeypatch.setattr(
        mp,
        "load_config",
        lambda: {"mp_host": "http://mp", "mp_username": "u", "mp_password": "p"},
    )
    calls = []
    monkeypatch.setattr(
        mp.requests,
        "post",
        lambda *args, **kwargs: (calls.append((args, kwargs)) or FakeResponse(
            401, {"detail": "invalid"}, '{"detail":"invalid"}'
        )),
    )

    result = mp.get_mp_token()

    assert result.token is None
    assert result.error_code == "login_http_error"
    assert result.http_status == 401
    assert len(calls) == 1


def test_get_mp_token_rejects_success_response_without_token(monkeypatch):
    monkeypatch.setattr(
        mp,
        "load_config",
        lambda: {"mp_host": "http://mp", "mp_username": "u", "mp_password": "p"},
    )
    monkeypatch.setattr(
        mp.requests,
        "post",
        lambda *args, **kwargs: FakeResponse(200, {"success": True}, '{"success":true}'),
    )

    result = mp.get_mp_token()

    assert result.token is None
    assert result.error_code == "token_missing"
    assert result.http_status == 200


def test_get_mp_token_rejects_non_object_login_response(monkeypatch):
    monkeypatch.setattr(
        mp,
        "load_config",
        lambda: {"mp_host": "http://mp", "mp_username": "u", "mp_password": "p"},
    )
    monkeypatch.setattr(
        mp.requests,
        "post",
        lambda *args, **kwargs: FakeResponse(200, [], "[]"),
    )

    result = mp.get_mp_token()

    assert result.token is None
    assert result.error_code == "login_response_invalid"
    assert result.http_status == 200


def test_get_mp_token_retries_server_error_and_keeps_redacted_diagnostics(monkeypatch):
    monkeypatch.setattr(
        mp,
        "load_config",
        lambda: {"mp_host": "http://mp", "mp_username": "u", "mp_password": "p"},
    )
    calls = []
    monkeypatch.setattr(
        mp.requests,
        "post",
        lambda *args, **kwargs: (calls.append((args, kwargs)) or FakeResponse(
            503,
            {"access_token": "secret"},
            '{"access_token":"secret"}',
        )),
    )
    sleeps = []
    monkeypatch.setattr(time, "sleep", lambda seconds: sleeps.append(seconds))

    result = mp.get_mp_token()

    assert result.token is None
    assert result.error_code == "login_server_error"
    assert result.http_status == 503
    assert "secret" not in result.response_body
    assert len(calls) == 3
    assert sleeps == [1, 2]


def test_wash_subscription_result_has_safe_diagnostic_defaults():
    result = mp.WashSubscriptionResult(success=False)
    assert result.http_status is None
    assert result.response_body == ""
    assert result.error is None
    assert result.error_code is None
    assert result.verified_by_lookup is False
    assert result.subscription_id is None


def _configure_mp(monkeypatch):
    monkeypatch.setattr(mp, "load_config", lambda: {"mp_host": "http://mp"})
    monkeypatch.setattr(mp, "get_mp_token", lambda: "token")


def _wash_payload():
    return {
        "name": "地球超新鲜",
        "type": "电视剧",
        "tmdbid": 296202,
        "season": 2,
        "best_version": 1,
        "best_version_full": 1,
    }


def _matching_subscription(**overrides):
    item = {
        "id": 485,
        "name": "地球超新鲜",
        "type": "电视剧",
        "tmdbid": 296202,
        "season": 2,
        "best_version": 1,
        "best_version_full": 1,
        "state": "R",
    }
    item.update(overrides)
    return item


def test_add_wash_subscription_explicit_success_does_not_lookup(monkeypatch):
    _configure_mp(monkeypatch)
    monkeypatch.setattr(
        mp.requests,
        "post",
        lambda *args, **kwargs: FakeResponse(
            200, {"success": True}, '{"success":true}'
        ),
    )
    get_calls = []
    monkeypatch.setattr(mp.requests, "get", lambda *a, **k: get_calls.append((a, k)))

    result = mp.add_wash_subscription(_wash_payload())

    assert result.success is True
    assert result.http_status == 200
    assert result.response_body == '{"success": true}'
    assert result.verified_by_lookup is False
    assert get_calls == []


def test_add_wash_subscription_keeps_auth_configuration_error_distinct(monkeypatch):
    monkeypatch.setattr(mp, "load_config", lambda: {})
    post_calls = []
    monkeypatch.setattr(mp.requests, "post", lambda *args, **kwargs: post_calls.append(args))

    result = mp.add_wash_subscription(_wash_payload())

    assert result.success is False
    assert result.error == "config_missing"
    assert post_calls == []


def test_add_wash_subscription_does_not_post_when_login_temporarily_fails(monkeypatch):
    monkeypatch.setattr(mp, "load_config", lambda: {"mp_host": "http://mp"})
    monkeypatch.setattr(
        mp,
        "get_mp_token",
        lambda: mp.MPTokenResult(
            error_code="login_timeout",
            response_body="temporary timeout",
        ),
    )
    post_calls = []
    monkeypatch.setattr(mp.requests, "post", lambda *args, **kwargs: post_calls.append(args))

    result = mp.add_wash_subscription(_wash_payload())

    assert result.success is False
    assert result.error == "login_timeout"
    assert result.response_body == "temporary timeout"
    assert post_calls == []


def test_add_wash_subscription_refreshes_token_once_after_unauthorized(monkeypatch):
    _configure_mp(monkeypatch)
    tokens = iter([mp.MPTokenResult(token="old"), mp.MPTokenResult(token="new")])
    monkeypatch.setattr(mp, "get_mp_token", lambda: next(tokens))
    responses = iter([
        FakeResponse(401, {"detail": "expired"}, '{"detail":"expired"}'),
        FakeResponse(200, {"success": True}, '{"success":true}'),
    ])
    calls = []

    def fake_post(*args, **kwargs):
        calls.append((args, kwargs))
        return next(responses)

    monkeypatch.setattr(mp.requests, "post", fake_post)

    result = mp.add_wash_subscription(_wash_payload())

    assert result.success is True
    assert len(calls) == 2
    assert calls[0][1]["headers"]["Authorization"] == "Bearer old"
    assert calls[1][1]["headers"]["Authorization"] == "Bearer new"


def test_add_wash_subscription_does_not_loop_after_second_unauthorized(monkeypatch):
    _configure_mp(monkeypatch)
    tokens = iter([mp.MPTokenResult(token="old"), mp.MPTokenResult(token="new")])
    monkeypatch.setattr(mp, "get_mp_token", lambda: next(tokens))
    responses = iter([
        FakeResponse(401, {"detail": "expired"}, '{"detail":"expired"}'),
        FakeResponse(401, {"detail": "expired"}, '{"detail":"expired"}'),
    ])
    calls = []
    monkeypatch.setattr(
        mp.requests,
        "post",
        lambda *args, **kwargs: (calls.append((args, kwargs)) or next(responses)),
    )
    monkeypatch.setattr(mp.requests, "get", lambda *args, **kwargs: FakeResponse(404, text="not found"))

    result = mp.add_wash_subscription(_wash_payload())

    assert result.success is False
    assert len(calls) == 2
    assert "HTTP 401" in (result.error or "")


def test_add_wash_subscription_unknown_200_is_confirmed_by_lookup(monkeypatch):
    _configure_mp(monkeypatch)
    monkeypatch.setattr(
        mp.requests,
        "post",
        lambda *args, **kwargs: FakeResponse(200, {"id": 485}, '{"id":485}'),
    )
    monkeypatch.setattr(
        mp.requests,
        "get",
        lambda *args, **kwargs: FakeResponse(200, _matching_subscription()),
    )

    result = mp.add_wash_subscription(_wash_payload())

    assert result.success is True
    assert result.http_status == 200
    assert result.verified_by_lookup is True
    assert result.subscription_id == 485


def test_add_wash_subscription_non_2xx_is_confirmed_by_list_fallback(monkeypatch):
    _configure_mp(monkeypatch)
    monkeypatch.setattr(
        mp.requests,
        "post",
        lambda *args, **kwargs: FakeResponse(
            502, {"message": "bad gateway"}, "bad gateway"
        ),
    )
    responses = iter([
        FakeResponse(404, text="not found"),
        FakeResponse(200, [_matching_subscription()]),
    ])
    monkeypatch.setattr(mp.requests, "get", lambda *args, **kwargs: next(responses))

    result = mp.add_wash_subscription(_wash_payload())

    assert result.success is True
    assert result.http_status == 502
    assert result.response_body == "bad gateway"
    assert result.verified_by_lookup is True
    assert result.subscription_id == 485


def test_false_code_is_not_treated_as_numeric_zero_success(monkeypatch):
    _configure_mp(monkeypatch)
    monkeypatch.setattr(
        mp.requests,
        "post",
        lambda *args, **kwargs: FakeResponse(
            200, {"success": False, "code": False},
            '{"success":false,"code":false}',
        ),
    )
    normal = _matching_subscription(best_version=0, best_version_full=0)
    monkeypatch.setattr(mp.requests, "get", lambda *a, **k: FakeResponse(200, normal))

    result = mp.add_wash_subscription(_wash_payload())

    assert result.success is False
    assert result.verified_by_lookup is False


def test_lookup_does_not_accept_normal_tracking_subscription(monkeypatch):
    _configure_mp(monkeypatch)
    monkeypatch.setattr(
        mp.requests,
        "post",
        lambda *args, **kwargs: FakeResponse(
            200, {"success": False}, '{"success":false}'
        ),
    )
    normal = _matching_subscription(best_version=0, best_version_full=0)
    monkeypatch.setattr(mp.requests, "get", lambda *a, **k: FakeResponse(200, normal))

    result = mp.add_wash_subscription(_wash_payload())

    assert result.success is False
    assert result.verified_by_lookup is False
    assert result.subscription_id is None
    assert "未找到匹配的洗版订阅" in result.error


def test_lookup_rejects_wrong_season_and_wrong_tmdb(monkeypatch):
    _configure_mp(monkeypatch)
    monkeypatch.setattr(
        mp.requests,
        "post",
        lambda *args, **kwargs: FakeResponse(500, text="failed"),
    )
    responses = iter([
        FakeResponse(200, _matching_subscription(season=1)),
        FakeResponse(200, [_matching_subscription(tmdbid=131040)]),
    ])
    monkeypatch.setattr(mp.requests, "get", lambda *a, **k: next(responses))

    result = mp.add_wash_subscription(_wash_payload())

    assert result.success is False
    assert result.http_status == 500
    assert result.verified_by_lookup is False


def test_post_exception_can_be_confirmed_by_lookup(monkeypatch):
    _configure_mp(monkeypatch)

    def raise_timeout(*args, **kwargs):
        raise mp.requests.exceptions.Timeout("response lost")

    monkeypatch.setattr(mp.requests, "post", raise_timeout)
    monkeypatch.setattr(
        mp.requests,
        "get",
        lambda *a, **k: FakeResponse(200, {"data": _matching_subscription()}),
    )

    result = mp.add_wash_subscription(_wash_payload())

    assert result.success is True
    assert result.http_status is None
    assert result.verified_by_lookup is True
    assert "Timeout" in result.error


def _configure_wash_process(monkeypatch):
    scheme = {
        "name": "综艺",
        "active": True,
        "keywords": ["综艺"],
        "filter_groups": ["综艺洗版"],
        "downloader": "qb完结",
        "quality": "WEB-DL",
        "sites": [1, 16],
    }
    monkeypatch.setattr(mp, "load_config", lambda: {"wash_schemes": [scheme]})
    monkeypatch.setattr(mp, "_find_best_scheme", lambda *args, **kwargs: scheme)


def test_run_wash_process_saves_lookup_confirmed_http_diagnostics(monkeypatch):
    _configure_wash_process(monkeypatch)
    result = mp.WashSubscriptionResult(
        success=True,
        http_status=200,
        response_body='{"id": 485}',
        error="POST 未明确成功: HTTP 200",
        verified_by_lookup=True,
        subscription_id=485,
    )
    monkeypatch.setattr(mp, "add_wash_subscription", lambda payload: result)
    saved = {}
    monkeypatch.setattr(
        mp,
        "save_history",
        lambda name, season, tmdb_id, status, msg, details, wash_type="complete": saved.update(
            name=name,
            season=season,
            tmdb_id=tmdb_id,
            status=status,
            message=msg,
            details=details,
            wash_type=wash_type,
        ),
    )

    asyncio.run(mp.run_wash_process({
        "name": "地球超新鲜",
        "tmdbid": 296202,
        "season": 2,
        "type": "电视剧",
        "year": 2025,
        "category": "综艺",
    }))

    assert saved["status"] == "success"
    assert saved["message"] == "洗版订阅已创建（回查确认）"
    assert saved["wash_type"] == "complete"
    assert saved["details"]["scheme"] == "综艺"
    assert saved["details"]["http_status"] == 200
    assert saved["details"]["response_body"] == '{"id": 485}'
    assert saved["details"]["error"] == "POST 未明确成功: HTTP 200"
    assert saved["details"]["verified_by_lookup"] is True
    assert saved["details"]["subscription_id"] == 485


def test_run_wash_process_saves_final_failure_diagnostics(monkeypatch):
    _configure_wash_process(monkeypatch)
    result = mp.WashSubscriptionResult(
        success=False,
        http_status=502,
        response_body="bad gateway",
        error="未找到匹配的洗版订阅",
    )
    monkeypatch.setattr(mp, "add_wash_subscription", lambda payload: result)
    saved = {}
    monkeypatch.setattr(
        mp,
        "save_history",
        lambda name, season, tmdb_id, status, msg, details, wash_type="complete": saved.update(
            status=status,
            message=msg,
            details=details,
            wash_type=wash_type,
        ),
    )

    asyncio.run(mp.run_wash_process({
        "name": "地球超新鲜",
        "tmdbid": 296202,
        "season": 2,
        "type": "电视剧",
        "year": 2025,
        "category": "综艺",
    }))

    assert saved["status"] == "failed"
    assert saved["message"] == "洗版API请求失败"
    assert saved["details"]["http_status"] == 502
    assert saved["details"]["response_body"] == "bad gateway"
    assert saved["details"]["error"] == "未找到匹配的洗版订阅"
    assert saved["details"]["verified_by_lookup"] is False


def test_run_wash_process_saves_auth_error_code(monkeypatch):
    _configure_wash_process(monkeypatch)
    result = mp.WashSubscriptionResult(
        success=False,
        error="login_timeout",
        error_code="login_timeout",
        response_body="temporary timeout",
    )
    monkeypatch.setattr(mp, "add_wash_subscription", lambda payload: result)
    saved = {}
    monkeypatch.setattr(
        mp,
        "save_history",
        lambda name, season, tmdb_id, status, msg, details, wash_type="complete": saved.update(
            status=status,
            message=msg,
            details=details,
            wash_type=wash_type,
        ),
    )

    asyncio.run(mp.run_wash_process({
        "name": "地球超新鲜",
        "tmdbid": 296202,
        "season": 2,
        "type": "电视剧",
        "year": 2025,
        "category": "综艺",
    }))

    assert saved["message"] == "MoviePilot 登录超时"
    assert saved["details"]["error_code"] == "login_timeout"
