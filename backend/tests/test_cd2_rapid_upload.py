from pathlib import PurePosixPath
from unittest.mock import MagicMock

import pytest

from services.cd2_service import CD2Client
from services.clouddrive_pb import clouddrive_pb2 as pb


@pytest.fixture
def probe(tmp_path, monkeypatch):
    source = tmp_path / "sample.mkv"
    source.write_bytes(b"abc")
    stub = MagicMock()
    stub.StartRemoteUpload.return_value = pb.RemoteUploadStarted(upload_id="probe")
    client = CD2Client(host="localhost", port="19797", username="user", password="pass")
    monkeypatch.setattr(client, "_stub", stub)
    monkeypatch.setattr(client, "_token", "test-token")
    return client, source, stub


def test_probe_finishes_with_sha1_and_no_file_data(probe):
    client, source, stub = probe
    stream = stub.RemoteUploadChannel.return_value
    stream.__iter__.return_value = iter([
        pb.RemoteUploadChannelReply(
            upload_id="probe",
            hash_data=pb.RemoteHashDataRequest(hash_type=pb.CloudDriveFile.Sha1),
        ),
        pb.RemoteUploadChannelReply(
            upload_id="probe", status_changed=pb.RemoteUploadStatusChanged(status=pb.UploadFileInfo.Finish)
        ),
    ])

    def list_uploaded_file(request, **kwargs):
        started = stub.StartRemoteUpload.call_args.args[0]
        assert request.path == "/115/秒传验证"
        assert request.forceRefresh
        yield pb.SubFilesReply(subFiles=[pb.CloudDriveFile(
            name=PurePosixPath(started.file_path).name, size=3, fileType=pb.CloudDriveFile.File
        )])

    stub.GetSubFiles.side_effect = list_uploaded_file

    destination = client.probe_rapid_upload(source, "/115/秒传验证")

    assert PurePosixPath(destination).parent == PurePosixPath("/115/秒传验证")
    assert PurePosixPath(destination).suffix == ".mkv"
    assert PurePosixPath(destination).name != source.name
    started = stub.StartRemoteUpload.call_args.args[0]
    assert started.file_path == destination
    assert started.file_size == 3
    assert started.known_hashes[pb.CloudDriveFile.Sha1] == "a9993e364706816aba3e25717850c26c9cd0d89d"
    progress = stub.RemoteHashProgress.call_args.args[0]
    assert progress.hash_value == "a9993e364706816aba3e25717850c26c9cd0d89d"
    stub.RemoteReadData.assert_not_called()
    stub.RemoteUploadControl.assert_not_called()
    stream.cancel.assert_called_once()
    assert source.read_bytes() == b"abc"


def test_probe_cancels_before_returning_requested_bytes(probe):
    client, source, stub = probe
    stream = stub.RemoteUploadChannel.return_value
    stream.__iter__.return_value = iter([
        pb.RemoteUploadChannelReply(
            upload_id="probe", read_data=pb.RemoteReadDataRequest(offset=0, length=1, lazy_read=True)
        ),
    ])

    assert client.probe_rapid_upload(source, "/115/秒传验证") is None

    control = stub.RemoteUploadControl.call_args.args[0]
    assert control.upload_id == "probe"
    assert control.HasField("cancel")
    stub.RemoteReadData.assert_not_called()
    stream.cancel.assert_called_once()
    assert source.read_bytes() == b"abc"


def test_probe_reports_server_failure_separately_from_data_request(probe):
    client, source, stub = probe
    stub.RemoteUploadChannel.return_value.__iter__.return_value = iter([
        pb.RemoteUploadChannelReply(
            upload_id="probe",
            status_changed=pb.RemoteUploadStatusChanged(status=pb.UploadFileInfo.FatalError, error_message="405"),
        ),
    ])

    with pytest.raises(RuntimeError, match="405"):
        client.probe_rapid_upload(source, "/115/秒传验证")

    stub.RemoteReadData.assert_not_called()
    assert source.read_bytes() == b"abc"


