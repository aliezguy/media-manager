"""RSS site detail parsing and MoviePilot credential lookup tests."""
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services import rss_detail_service
from services import mp_service


AUDIENCES_FREE_HTML = """
<html><head><title>Audiences :: 种子详情</title></head><body>
<h1 id="top">Star Detective Precure S01E34
  <b>[<font class="free">免费</font>]</b>
  剩余时间：<b><span title="2026-09-23 08:45:17">23时24分</span></b>
</h1>
<table id="detailsTable"><tr><td class="rowhead">大小：</td><td>1.38 GiB</td></tr></table>
</body></html>
"""


def test_parse_audiences_free_marker_and_expiry():
    result = rss_detail_service.parse_detail_page(
        AUDIENCES_FREE_HTML,
        now=datetime(2026, 9, 22, 9, 0, tzinfo=timezone(timedelta(hours=8))),
    )

    assert result["free_info"] == {
        "status": "free",
        "free_until": "2026-09-23T08:45:17+08:00",
        "remaining_seconds": 85517,
        "discount_percent": 100,
        "download_factor": None,
        "source": "mp_detail",
    }
    assert result["size_text"] == "1.38 GiB"
    assert result["recognized"] is True


def test_parse_detail_page_extracts_swarm_counts():
    result = rss_detail_service.parse_detail_page(
        """
        <html><body>
        <h1 id='top'>Example 1080p</h1>
        <table id='detailsTable'>
          <tr><td class='rowhead'>做种</td><td><a>12</a></td></tr>
          <tr><td class='rowhead'>下载</td><td>3</td></tr>
          <tr><td class='rowhead'>完成</td><td>45</td></tr>
        </table>
        </body></html>
        """
    )

    assert result["swarm_info"] == {
        "seeders": 12,
        "leechers": 3,
        "completed": 45,
        "source": "mp_detail",
    }


def test_parse_detail_page_extracts_swarm_counts_from_two_pairs_in_one_row():
    result = rss_detail_service.parse_detail_page(
        """
        <html><body><h1 id='top'>Example</h1>
        <table id='detailsTable'><tr>
          <td class='rowhead'>做种数</td><td>12</td>
          <td class='rowhead'>下载数</td><td>3</td>
        </tr></table></body></html>
        """
    )

    assert result["swarm_info"]["seeders"] == 12
    assert result["swarm_info"]["leechers"] == 3


def test_parse_detail_page_extracts_swarm_counts_from_audiences_header_nodes():
    result = rss_detail_service.parse_detail_page(
        """
        <html><body><h1 id='top'>Example</h1>
        <div>
          <span id='seeders' title='做种'><span>72</span></span>
          <span id='leechers' title='下载'><span>92</span></span>
          <a title='完成'><span>80</span></a>
        </div>
        </body></html>
        """
    )

    assert result["swarm_info"] == {
        "seeders": 72,
        "leechers": 92,
        "completed": 80,
        "source": "mp_detail",
    }


def test_parse_hhan_detail_page_extracts_seeder_count():
    result = rss_detail_service.parse_detail_page(
        "<html><head><title>HHCLUB :: 种子详情</title></head><body>"
        "<div id='seeder-count'>114个做种者</div>"
        "<div id='leecher-count'>0个下载者</div>"
        "</body></html>"
    )

    assert result["swarm_info"]["seeders"] == 114
    assert result["swarm_info"]["leechers"] == 0


def test_parse_login_or_cloudflare_page_stays_unknown():
    result = rss_detail_service.parse_detail_page(
        "<title>Just a moment...</title><p>Enable JavaScript and cookies</p>"
    )

    assert result["recognized"] is False
    assert result["free_info"]["status"] == "unknown"


def test_parse_detail_page_defaults_missing_free_marker_to_one_x():
    result = rss_detail_service.parse_detail_page(
        "<html><head><title>Tracker detail</title></head>"
        "<body><h1 id='top'>Unclear release</h1><p>大小：1.2 GiB</p></body></html>"
    )

    assert result["free_info"]["status"] == "not_free"
    assert result["free_info"]["download_factor"] == 1.0
    assert result["free_info"]["discount_percent"] == 0
    assert result["detail_reason"] == "default_download_factor"


