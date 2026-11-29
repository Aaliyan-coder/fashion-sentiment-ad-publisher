"""Ad publisher unit tests: the YouTube resumable-upload protocol against a fake
server (chunking, resume, retries, token refresh, expired sessions), metadata
validation, admin sessions and R2 key rules. No network or database needed."""
from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest
import requests

from app.publisher import security, service
from app.publisher.r2 import R2Store, is_video_key, video_content_type
from app.publisher.service import ValidationError, build_video_resource, clean_metadata
from app.publisher.uploader import (CHUNK_MULTIPLE, UPLOAD_ENDPOINT, ResumableUpload, UploadCancelled,
                                    UploadError, UploadSpec)

SESSION = "https://upload.example/session-1"
CHUNK = CHUNK_MULTIPLE                       # 256 KB
DATA = bytes(range(256)) * 2600              # 665,600 bytes = 2 full chunks + a partial one


class Resp:
    def __init__(self, status: int, payload: dict | None = None, headers: dict | None = None):
        self.status_code, self._payload, self.headers = status, payload, headers or {}
        self.text = str(payload)

    def json(self):
        if self._payload is None:
            raise ValueError("no body")
        return self._payload


def api_error(status: int, reason: str, message: str = "msg") -> Resp:
    return Resp(status, {"error": {"errors": [{"reason": reason}], "message": message}})


class FakeYouTube:
    """Implements the resumable protocol and stores what it receives.
    `script` maps a request number (1-based) to a fault injected instead of normal handling."""

    def __init__(self, total: int, script: dict | None = None, valid_token: str = "tok-1"):
        self.total, self.script, self.valid_token = total, script or {}, valid_token
        self.received = bytearray()
        self.sessions = 0
        self.calls: list[tuple] = []
        self.metadata = None
        self.params = None

    def request(self, method, url, headers=None, timeout=None, params=None, json=None, data=None):
        self.calls.append((method, url, dict(headers or {}), len(data or b"")))
        fault = self.script.get(len(self.calls))
        if fault == "drop-before":
            raise requests.ConnectionError("connection reset")
        if headers["Authorization"] != f"Bearer {self.valid_token}":
            return Resp(401, {"error": {"errors": [{"reason": "authError"}], "message": "Invalid Credentials"}})
        if isinstance(fault, Resp):
            return fault

        if method == "POST":
            assert url == UPLOAD_ENDPOINT and params["uploadType"] == "resumable"
            assert headers["X-Upload-Content-Length"] == str(self.total)
            self.metadata, self.params = json, params
            self.sessions += 1
            self.received = bytearray()
            return Resp(200, {}, {"Location": f"https://upload.example/session-{self.sessions}"})

        assert method == "PUT"
        if url != f"https://upload.example/session-{self.sessions}":
            return Resp(404, {"error": {"message": "session not found"}})
        content_range = headers["Content-Range"]
        if not content_range.startswith("bytes */"):
            first, rest = content_range[len("bytes "):].split("-")
            last, total = rest.split("/")
            assert int(total) == self.total
            assert int(first) == len(self.received), "chunks must be contiguous"
            assert len(data) == int(last) - int(first) + 1
            if int(last) + 1 < self.total:
                assert len(data) % CHUNK_MULTIPLE == 0, "non-final chunks must be multiples of 256 KB"
            self.received += data
            if fault == "drop-after":            # data arrived, response lost
                raise requests.ConnectionError("read timed out")
        if len(self.received) == self.total:
            return Resp(201, {"id": "VIDEO123", "status": {"uploadStatus": "uploaded"}})
        headers_out = {"Range": f"bytes=0-{len(self.received) - 1}"} if self.received else {}
        return Resp(308, None, headers_out)


def make_upload(fake: FakeYouTube, **kwargs) -> tuple[ResumableUpload, SimpleNamespace]:
    log = SimpleNamespace(progress=[], sessions=[], sleeps=[], token_calls=[])
    tokens = kwargs.pop("tokens", None)

    def get_token(force: bool) -> str:
        log.token_calls.append(force)
        return tokens(force) if tokens else "tok-1"

    spec = UploadSpec(total=len(DATA), content_type="video/mp4",
                      metadata={"snippet": {"title": "Ad"}, "status": {"privacyStatus": "private"}})
    up = ResumableUpload(fake, get_token, lambda a, b: DATA[a:b + 1], spec, chunk_size=CHUNK,
                         on_session=log.sessions.append, on_progress=log.progress.append,
                         sleep=log.sleeps.append, **kwargs)
    return up, log