@pytest.mark.parametrize("next_offset", [0, 131072])
def test_prefix_probe_sends_the_first_128_kib_only_once(probe, next_offset):
    client, source, stub = probe
    prefix = b"a" * 131072
    source.write_bytes(prefix + b"rest of the file")
    stub.RemoteReadData.return_value = pb.RemoteReadDataReply(success=True, bytes_received=131072)
    stub.RemoteUploadChannel.return_value.__iter__.return_value = iter([
        pb.RemoteUploadChannelReply(
            upload_id="probe", read_data=pb.RemoteReadDataRequest(offset=0, length=131072, lazy_read=True)
        ),
        pb.RemoteUploadChannelReply(
            upload_id="probe", read_data=pb.RemoteReadDataRequest(offset=next_offset, length=131072)
        ),
    ])

    assert client.probe_rapid_upload(source, "/115/秒传验证", allow_verification_reads=True) is None

    stub.RemoteReadData.assert_called_once()
    data = stub.RemoteReadData.call_args.args[0]
    assert data.upload_id == "probe"
    assert data.offset == 0 and data.length == 131072 and data.data == prefix
    assert data.lazy_read and data.is_last_chunk
    assert stub.RemoteUploadControl.call_args.args[0].HasField("cancel")


def test_preserving_name_refuses_to_replace_an_existing_destination(probe):
    client, source, stub = probe
    stub.GetSubFiles.return_value = iter([
        pb.SubFilesReply(subFiles=[pb.CloudDriveFile(name="SAMPLE.MKV", size=5, fileType=pb.CloudDriveFile.File)])
    ])

    with pytest.raises(FileExistsError):
        client.probe_rapid_upload(source, "/115/秒传验证", keep_name=True)

    stub.StartRemoteUpload.assert_not_called()


@pytest.mark.parametrize("stage, verification_size, expected_reads", [
    (pb.UploadFileInfo.Preprocessing, 195047, 2),
    (pb.UploadFileInfo.Transfer, 195047, 1),
    (pb.UploadFileInfo.Preprocessing, 393217, 1),
])
def test_verification_range_requires_preprocessing_and_respects_byte_limit(probe, stage, verification_size, expected_reads):
    client, source, stub = probe
    prefix = b"a" * 131072
    verification = b"b" * verification_size
    offset = 200000
    source.write_bytes(prefix + b"0" * (offset - len(prefix)) + verification + b"c" * 400000)
    stub.RemoteReadData.return_value = pb.RemoteReadDataReply(success=True)
    stub.RemoteUploadChannel.return_value.__iter__.return_value = iter([
        pb.RemoteUploadChannelReply(
            upload_id="probe", read_data=pb.RemoteReadDataRequest(offset=0, length=len(prefix), lazy_read=True)
        ),
        pb.RemoteUploadChannelReply(upload_id="probe", status_changed=pb.RemoteUploadStatusChanged(status=stage)),
        pb.RemoteUploadChannelReply(
            upload_id="probe", read_data=pb.RemoteReadDataRequest(offset=offset, length=len(verification), lazy_read=True)
        ),
        pb.RemoteUploadChannelReply(
            upload_id="probe", read_data=pb.RemoteReadDataRequest(offset=offset, length=len(verification), lazy_read=True)
        ),
    ])

    assert client.probe_rapid_upload(source, "/115/秒传验证", allow_verification_reads=True) is None

    reads = [call.args[0] for call in stub.RemoteReadData.call_args_list]
    assert len(reads) == expected_reads
    assert reads[0].data == prefix
    if expected_reads == 2:
        assert reads[1].offset == offset and reads[1].data == verification
    assert stub.RemoteUploadControl.call_args.args[0].HasField("cancel")


@pytest.mark.parametrize("stage, lazy_read", [
    (pb.UploadFileInfo.Transfer, True),
    (pb.UploadFileInfo.Preprocessing, False),
])
def test_prefix_is_withheld_when_the_first_read_is_not_for_preprocessing(probe, stage, lazy_read):
    client, source, stub = probe
    source.write_bytes(b"a" * 131073)
    stub.RemoteReadData.return_value = pb.RemoteReadDataReply(success=True)
    stub.RemoteUploadChannel.return_value.__iter__.return_value = iter([
        pb.RemoteUploadChannelReply(upload_id="probe", status_changed=pb.RemoteUploadStatusChanged(status=stage)),
        pb.RemoteUploadChannelReply(
            upload_id="probe", read_data=pb.RemoteReadDataRequest(offset=0, length=131072, lazy_read=lazy_read)
        ),
    ])

    assert client.probe_rapid_upload(source, "/115/秒传验证", allow_verification_reads=True) is None

    stub.RemoteReadData.assert_not_called()


