"""Collector integration test against a fake YouTube API and a throwaway Postgres
database (pkfashion_test). Verifies pagination, quota exhaustion mid-run,
checkpoint resume, reply fetching, deduplication and key rotation.
Skipped automatically if Postgres is not reachable."""
from __future__ import annotations

import datetime as dt

import psycopg
import pytest
from psycopg.rows import dict_row

from app.brands import BrandConfig
from app.config import get_settings
from app.youtube.client import YouTubeClient
from app.youtube.collector import Collector
from app.youtube.quota import QuotaExhausted, QuotaTracker

S = get_settings()
TEST_DB = "pkfashion_test"


def _test_url() -> str:
    base, _, _ = S.database_url.rpartition("/")
    return f"{base}/{TEST_DB}"


@pytest.fixture()
def db():
    try:
        with psycopg.connect(S.database_url, autocommit=True, connect_timeout=3) as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
            admin.execute(f"CREATE DATABASE {TEST_DB}")
    except psycopg.OperationalError:
        pytest.skip("Postgres not available")
    with psycopg.connect(_test_url(), autocommit=True) as c:
        c.execute(S.schema_path.read_text(encoding="utf-8"))
    conn = psycopg.connect(_test_url(), row_factory=dict_row)
    qconn = psycopg.connect(_test_url(), row_factory=dict_row, autocommit=True)
    yield conn, qconn
    conn.close()
    qconn.close()


class FakeResponse:
    def __init__(self, status: int, payload: dict):
        self.status_code, self._payload, self.text = status, payload, str(payload)

    def json(self):
        return self._payload


def _comment(cid: str, text: str, parent: str | None = None) -> dict:
    sn = {"textOriginal": text, "authorDisplayName": "u", "likeCount": 1,
          "publishedAt": "2026-10-01T10:00:00Z", "updatedAt": "2026-10-01T10:00:00Z"}
    if parent:
        sn["parentId"] = parent
    return {"id": cid, "snippet": sn}


class FakeYouTube:
    """Answers the endpoints the collector uses; records every call."""

    def __init__(self, exhausted_keys: set[str] | None = None):
        self.calls: list[tuple[str, dict]] = []
        self.exhausted_keys = exhausted_keys or set()

    def get(self, url, params=None, timeout=None):
        resource = url.rsplit("/", 1)[-1]
        self.calls.append((resource, dict(params)))
        if params["key"] in self.exhausted_keys:
            return FakeResponse(403, {"error": {"errors": [{"reason": "quotaExceeded"}], "message": "quota"}})
        tok = params.get("pageToken")
        if resource == "search":
            return FakeResponse(200, {"items": [{"id": {"videoId": "v1"}}, {"id": {"videoId": "v2"}}]})
        if resource == "videos":
            items = []
            for vid in params["id"].split(","):
                title = "Sapphire lawn haul Rs 4,990" if vid == "v1" else "Random cooking vlog"
                items.append({"id": vid, "snippet": {"title": title, "description": "", "channelId": "c",
                                                     "channelTitle": "Some channel",
                                                     "publishedAt": "2026-09-01T00:00:00Z"},
                              "statistics": {"viewCount": "1000", "commentCount": "6"}})
            return FakeResponse(200, {"items": items})
        if resource == "commentThreads":
            if tok is None:
                return FakeResponse(200, {"nextPageToken": "p2", "items": [
                    {"id": "t1", "snippet": {"topLevelComment": _comment("t1", "Beautiful suit"), "totalReplyCount": 0}},
                    {"id": "t2", "snippet": {"topLevelComment": _comment("t2", "Bohat mehnga hai"), "totalReplyCount": 0}},
                ]})
            assert tok == "p2"
            return FakeResponse(200, {"items": [
                {"id": "t3", "snippet": {"topLevelComment": _comment("t3", "Quality?"), "totalReplyCount": 3},
                 "replies": {"comments": [_comment("t3.r1", "good", "t3")]}},
            ]})
        if resource == "comments":
            assert params["parentId"] == "t3"
            return FakeResponse(200, {"items": [_comment(f"t3.r{i}", "reply", "t3") for i in (1, 2, 3)]})
        raise AssertionError(f"unexpected call {resource}")


def _brand(conn) -> BrandConfig:
    bid = conn.execute("INSERT INTO brands (slug, name, aliases) VALUES ('sapphire', 'Sapphire', '{sapphire}') "
                       "RETURNING id").fetchone()["id"]
    conn.commit()
    return BrandConfig(slug="sapphire", name="Sapphire", aliases=["sapphire"], search_name="Sapphire",
                       searches=["Sapphire haul"], youtube_handle=None, website=None, id=bid)


def test_collect_resume_after_quota(db):
    conn, qconn = db
    brand = _brand(conn)
    fake = FakeYouTube()

    # Budget: search(100) + videos(1) + stats refresh(1) + first comment page(1) = 103.
    tracker = QuotaTracker(qconn, ["KEY_A"], daily_limit=103, reserve=0)
    col = Collector(conn, YouTubeClient(tracker, session=fake, max_retries=0), S)
    assert col.discover_search(brand, "Sapphire haul", max_pages=1, limit=50) == 1   # v2 filtered: no brand mention
    with pytest.raises(QuotaExhausted):
        col.collect_comments(limit=10)

    ids = {r["comment_id"] for r in conn.execute("SELECT comment_id FROM comments").fetchall()}
    assert ids == {"t1", "t2"}
    prog = conn.execute("SELECT status, page_token FROM collection_progress WHERE task_type='comments'").fetchone()
    assert prog == {"status": "in_progress", "page_token": "p2"}

    # Next day / another key: resumes from page token p2, fetches the 3 replies, dedupes t3.r1.
    tracker2 = QuotaTracker(qconn, ["KEY_A", "KEY_B"], daily_limit=10_000, reserve=0)
    fake.exhausted_keys = {"KEY_B"}            # KEY_B reports quotaExceeded -> must rotate to KEY_A
    tracker2.pick_key = _prefer(tracker2, "KEY_B")
    col2 = Collector(conn, YouTubeClient(tracker2, session=fake, max_retries=0), S)
    col2.collect_comments(limit=10)

    ids = {r["comment_id"] for r in conn.execute("SELECT comment_id FROM comments").fetchall()}
    assert ids == {"t1", "t2", "t3", "t3.r1", "t3.r2", "t3.r3"}
    thread_calls = [p.get("pageToken") for r, p in fake.calls if r == "commentThreads"]
    assert thread_calls == [None, "p2"]        # page 1 was not fetched again
    v = conn.execute("SELECT comments_status, view_count FROM videos WHERE video_id='v1'").fetchone()
    assert v == {"comments_status": "done", "view_count": 1000}
    assert conn.execute("SELECT count(*) AS n FROM comments WHERE is_reply").fetchone()["n"] == 3

    # Nothing is due again until the recheck date.
    assert col2.videos_due(10) == []
    nra = conn.execute("SELECT next_run_after FROM collection_progress WHERE task_type='comments'").fetchone()
    assert nra["next_run_after"] > dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)


def _prefer(tracker: QuotaTracker, key: str):
    """Make the tracker try `key` first while it still has quota (to exercise rotation)."""
    from app.youtube.quota import key_id
    original = tracker.pick_key

    def pick(cost):
        kid = key_id(key)
        if tracker.remaining().get(kid, 0) >= cost:
            return kid, key
        return original(cost)
    return pick