# ---------------------------------------------------------------------- #
# resumable upload protocol
# ---------------------------------------------------------------------- #
def test_uploads_in_chunks_and_reports_progress():
    fake = FakeYouTube(len(DATA))
    up, log = make_upload(fake)
    video = up.run()
    assert video["id"] == "VIDEO123"
    assert bytes(fake.received) == DATA
    assert [c[0] for c in fake.calls] == ["POST", "PUT", "PUT", "PUT"]
    assert [c[2]["Content-Range"] for c in fake.calls[1:]] == [
        f"bytes 0-{CHUNK - 1}/{len(DATA)}", f"bytes {CHUNK}-{2 * CHUNK - 1}/{len(DATA)}",
        f"bytes {2 * CHUNK}-{len(DATA) - 1}/{len(DATA)}"]
    assert log.progress == [CHUNK, 2 * CHUNK]
    assert log.sessions == [SESSION]
    assert fake.metadata["snippet"]["title"] == "Ad" and fake.params["part"] == "snippet,status"


def test_lost_response_resyncs_instead_of_resending():
    # Request 3 (second chunk) reaches YouTube but the response is lost: the uploader must ask
    # how much arrived and continue with chunk 3, not send chunk 2 again.
    fake = FakeYouTube(len(DATA), script={3: "drop-after"})
    up, log = make_upload(fake)
    assert up.run()["id"] == "VIDEO123"
    assert bytes(fake.received) == DATA
    ranges = [c[2].get("Content-Range", "") for c in fake.calls]
    assert ranges[3] == f"bytes */{len(DATA)}"                      # status query
    assert ranges[4].startswith(f"bytes {2 * CHUNK}-")               # then the third chunk
    assert len(log.sleeps) == 1


def test_network_failure_and_server_errors_are_retried():
    fake = FakeYouTube(len(DATA), script={1: Resp(503, {"error": {"message": "backend"}}),
                                          3: "drop-before", 4: api_error(500, "backendError")})
    up, log = make_upload(fake)
    assert up.run()["id"] == "VIDEO123"
    assert bytes(fake.received) == DATA
    assert len(log.sleeps) == 3


def test_resumes_a_saved_session_from_the_confirmed_offset():
    fake = FakeYouTube(len(DATA))
    fake.sessions = 1
    fake.received = bytearray(DATA[:CHUNK])                           # an earlier process sent one chunk
    up, log = make_upload(fake, session_url=SESSION)
    assert up.run()["id"] == "VIDEO123"
    assert bytes(fake.received) == DATA
    assert [c[0] for c in fake.calls] == ["PUT", "PUT", "PUT"]       # query + 2 chunks, no new session
    assert log.progress[0] == CHUNK and log.sessions == []


def test_resuming_a_finished_session_returns_the_video():
    fake = FakeYouTube(len(DATA))
    fake.sessions = 1
    fake.received = bytearray(DATA)
    up, _ = make_upload(fake, session_url=SESSION)
    assert up.run()["id"] == "VIDEO123"
    assert len(fake.calls) == 1


def test_expired_session_restarts_from_zero():
    fake = FakeYouTube(len(DATA))
    fake.sessions = 5                                                 # the saved session-1 is gone
    up, log = make_upload(fake, session_url=SESSION)
    assert up.run()["id"] == "VIDEO123"
    assert bytes(fake.received) == DATA
    assert log.sessions == [None, "https://upload.example/session-6"]
    assert 0 in log.progress


def test_expired_access_token_is_refreshed_once():
    state = {"n": 0}

    def tokens(force: bool) -> str:
        state["n"] += 1
        return "tok-1" if force else "stale"

    fake = FakeYouTube(len(DATA))
    up, log = make_upload(fake, tokens=tokens)
    # every request first tries the cached (stale) token, gets 401, then refreshes
    assert up.run()["id"] == "VIDEO123"
    assert bytes(fake.received) == DATA
    assert log.token_calls[:2] == [False, True]


