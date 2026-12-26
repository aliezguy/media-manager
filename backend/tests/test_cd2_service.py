import pytest

from services import cd2_service
from services.clouddrive_pb import clouddrive_pb2


def test_get_client_retries_login_after_initial_connection_failure(monkeypatch):
    attempts = 0

    class FakeChannel:
        def close(self):
            pass

    class FakeStub:
        def GetToken(self, request):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise ConnectionError("temporary CD2 outage")
            return clouddrive_pb2.JWTToken(success=True, token="test-token")

        def GetSubFiles(self, request, metadata):
            return iter(())

    monkeypatch.setattr(cd2_service, "_client", None)
    monkeypatch.setattr(
        cd2_service,
        "_cd2_config",
        lambda: {"host": "localhost", "port": "19797", "username": "user", "password": "pass"},
    )
    monkeypatch.setattr(cd2_service.grpc, "insecure_channel", lambda target: FakeChannel())
    monkeypatch.setattr(cd2_service.clouddrive_pb2_grpc, "CloudDriveFileSrvStub", lambda channel: FakeStub())

    with pytest.raises(ConnectionError, match="temporary CD2 outage"):
        cd2_service.get_client()

    client = cd2_service.get_client()
    assert client.get_sub_files("/12345678/网盘库") == []
    assert attempts == 2