def test_parse_hhan_detail_title_defaults_missing_free_marker_to_one_x():
    result = rss_detail_service.parse_detail_page(
        "<html><head><title>HHCLUB :: 种子详情 - Powered by NexusPHP</title></head>"
        "<body><p>大小：1.2 GiB</p></body></html>"
    )

    assert result["free_info"]["status"] == "not_free"
    assert result["free_info"]["download_factor"] == 1.0


@pytest.mark.parametrize(
    ("factor_text", "expected_factor"),
    [("[ 50% ]", 0.5), ("[1x]", 1.0), ("[ 2X ]", 2.0)],
)
def test_parse_download_factor_without_mistaking_it_for_free(
    factor_text, expected_factor
):
    result = rss_detail_service.parse_detail_page(
        f"<html><body><div class='torrent-detail-title-bar'>Release {factor_text}</div>"
        "<div class='details-page-scroller'>大小：1.2 GiB</div></body></html>"
    )

    assert result["free_info"]["status"] == "not_free"
    assert result["free_info"]["download_factor"] == expected_factor
    assert result["detail_reason"] == "download_factor"
    assert result["recognized"] is True


def test_parse_generic_tracker_page_records_unavailable_detail_reason():
    result = rss_detail_service.parse_detail_page(
        "<html><head><title>Audiences - Powered by NexusPHP</title></head>"
        "<body><p>欢迎访问</p></body></html>"
    )

    assert result["recognized"] is False
    assert result["free_info"]["status"] == "unknown"
    assert result["detail_reason"] == "detail_page_unavailable"


def test_fetch_detail_metadata_records_bounded_redacted_unknown_evidence(monkeypatch):
    rss_detail_service.clear_detail_cache()
    monkeypatch.setattr(
        mp_service,
        "get_mp_site_credentials",
        lambda detail_url: {
            "site_id": 1,
            "domain": "audiences.me",
            "cookie": "cookie-secret",
            "ua": "ua-secret",
        },
    )
    body = "<p>Unknown</p>" + (
        " Cookie: cookie-secret token=token-secret" * 100
    )
    monkeypatch.setattr(
        rss_detail_service.requests,
        "get",
        lambda *args, **kwargs: FakeResponse(text=body),
    )

    result = rss_detail_service.fetch_detail_metadata(
        "https://audiences.me/details.php?id=unknown"
    )

    detail_fetch = result["detail_fetch"]
    assert detail_fetch["status"] == "unknown"
    assert detail_fetch["reason"] == "detail_page_unavailable"
    assert len(detail_fetch["response_excerpt"]) <= 500
    assert "cookie-secret" not in detail_fetch["response_excerpt"]
    assert "token-secret" not in detail_fetch["response_excerpt"]


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text="", url="https://audiences.me/details.php?id=1"):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.content = text.encode("utf-8")
        self.url = url
        self.headers = {}

    def json(self):
        return self._payload


def test_get_mp_site_credentials_matches_domain_without_logging_cookie(monkeypatch):
    mp_service.clear_mp_site_credentials_cache()
    observed = {}
    monkeypatch.setattr(
        mp_service,
        "get_mp_token",
        lambda: mp_service.MPTokenResult(token="mp-token"),
    )

    def fake_get(url, **kwargs):
        observed.update(url=url, kwargs=kwargs)
        return FakeResponse(
            payload={
                "data": [
                    {
                        "id": 1,
                        "name": "观众",
                        "domain": "audiences.me",
                        "cookie": "cookie-secret",
                        "ua": "ua-secret",
                    }
                ]
            }
        )

    monkeypatch.setattr(mp_service.requests, "get", fake_get)

    credentials = mp_service.get_mp_site_credentials(
        "https://audiences.me/details.php?id=1"
    )

    assert credentials == {
        "site_id": 1,
        "domain": "audiences.me",
        "cookie": "cookie-secret",
        "ua": "ua-secret",
    }
    assert observed["kwargs"]["headers"] == {"Authorization": "Bearer mp-token"}


