"""qB connection behavior for LAN addresses behind the macOS system proxy."""

from services import qb_service


def test_lan_qb_bypasses_system_http_proxy(monkeypatch):
    calls = []

    class FakeClient:
        is_logged_in = True

        def __init__(self, **kwargs):
            calls.append(kwargs)

        def auth_log_in(self):
            pass

    monkeypatch.setattr(qb_service.qbittorrentapi, "Client", FakeClient)
    config = {
        "id": "qb-lan",
        "host": "http://192.0.2.10:8089",
        "username": "user",
        "password": "secret",
    }

    assert qb_service.get_qb_client(config) is not None
    assert calls[0]["REQUESTS_ARGS"]["proxies"] == {
        "http": "",
        "https": "",
        "all": "",
    }


def test_public_qb_keeps_default_proxy_behavior(monkeypatch):
    calls = []

    class FakeClient:
        is_logged_in = True

        def __init__(self, **kwargs):
            calls.append(kwargs)

        def auth_log_in(self):
            pass

    monkeypatch.setattr(qb_service.qbittorrentapi, "Client", FakeClient)
    config = {
        "id": "qb-public",
        "host": "https://qb.example.com",
        "username": "user",
        "password": "secret",
    }

    assert qb_service.get_qb_client(config) is not None
    assert "proxies" not in calls[0]["REQUESTS_ARGS"]


def test_empty_http_error_has_type_and_status():
    class EmptyHTTPError(Exception):
        http_status_code = 503

    assert qb_service._safe_qb_error(EmptyHTTPError()) == "EmptyHTTPError (HTTP 503)"