def test_rejected_token_after_refresh_is_a_clear_error():
    fake = FakeYouTube(len(DATA), valid_token="other")
    up, _ = make_upload(fake)
    with pytest.raises(UploadError, match="Reconnect"):
        up.run()


def test_quota_error_is_permanent_and_readable():
    fake = FakeYouTube(len(DATA), script={1: api_error(403, "quotaExceeded")})
    up, log = make_upload(fake)
    with pytest.raises(UploadError, match="quota") as err:
        up.run()
    assert err.value.reason == "quotaExceeded" and log.sleeps == []


def test_gives_up_after_max_retries():
    fake = FakeYouTube(len(DATA), script={n: Resp(503, {}) for n in range(1, 20)})
    up, log = make_upload(fake, max_retries=3)
    with pytest.raises(UploadError, match="kept failing"):
        up.run()
    assert len(log.sleeps) == 3


def test_cancel_stops_before_the_next_chunk():
    fake = FakeYouTube(len(DATA))
    calls = {"n": 0}

    def checkpoint():
        calls["n"] += 1
        if calls["n"] == 2:
            raise UploadCancelled()

    up, _ = make_upload(fake, checkpoint=checkpoint)
    with pytest.raises(UploadCancelled):
        up.run()
    assert len(fake.received) == CHUNK


def test_short_read_from_storage_fails():
    fake = FakeYouTube(len(DATA))
    up, _ = make_upload(fake)
    up.read_range = lambda a, b: DATA[a:b]                           # one byte short
    with pytest.raises(UploadError, match="fewer bytes"):
        up.run()


def test_chunk_size_must_be_a_multiple_of_256kb():
    spec = UploadSpec(total=10, content_type="video/mp4", metadata={})
    with pytest.raises(ValueError):
        ResumableUpload(None, lambda f: "t", lambda a, b: b"", spec, chunk_size=1000)


# ---------------------------------------------------------------------- #
# metadata
# ---------------------------------------------------------------------- #
NOW = dt.datetime(2026, 11, 29, 12, 0, tzinfo=dt.timezone.utc)


def test_clean_metadata_normalises():
    m = clean_metadata("  Winter   Sale  ", "line1\r\nline2 ", ["lawn", " Lawn ", "winter sale", ""], "26", "unlisted")
    assert m["title"] == "Winter Sale" and m["description"] == "line1\nline2"
    assert m["tags"] == ["lawn", "winter sale"] and m["privacy_status"] == "unlisted"


@pytest.mark.parametrize("kwargs, message", [
    ({"title": "   "}, "title"),
    ({"title": "x" * 101}, "100"),
    ({"title": "Sale <b>"}, "< and >"),
    ({"title": "ok", "description": "é" * 2501}, "too long"),
    ({"title": "ok", "tags": ["a" * 300, "b" * 300]}, "500"),
    ({"title": "ok", "category_id": "abc"}, "category"),
    ({"title": "ok", "privacy_status": "secret"}, "Visibility"),
    ({"title": "ok", "privacy_status": "public", "publish_at": NOW + dt.timedelta(days=1)}, "Private"),
    ({"title": "ok", "publish_at": NOW + dt.timedelta(minutes=1)}, "5 minutes"),
    ({"title": "ok", "publish_at": dt.datetime(2027, 1, 1)}, "time zone"),
])
def test_clean_metadata_rejects(kwargs, message):
    with pytest.raises(ValidationError, match=message):
        clean_metadata(**kwargs, now=NOW)


def test_build_video_resource():
    pkt = dt.timezone(dt.timedelta(hours=5))
    job = {"title": "Ad", "description": "d", "tags": ["a", "b"], "category_id": "22",
           "privacy_status": "private", "made_for_kids": False, "contains_synthetic_media": True,
           "publish_at": dt.datetime(2026, 12, 1, 18, 0, tzinfo=pkt)}
    assert build_video_resource(job) == {
        "snippet": {"title": "Ad", "description": "d", "categoryId": "22", "tags": ["a", "b"]},
        "status": {"privacyStatus": "private", "selfDeclaredMadeForKids": False,
                   "containsSyntheticMedia": True, "publishAt": "2026-12-01T13:00:00.000Z"}}
    plain = build_video_resource({**job, "tags": [], "contains_synthetic_media": False, "publish_at": None})
    assert "tags" not in plain["snippet"] and set(plain["status"]) == {"privacyStatus", "selfDeclaredMadeForKids"}