def test_get_mp_site_credentials_reuses_site_record_cache(monkeypatch):
    mp_service.clear_mp_site_credentials_cache()
    calls = []
    monkeypatch.setattr(
        mp_service,
        "get_mp_token",
        lambda: mp_service.MPTokenResult(token="mp-token"),
    )

    def fake_get(url, **kwargs):
        calls.append(url)
        return FakeResponse(
            payload=[
                {
                    "id": 1,
                    "domain": "audiences.me",
                    "cookie": "cookie-secret",
                    "ua": "ua-secret",
                }
            ]
        )

    monkeypatch.setattr(mp_service.requests, "get", fake_get)

    first = mp_service.get_mp_site_credentials("https://audiences.me/details/1")
    second = mp_service.get_mp_site_credentials("https://audiences.me/details/2")

    assert first == second
    assert len(calls) == 1


def test_get_mp_site_credentials_uses_persistent_cache_before_mp(monkeypatch):
    mp_service.clear_mp_site_credentials_cache()
    persisted = {
        "site_id": 1,
        "domain": "audiences.me",
        "cookie": "persisted-cookie",
        "ua": "persisted-ua",
    }
    monkeypatch.setattr(mp_service, "_load_persisted_site_credentials", lambda domain: persisted)
    monkeypatch.setattr(
        mp_service,
        "get_mp_token",
        lambda: pytest.fail("persistent Cookie 命中时不应请求 MoviePilot"),
    )

    credentials = mp_service.get_mp_site_credentials("https://audiences.me/details/3")

    assert credentials == persisted


def test_get_mp_site_credentials_persists_cookie_returned_by_mp(monkeypatch):
    mp_service.clear_mp_site_credentials_cache()
    saved = []
    monkeypatch.setattr(mp_service, "_load_persisted_site_credentials", lambda domain: None)
    monkeypatch.setattr(
        mp_service,
        "_save_persisted_site_credentials",
        lambda credentials: saved.append(credentials.copy()),
    )
    monkeypatch.setattr(
        mp_service,
        "get_mp_token",
        lambda: mp_service.MPTokenResult(token="mp-token"),
    )
    monkeypatch.setattr(
        mp_service.requests,
        "get",
        lambda *args, **kwargs: FakeResponse(
            payload=[
                {
                    "id": 1,
                    "domain": "audiences.me",
                    "cookie": "fresh-cookie",
                    "ua": "fresh-ua",
                }
            ]
        ),
    )

    credentials = mp_service.get_mp_site_credentials("https://audiences.me/details/4")

    assert credentials["cookie"] == "fresh-cookie"
    assert saved == [credentials]


def test_site_cookie_persistence_encrypts_cookie_value(monkeypatch):
    monkeypatch.setattr(
        mp_service,
        "load_config",
        lambda: {"mp_host": "http://mp", "mp_username": "user", "db_password": "db"},
    )

    encrypted = mp_service._encrypt_site_cookie("cookie-secret")

    assert encrypted
    assert encrypted != "cookie-secret"
    assert mp_service._decrypt_site_cookie(encrypted) == "cookie-secret"


def test_fetch_detail_metadata_uses_mp_cookie_and_hides_it_from_result(monkeypatch):
    rss_detail_service.clear_detail_cache()
    monkeypatch.setattr(
        mp_service,
        "get_mp_site_credentials",
        lambda detail_url: {
            "site_id": 1,
            "domain": "audiences.me",
            "cookie": "cookie-secret",
            "ua": "ua-secret",
        },
    )
    observed = {}

    def fake_get(url, **kwargs):
        observed.update(url=url, kwargs=kwargs)
        return FakeResponse(text=AUDIENCES_FREE_HTML)

    monkeypatch.setattr(rss_detail_service.requests, "get", fake_get)

    result = rss_detail_service.fetch_detail_metadata(
        "https://audiences.me/details.php?id=1"
    )

    assert result["detail_fetch"]["status"] == "ok"
    assert result["detail_fetch"]["http_status"] == 200
    assert "cookie-secret" not in str(result)
    assert "ua-secret" not in str(result)
    assert observed["kwargs"]["headers"] == {
        "User-Agent": "ua-secret",
        "Cookie": "cookie-secret",
    }


