"""Video discovery and comment collection, checkpointed in collection_progress.

Every page of results is committed together with its checkpoint (the next
page token), so a run stopped by quota exhaustion, Ctrl+C or a crash resumes
from the last saved page. Comments are upserted by comment_id (deduplicated).
"""
from __future__ import annotations

import datetime as dt
import logging

import psycopg
from psycopg.types.json import Jsonb

from ..brands import BrandConfig
from ..config import Settings
from .client import CommentsDisabled, NotFound, YouTubeClient, YouTubeError
from .quota import QuotaExhausted

log = logging.getLogger(__name__)

MAX_ERROR_ATTEMPTS = 5


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _ts(value: str | None) -> dt.datetime | None:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class Progress:
    """A resumable unit of work (one row in collection_progress)."""

    def __init__(self, conn: psycopg.Connection, task_type: str, task_key: str, brand_id: int | None = None):
        self.conn = conn
        self.row = conn.execute(
            """
            INSERT INTO collection_progress (task_type, task_key, brand_id) VALUES (%s, %s, %s)
            ON CONFLICT (task_type, task_key)
            DO UPDATE SET brand_id = coalesce(EXCLUDED.brand_id, collection_progress.brand_id)
            RETURNING *
            """,
            (task_type, task_key, brand_id),
        ).fetchone()

    @property
    def status(self) -> str:
        return self.row["status"]

    @property
    def page_token(self) -> str | None:
        return self.row["page_token"]

    @property
    def meta(self) -> dict:
        return dict(self.row["meta"] or {})

    def is_due(self) -> bool:
        nra = self.row["next_run_after"]
        if self.status in ("pending", "in_progress"):
            return True
        if self.status == "error" and self.row["attempts"] >= MAX_ERROR_ATTEMPTS:
            return False
        return nra is None or nra <= _now()

    def update(self, **fields) -> None:
        if "meta" in fields:
            fields["meta"] = Jsonb(fields["meta"])
        sets = ", ".join(f"{k} = %s" for k in fields)
        self.row = self.conn.execute(
            f"UPDATE collection_progress SET {sets} WHERE id = %s RETURNING *",
            [*fields.values(), self.row["id"]],
        ).fetchone()

    def advance(self, page_token: str | None, items: int, **extra) -> None:
        self.update(
            status="in_progress",
            page_token=page_token,
            pages_fetched=self.row["pages_fetched"] + 1,
            items_fetched=self.row["items_fetched"] + items,
            last_run_at=_now(),
            **extra,
        )

    def done(self, recheck_after: dt.timedelta | None, items: int = 0, **extra) -> None:
        now = _now()
        self.update(
            status="done",
            page_token=None,
            pages_fetched=self.row["pages_fetched"] + 1,
            items_fetched=self.row["items_fetched"] + items,
            attempts=0,
            last_error=None,
            last_run_at=now,
            completed_at=now,
            next_run_after=(now + recheck_after) if recheck_after else None,
            **extra,
        )

    def failed(self, error: str) -> None:
        attempts = self.row["attempts"] + 1
        self.update(
            status="error",
            attempts=attempts,
            last_error=error[:2000],
            last_run_at=_now(),
            next_run_after=_now() + dt.timedelta(hours=attempts),
        )