# ---------------------------------------------------------------------- #
# videos sent from the browser (database calls replaced by a fake row)
# ---------------------------------------------------------------------- #
class FakeUploadRow:
    """Stands in for the ad_uploads row that service.store_chunk reads and updates."""

    def __init__(self, monkeypatch, tmp_path, size: int, status: str = "receiving", source: str = "local"):
        self.row = {"id": 7, "source": source, "status": status, "size_bytes": size, "received_bytes": 0}
        self.settings = SimpleNamespace(publisher_upload_dir=tmp_path / "ad_uploads")
        monkeypatch.setattr(service, "_row", self._query)

    def _query(self, query, params=None):
        if query.lstrip().startswith("UPDATE"):
            self.row["received_bytes"] = params["n"]
            if params["n"] >= self.row["size_bytes"]:
                self.row["status"] = "queued"
        return dict(self.row)


def test_browser_chunks_are_assembled_then_queued(monkeypatch, tmp_path):
    fake = FakeUploadRow(monkeypatch, tmp_path, size=10)
    first = service.store_chunk(fake.settings, 7, 0, b"01234")
    assert first["status"] == "receiving" and first["received_bytes"] == 5
    last = service.store_chunk(fake.settings, 7, 5, b"56789")
    assert last["status"] == "queued" and last["received_bytes"] == 10
    assert service.local_path(fake.settings, 7).read_bytes() == b"0123456789"


def test_browser_chunk_at_wrong_position_reports_where_to_continue(monkeypatch, tmp_path):
    fake = FakeUploadRow(monkeypatch, tmp_path, size=10)
    service.store_chunk(fake.settings, 7, 0, b"01234")
    for wrong in (0, 3, 8):                       # repeated, overlapping, skipping ahead
        with pytest.raises(service.OffsetMismatch) as err:
            service.store_chunk(fake.settings, 7, wrong, b"xx")
        assert err.value.received == 5
    assert service.local_path(fake.settings, 7).read_bytes() == b"01234"   # nothing was overwritten


def test_browser_chunk_rejections(monkeypatch, tmp_path):
    fake = FakeUploadRow(monkeypatch, tmp_path, size=4)
    with pytest.raises(service.ValidationError, match="More data"):
        service.store_chunk(fake.settings, 7, 0, b"12345")
    with pytest.raises(service.ValidationError, match="Empty"):
        service.store_chunk(fake.settings, 7, 0, b"")
    fake.row["status"] = "cancelled"
    with pytest.raises(service.Conflict):
        service.store_chunk(fake.settings, 7, 0, b"12")
    fake.row.update(status="receiving", source="r2")
    with pytest.raises(service.NotFound):
        service.store_chunk(fake.settings, 7, 0, b"12")


def test_file_names_from_the_browser_are_sanitised():
    assert service.clean_file_name("C:\\Users\\me\\Winter Sale.MP4") == "Winter Sale.MP4"
    assert service.clean_file_name("../../etc/ad.mov") == "ad.mov"
    for bad in ("", "notes.txt", "video.mp4.exe", "   "):
        with pytest.raises(service.ValidationError):
            service.clean_file_name(bad)


def test_server_path_depends_only_on_the_row_id(tmp_path):
    s = SimpleNamespace(publisher_upload_dir=tmp_path)
    assert service.local_path(s, 12) == tmp_path / "12.bin"
    with pytest.raises(ValueError):
        service.local_path(s, "../x")


def test_runner_reads_a_local_video_by_range(tmp_path):
    s = SimpleNamespace(publisher_upload_dir=tmp_path)
    service.local_path(s, 3).write_bytes(b"0123456789")
    runner = service.Runner(s)
    read = runner._source({"id": 3, "source": "local", "size_bytes": 10})
    assert read(0, 3) == b"0123" and read(8, 9) == b"89"
    with pytest.raises(UploadError, match="no longer on the server"):
        runner._source({"id": 3, "source": "local", "size_bytes": 11})     # truncated / wrong file
    with pytest.raises(UploadError):
        runner._source({"id": 99, "source": "local", "size_bytes": 10})    # missing