def test_fetch_detail_metadata_does_not_treat_login_page_as_free(monkeypatch):
    rss_detail_service.clear_detail_cache()
    monkeypatch.setattr(
        mp_service,
        "get_mp_site_credentials",
        lambda detail_url, **kwargs: {
            "site_id": 1,
            "domain": "audiences.me",
            "cookie": "cookie-secret",
            "ua": "ua-secret",
        },
    )
    monkeypatch.setattr(
        rss_detail_service.requests,
        "get",
        lambda *args, **kwargs: FakeResponse(
            text="<title>登录</title><p>请先登录</p>",
            url="https://audiences.me/login.php?returnto=details.php?id=1",
        ),
    )

    result = rss_detail_service.fetch_detail_metadata(
        "https://audiences.me/details.php?id=1"
    )

    assert result["recognized"] is False
    assert result["free_info"]["status"] == "unknown"
    assert result["detail_fetch"]["error"] == "detail_login_or_challenge"


def test_fetch_detail_metadata_refreshes_credentials_when_cached_cookie_redirects_to_login(monkeypatch):
    rss_detail_service.clear_detail_cache()
    credential_calls = []

    def fake_credentials(detail_url, force_refresh=False):
        credential_calls.append(force_refresh)
        return {
            "site_id": 1,
            "domain": "audiences.me",
            "cookie": "cookie-secret",
            "ua": "ua-secret",
        }

    responses = iter(
        [
            FakeResponse(
                text="<title>登录</title>",
                url="https://audiences.me/login.php?returnto=details.php?id=2",
            ),
            FakeResponse(text=AUDIENCES_FREE_HTML),
        ]
    )
    monkeypatch.setattr(mp_service, "get_mp_site_credentials", fake_credentials)
    monkeypatch.setattr(mp_service, "invalidate_mp_site_cookie", lambda *args: None)
    monkeypatch.setattr(
        rss_detail_service.requests,
        "get",
        lambda *args, **kwargs: next(responses),
    )

    result = rss_detail_service.fetch_detail_metadata(
        "https://audiences.me/details.php?id=2"
    )

    assert credential_calls == [False, True]
    assert result["detail_fetch"]["status"] == "ok"


def test_fetch_detail_metadata_does_not_cache_missing_credentials(monkeypatch):
    rss_detail_service.clear_detail_cache()
    credential_calls = []
    credentials = iter([None, {
        "site_id": 1,
        "domain": "audiences.me",
        "cookie": "cookie-secret",
        "ua": "ua-secret",
    }])
    monkeypatch.setattr(
        mp_service,
        "get_mp_site_credentials",
        lambda detail_url, **kwargs: credential_calls.append(True) or next(credentials),
    )
    monkeypatch.setattr(
        rss_detail_service.requests,
        "get",
        lambda *args, **kwargs: FakeResponse(text=AUDIENCES_FREE_HTML),
    )

    first = rss_detail_service.fetch_detail_metadata(
        "https://audiences.me/details.php?id=missing-credentials"
    )
    second = rss_detail_service.fetch_detail_metadata(
        "https://audiences.me/details.php?id=missing-credentials"
    )

    assert first["detail_fetch"]["reason"] == "mp_site_credentials_missing"
    assert second["detail_fetch"]["status"] == "ok"
    assert len(credential_calls) == 2


def test_fetch_detail_metadata_refreshes_credentials_once_after_403(monkeypatch):
    rss_detail_service.clear_detail_cache()
    credential_calls = []

    def fake_credentials(detail_url, force_refresh=False):
        credential_calls.append(force_refresh)
        return {
            "site_id": 1,
            "domain": "audiences.me",
            "cookie": "cookie-secret",
            "ua": "ua-secret",
        }

    responses = iter(
        [
            FakeResponse(status_code=403, text="forbidden"),
            FakeResponse(text=AUDIENCES_FREE_HTML),
        ]
    )
    monkeypatch.setattr(mp_service, "get_mp_site_credentials", fake_credentials)
    monkeypatch.setattr(
        rss_detail_service.requests,
        "get",
        lambda *args, **kwargs: next(responses),
    )

    result = rss_detail_service.fetch_detail_metadata(
        "https://audiences.me/details.php?id=4"
    )

    assert credential_calls == [False, True]
    assert result["detail_fetch"]["status"] == "ok"