def test_nas_sha1_probe_requests_only_the_two_verification_ranges(probe):
    client, source, stub = probe
    stub.RemoteReadData.return_value = pb.RemoteReadDataReply(success=True)
    stub.RemoteUploadChannel.return_value.__iter__.return_value = iter([
        pb.RemoteUploadChannelReply(
            upload_id="probe", read_data=pb.RemoteReadDataRequest(offset=0, length=131072, lazy_read=True)
        ),
        pb.RemoteUploadChannelReply(
            upload_id="probe", status_changed=pb.RemoteUploadStatusChanged(status=pb.UploadFileInfo.Preprocessing)
        ),
        pb.RemoteUploadChannelReply(
            upload_id="probe", read_data=pb.RemoteReadDataRequest(offset=500000, length=42, lazy_read=True)
        ),
        pb.RemoteUploadChannelReply(
            upload_id="probe", read_data=pb.RemoteReadDataRequest(offset=0, length=1000000)
        ),
    ])
    read_range = MagicMock(side_effect=[b"p" * 131072, b"v" * 42])
    sha1 = "a9993e364706816aba3e25717850c26c9cd0d89d"

    assert client.probe_rapid_upload_from_hash(
        source.name, 1000000, sha1, "/115/秒传验证", read_range=read_range
    ) is None

    start = stub.StartRemoteUpload.call_args.args[0]
    assert start.file_size == 1000000 and start.known_hashes[pb.CloudDriveFile.Sha1] == sha1
    assert [call.args for call in read_range.call_args_list] == [(0, 131072), (500000, 42)]
    assert [call.args[0].data for call in stub.RemoteReadData.call_args_list] == [b"p" * 131072, b"v" * 42]
    assert stub.RemoteUploadControl.call_args.args[0].HasField("cancel")


@pytest.mark.parametrize("upload_id", ["probe", "unrelated"])
def test_finish_only_mode_requires_the_matching_upload_and_skips_post_upload_listing(probe, upload_id):
    client, source, stub = probe
    stub.GetSubFiles.return_value = iter(())
    stub.RemoteUploadChannel.return_value.__iter__.return_value = iter([
        pb.RemoteUploadChannelReply(
            upload_id=upload_id, status_changed=pb.RemoteUploadStatusChanged(status=pb.UploadFileInfo.Finish)
        ),
    ])

    def upload():
        return client.probe_rapid_upload_from_hash(
            source.name, 3, "a9993e364706816aba3e25717850c26c9cd0d89d", "/115/秒传验证",
            keep_name=True, check_destination=False,
        )

    if upload_id == "probe":
        assert upload() == f"/115/秒传验证/{source.name}"
        stub.RemoteUploadControl.assert_not_called()
    else:
        with pytest.raises(RuntimeError, match="before reporting a result"):
            upload()
        assert stub.RemoteUploadControl.call_args.args[0].HasField("cancel")
    stub.GetSubFiles.assert_called_once()


def test_probe_with_integrity_check_rejects_same_size_file_with_different_sha1(probe):
    client, source, stub = probe
    destination = "/115/秒传验证"
    stub.RemoteUploadChannel.return_value.__iter__.return_value = iter([
        pb.RemoteUploadChannelReply(
            upload_id="probe", status_changed=pb.RemoteUploadStatusChanged(status=pb.UploadFileInfo.Finish)
        ),
    ])
    stub.GetSubFiles.side_effect = lambda *args, **kwargs: [pb.SubFilesReply(subFiles=[pb.CloudDriveFile(
        name=PurePosixPath(stub.StartRemoteUpload.call_args.args[0].file_path).name,
        size=3, fileType=pb.CloudDriveFile.File, fileHashes={pb.CloudDriveFile.Sha1: "a" * 40},
    )])]

    with pytest.raises(RuntimeError, match="could not be verified"):
        client.probe_rapid_upload(source, destination, verify_sha1=True)