# ---------------------------------------------------------------------- #
# admin sessions + encryption
# ---------------------------------------------------------------------- #
def cfg(**overrides):
    base = dict(publisher_admin_password="correct horse", publisher_secret_key="k" * 40,
                publisher_session_hours=12, publisher_auth_configured=True)
    return SimpleNamespace(**{**base, **overrides})


def test_session_tokens():
    s = cfg()
    token, expires = security.issue_session(s, now=1000)
    assert expires == 1000 + 12 * 3600
    assert security.verify_session(s, token, now=2000)
    assert not security.verify_session(s, token, now=expires + 1)                 # expired
    assert not security.verify_session(s, token[:-1] + ("0" if token[-1] != "0" else "1"), now=2000)
    forged = f"{expires + 10 ** 6}.{token.split('.', 1)[1]}"                       # extended expiry, old signature
    assert not security.verify_session(s, forged, now=2000)
    assert not security.verify_session(cfg(publisher_admin_password="changed"), token, now=2000)
    assert not security.verify_session(cfg(publisher_secret_key="z" * 40), token, now=2000)
    assert not security.verify_session(s, "", now=2000) and not security.verify_session(s, "garbage", now=2000)


def test_password_check():
    assert security.check_password(cfg(), "correct horse")
    assert not security.check_password(cfg(), "correct horse ")
    assert not security.check_password(cfg(publisher_admin_password=""), "")


def test_encryption_round_trip_and_key_change():
    s = cfg()
    secret = security.encrypt(s, "1//refresh-token")
    assert "refresh-token" not in secret
    assert security.decrypt(s, secret) == "1//refresh-token"
    with pytest.raises(security.SecretError):
        security.decrypt(cfg(publisher_secret_key="different" * 5), secret)


# ---------------------------------------------------------------------- #
# R2 rules
# ---------------------------------------------------------------------- #
class FakeS3:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def list_objects_v2(self, **kwargs):
        self.calls.append(kwargs)
        return self.pages[len(self.calls) - 1]


def r2_settings(prefix="ads/"):
    return SimpleNamespace(r2_bucket="media", r2_key_prefix=prefix, r2_configured=True)


def test_video_keys_and_content_types():
    assert is_video_key("ads/Winter Sale.MP4") and is_video_key("a.mov")
    assert not is_video_key("ads/thumb.jpg") and not is_video_key("ads/folder/")
    assert video_content_type("a.mp4") == "video/mp4"
    assert video_content_type("a.mov", "binary/octet-stream") == "video/quicktime"
    assert video_content_type("a.mkv") == "video/x-matroska"
    assert video_content_type("a.mp4", "video/mp4; codecs=avc1") == "video/mp4"


def test_only_videos_inside_the_configured_folder_are_allowed():
    store = R2Store(r2_settings(), client=object())
    assert store.allowed("ads/winter.mp4") and store.allowed("ads/2026/winter.mov")
    assert not store.allowed("private/payroll.mp4")
    assert not store.allowed("ads/../private/x.mp4")
    assert not store.allowed("ads/notes.txt") and not store.allowed("")


def test_list_videos_paginates_filters_and_sorts():
    t = lambda d: dt.datetime(2026, 11, d, tzinfo=dt.timezone.utc)     # noqa: E731
    s3 = FakeS3([
        {"Contents": [{"Key": "ads/old.mp4", "Size": 10, "ETag": '"e1"', "LastModified": t(1)},
                      {"Key": "ads/poster.png", "Size": 10, "ETag": '"e2"', "LastModified": t(2)},
                      {"Key": "ads/empty.mp4", "Size": 0, "ETag": '"e3"', "LastModified": t(3)}],
         "NextContinuationToken": "next"},
        {"Contents": [{"Key": "ads/new.mov", "Size": 20, "ETag": '"e4"', "LastModified": t(9)}]},
    ])
    videos, truncated = R2Store(r2_settings(), client=s3).list_videos()
    assert [v["key"] for v in videos] == ["ads/new.mov", "ads/old.mp4"]
    assert videos[0]["etag"] == "e4" and not truncated
    assert s3.calls[0]["Prefix"] == "ads/" and s3.calls[1]["ContinuationToken"] == "next"