class Collector:
    def __init__(self, conn: psycopg.Connection, client: YouTubeClient, settings: Settings):
        self.conn = conn
        self.client = client
        self.s = settings
        self.stats = {
            "videos_new": 0,
            "comments_new": 0,
            "comments_updated": 0,
            "videos_comments_done": 0,
            "videos_comments_disabled": 0,
            "errors": 0,
        }

    # ------------------------------------------------------------------ #
    # Discovery
    # ------------------------------------------------------------------ #
    def resolve_channel(self, brand: BrandConfig) -> None:
        """Look up the official channel's uploads playlist (1 unit, cached in brands)."""
        if brand.uploads_playlist_id or not brand.youtube_handle:
            return
        prog = Progress(self.conn, "channel", brand.slug, brand.id)
        if prog.status in ("error", "done") and not prog.is_due():
            return
        try:
            ch = self.client.channel_by_handle(brand.youtube_handle)
        except (NotFound, YouTubeError) as exc:
            ch, err = None, str(exc)
        else:
            err = "handle not found"
        if not ch:
            log.warning("[%s] YouTube handle %s not resolved (%s). Fix youtube_handle in brands.yaml.",
                        brand.slug, brand.youtube_handle, err)
            prog.update(status="error", last_error=err, attempts=prog.row["attempts"] + 1,
                        next_run_after=_now() + dt.timedelta(days=7))
            self.conn.commit()
            return
        brand.youtube_channel_id = ch["id"]
        brand.uploads_playlist_id = ch["contentDetails"]["relatedPlaylists"]["uploads"]
        self.conn.execute(
            "UPDATE brands SET youtube_channel_id = %s, uploads_playlist_id = %s, updated_at = now() WHERE id = %s",
            (brand.youtube_channel_id, brand.uploads_playlist_id, brand.id),
        )
        prog.done(None)
        self.conn.commit()
        log.info("[%s] Official channel: %s (%s)", brand.slug, ch["snippet"]["title"], ch["id"])

    def discover_uploads(self, brand: BrandConfig, limit: int) -> int:
        """Walk the official channel's uploads playlist (1 unit per 50 videos)."""
        if not brand.uploads_playlist_id or limit <= 0:
            return 0
        prog = Progress(self.conn, "uploads", brand.slug, brand.id)
        if not prog.is_due():
            return 0
        if prog.status in ("done", "error"):
            # A full pass exists: from now on only look for new uploads (newest first).
            prog.update(status="in_progress", page_token=None, meta={"incremental": prog.status == "done"})
        incremental = prog.meta.get("incremental", False)
        token = prog.page_token
        stored_total = 0
        while stored_total < limit:
            data = self.client.playlist_items(brand.uploads_playlist_id, token)
            ids = [it["contentDetails"]["videoId"] for it in data.get("items") or []]
            new_ids = self._unknown_video_ids(ids)[: limit - stored_total]
            stored = self._store_videos(brand, new_ids, "uploads", official=True, require_mention=False)
            stored_total += stored
            token = data.get("nextPageToken")
            if not token or (incremental and not new_ids):
                prog.done(dt.timedelta(days=self.s.uploads_recheck_days), stored, meta={"incremental": True})
                self.conn.commit()
                break
            prog.advance(token, stored)
            self.conn.commit()
        log.info("[%s] uploads: %d new videos", brand.slug, stored_total)
        return stored_total

    def discover_search(self, brand: BrandConfig, query: str, max_pages: int, limit: int,
                        max_results: int = 50) -> int:
        """search.list for one query (100 units per page). Re-runs later look only for newer videos."""
        if limit <= 0:
            return 0
        prog = Progress(self.conn, "search", f"{brand.slug}|{query}", brand.id)
        if not prog.is_due():
            return 0
        if prog.status in ("done", "error"):
            meta = {"cycle_pages": 0}
            if prog.row["completed_at"]:
                since = prog.row["completed_at"] - dt.timedelta(days=2)
                meta.update(order="date", published_after=since.strftime("%Y-%m-%dT%H:%M:%SZ"))
            prog.update(status="in_progress", page_token=None, meta=meta)
        meta = prog.meta
        token = prog.page_token
        stored_total = 0
        while meta.get("cycle_pages", 0) < max_pages and stored_total < limit:
            data = self.client.search_videos(
                query,
                token,
                max_results=max_results,
                order=meta.get("order", "relevance"),
                published_after=meta.get("published_after"),
                region_code=self.s.search_region_code or None,
            )
            ids = [it["id"]["videoId"] for it in data.get("items") or [] if it.get("id", {}).get("videoId")]
            new_ids = self._unknown_video_ids(ids)[: limit - stored_total]
            stored = self._store_videos(brand, new_ids, f"search:{query}", official=False, require_mention=True)
            stored_total += stored
            meta["cycle_pages"] = meta.get("cycle_pages", 0) + 1
            token = data.get("nextPageToken")
            if not token or meta["cycle_pages"] >= max_pages:
                prog.done(dt.timedelta(days=self.s.search_recheck_days), stored, meta=meta)
            else:
                prog.advance(token, stored, meta=meta)
            self.conn.commit()
        log.info("[%s] search '%s': %d new videos", brand.slug, query, stored_total)
        return stored_total

    def _unknown_video_ids(self, ids: list[str]) -> list[str]:
        if not ids:
            return []
        known = {r["video_id"] for r in self.conn.execute(
            "SELECT video_id FROM videos WHERE video_id = ANY(%s)", (ids,)).fetchall()}
        return [i for i in dict.fromkeys(ids) if i not in known]

    def _store_videos(self, brand: BrandConfig, ids: list[str], via: str, official: bool,
                      require_mention: bool) -> int:
        if not ids:
            return 0
        rows = []
        for v in self.client.videos(ids):
            sn, st = v.get("snippet", {}), v.get("statistics", {})
            title, desc, tags = sn.get("title", ""), sn.get("description", ""), sn.get("tags") or []
            if require_mention and not brand.mentioned_in(title, desc, " ".join(tags), sn.get("channelTitle", "")):
                continue
            is_official = official or bool(brand.youtube_channel_id and sn.get("channelId") == brand.youtube_channel_id)
            rows.append((
                v["id"], brand.id, title, desc, tags, sn.get("channelId"), sn.get("channelTitle"),
                _ts(sn.get("publishedAt")), _int(st.get("viewCount")), _int(st.get("likeCount")),
                _int(st.get("commentCount")), is_official, via,
            ))
        if rows:
            with self.conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO videos (video_id, brand_id, title, description, tags, channel_id, channel_name,
                                        published_at, view_count, like_count, comment_count, is_official, discovered_via)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (video_id) DO NOTHING
                    """,
                    rows,
                )
        self.stats["videos_new"] += len(rows)
        return len(rows)

    # ------------------------------------------------------------------ #
    # Comments
    # ------------------------------------------------------------------ #
    def videos_due(self, limit: int, video_ids: list[str] | None = None,
                   brand_id: int | None = None) -> list[dict]:
        return self.conn.execute(
            """
            SELECT v.video_id, v.brand_id, v.product_id, v.published_at
            FROM videos v
            LEFT JOIN collection_progress p ON p.task_type = 'comments' AND p.task_key = v.video_id
            WHERE v.comments_status NOT IN ('disabled', 'gone')
              AND (%(ids)s::text[] IS NULL OR v.video_id = ANY(%(ids)s))
              AND (%(brand)s::int IS NULL OR v.brand_id = %(brand)s)
              AND (p.id IS NULL
                   OR p.status IN ('pending', 'in_progress')
                   OR (p.status = 'error' AND p.attempts < %(max_attempts)s AND p.next_run_after <= now())
                   OR (p.status = 'done' AND p.next_run_after <= now()))
            ORDER BY (p.status = 'in_progress') DESC NULLS LAST,
                     (p.id IS NULL) DESC,
                     v.view_count DESC NULLS LAST
            LIMIT %(limit)s
            """,
            {"ids": video_ids, "brand": brand_id, "limit": limit, "max_attempts": MAX_ERROR_ATTEMPTS},
        ).fetchall()

    def collect_comments(self, limit: int, max_pages_per_video: int | None = None,
                         video_ids: list[str] | None = None, brand_id: int | None = None) -> None:
        videos = self.videos_due(limit, video_ids, brand_id)
        log.info("Collecting comments for %d videos", len(videos))
        videos = self._refresh_video_stats(videos)
        for i, v in enumerate(videos, 1):
            self._collect_video(v, max_pages_per_video)
            if i % 25 == 0:
                log.info("Comments: %d/%d videos processed, %d new comments so far",
                         i, len(videos), self.stats["comments_new"])

    def _refresh_video_stats(self, videos: list[dict]) -> list[dict]:
        """Update view/like/comment counts (1 unit per 50 videos) and drop deleted videos."""
        if not videos:
            return videos
        items = {v["id"]: v for v in self.client.videos([v["video_id"] for v in videos])}
        alive = []
        for v in videos:
            item = items.get(v["video_id"])
            if item is None:
                self.conn.execute("UPDATE videos SET comments_status = 'gone', updated_at = now() WHERE video_id = %s",
                                  (v["video_id"],))
                continue
            st = item.get("statistics", {})
            self.conn.execute(
                """UPDATE videos SET view_count = %s, like_count = %s, comment_count = %s, updated_at = now()
                   WHERE video_id = %s""",
                (_int(st.get("viewCount")), _int(st.get("likeCount")), _int(st.get("commentCount")), v["video_id"]),
            )
            alive.append(v)
        self.conn.commit()
        return alive

    def _recheck_delta(self, published_at: dt.datetime | None) -> dt.timedelta:
        recent = published_at and published_at > _now() - dt.timedelta(days=30)
        return dt.timedelta(days=self.s.comment_recheck_days_recent if recent else self.s.comment_recheck_days_old)

    def _collect_video(self, video: dict, max_pages: int | None) -> None:
        vid = video["video_id"]
        prog = Progress(self.conn, "comments", vid, video["brand_id"])
        if prog.status == "done":
            # Re-crawl newest-first and stop at the first page with nothing new.
            prog.update(status="in_progress", page_token=None, meta={"incremental": True})
        elif prog.status == "error":
            prog.update(status="in_progress")
        incremental = prog.meta.get("incremental", False)
        token = prog.page_token
        self.conn.execute("UPDATE videos SET comments_status = 'in_progress' WHERE video_id = %s", (vid,))
        pages = 0
        try:
            while True:
                data = self.client.comment_threads(vid, token)
                rows, reply_threads = [], []
                for th in data.get("items") or []:
                    top = th["snippet"]["topLevelComment"]
                    total_replies = th["snippet"].get("totalReplyCount", 0)
                    rows.append(self._comment_row(top, video, is_reply=False, parent_id=None, reply_count=total_replies))
                    embedded = (th.get("replies") or {}).get("comments") or []
                    rows.extend(self._comment_row(r, video, True, top["id"], 0) for r in embedded)
                    if total_replies > len(embedded):
                        reply_threads.append((top["id"], total_replies))
                stale_threads = self._threads_needing_replies(reply_threads)
                new_ids = self._upsert_comments(rows)
                for parent_id in stale_threads:
                    self._collect_replies(parent_id, video)
                pages += 1
                token = data.get("nextPageToken")
                if not token or (incremental and not new_ids):
                    prog.done(self._recheck_delta(video["published_at"]), len(rows), meta={})
                    self.conn.execute(
                        "UPDATE videos SET comments_status = 'done', comments_fetched_at = now() WHERE video_id = %s",
                        (vid,))
                    self.conn.commit()
                    self.stats["videos_comments_done"] += 1
                    return
                prog.advance(token, len(rows))
                self.conn.commit()
                if max_pages and pages >= max_pages:
                    log.info("Video %s: page cap %d reached, will resume next run", vid, max_pages)
                    return
        except CommentsDisabled:
            prog.done(dt.timedelta(days=60), meta={"comments_disabled": True})
            self.conn.execute("UPDATE videos SET comments_status = 'disabled' WHERE video_id = %s", (vid,))
            self.conn.commit()
            self.stats["videos_comments_disabled"] += 1
        except NotFound:
            prog.done(None, meta={"gone": True})
            self.conn.execute("UPDATE videos SET comments_status = 'gone' WHERE video_id = %s", (vid,))
            self.conn.commit()
        except QuotaExhausted:
            self.conn.commit()   # keep comments already inserted for this page; token was not advanced
            raise
        except YouTubeError as exc:
            self.conn.rollback()
            log.error("Video %s failed: %s", vid, exc)
            prog = Progress(self.conn, "comments", vid, video["brand_id"])
            prog.failed(str(exc))
            self.conn.execute("UPDATE videos SET comments_status = 'error' WHERE video_id = %s", (vid,))
            self.conn.commit()
            self.stats["errors"] += 1

    def _threads_needing_replies(self, threads: list[tuple[str, int]]) -> list[str]:
        """Threads that are new or whose reply count changed since we last saw them."""
        if not threads:
            return []
        known = {r["comment_id"]: r["reply_count"] for r in self.conn.execute(
            "SELECT comment_id, reply_count FROM comments WHERE comment_id = ANY(%s)",
            ([t[0] for t in threads],)).fetchall()}
        return [tid for tid, total in threads if known.get(tid) != total]

    def _collect_replies(self, parent_id: str, video: dict) -> None:
        token = None
        while True:
            data = self.client.comment_replies(parent_id, token)
            rows = [self._comment_row(c, video, True, parent_id, 0) for c in data.get("items") or []]
            self._upsert_comments(rows)
            token = data.get("nextPageToken")
            if not token:
                return

    @staticmethod
    def _comment_row(c: dict, video: dict, is_reply: bool, parent_id: str | None, reply_count: int) -> tuple:
        sn = c["snippet"]
        return (
            c["id"],
            video["video_id"],
            video["brand_id"],
            video["product_id"],
            parent_id,
            is_reply,
            sn.get("authorDisplayName"),
            (sn.get("authorChannelId") or {}).get("value"),
            sn.get("textOriginal") or sn.get("textDisplay") or "",
            sn.get("likeCount", 0) or 0,
            reply_count,
            _ts(sn.get("publishedAt")),
            _ts(sn.get("updatedAt")),
        )

    def _upsert_comments(self, rows: list[tuple]) -> set[str]:
        """Insert or refresh comments; returns the ids that were new."""
        if not rows:
            return set()
        rows = list({r[0]: r for r in rows}.values())    # dedupe within the batch
        ids = [r[0] for r in rows]
        existing = {r["comment_id"] for r in self.conn.execute(
            "SELECT comment_id FROM comments WHERE comment_id = ANY(%s)", (ids,)).fetchall()}
        with self.conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO comments (comment_id, video_id, brand_id, product_id, parent_id, is_reply, author,
                                      author_channel_id, comment_text, like_count, reply_count, published_at,
                                      updated_at_yt)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (comment_id) DO UPDATE SET
                    like_count = EXCLUDED.like_count,
                    reply_count = GREATEST(comments.reply_count, EXCLUDED.reply_count),
                    updated_at_yt = EXCLUDED.updated_at_yt,
                    needs_scoring = comments.needs_scoring
                                    OR comments.comment_text IS DISTINCT FROM EXCLUDED.comment_text,
                    comment_text = EXCLUDED.comment_text,
                    fetched_at = now()
                """,
                rows,
            )
        new_ids = set(ids) - existing
        self.stats["comments_new"] += len(new_ids)
        self.stats["comments_updated"] += len(existing)
        return new_ids
