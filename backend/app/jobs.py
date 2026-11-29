"""High-level jobs used by the CLI and the scheduler."""
from __future__ import annotations

import logging

from .brands import get_brands
from .catalog.matcher import run_matching
from .catalog.scraper import collect_catalog
from .config import get_settings
from .db import apply_schema, connect, job_lock, refresh_summaries, run_logged
from .nlp.pipeline import mark_all_for_rescoring, run_sentiment
from .youtube.client import YouTubeClient, YouTubeError
from .youtube.collector import Collector
from .youtube.quota import QuotaExhausted, QuotaTracker

log = logging.getLogger(__name__)


def _make_collector(conn, qconn):
    s = get_settings()
    tracker = QuotaTracker(qconn, s.api_keys, s.youtube_daily_quota_per_key, s.youtube_quota_reserve,
                           s.youtube_max_units_per_run)
    return tracker, Collector(conn, YouTubeClient(tracker), s)


def run_collection(brand_slug: str | None = None, comments_only: bool = False, discovery_only: bool = False,
                   max_videos: int | None = None, max_pages_per_video: int | None = None,
                   priced_only: bool = False) -> dict:
    s = get_settings()
    with job_lock("collect"), run_logged("collect") as stats, connect() as conn, connect(autocommit=True) as qconn:
        brands = get_brands(conn, brand_slug)
        tracker, col = _make_collector(conn, qconn)
        available = sum(tracker.remaining().values())
        # Searches cost 100 units each; cap discovery so most quota goes to comments (1 unit = 100 comments).
        discovery_budget = int(available * s.youtube_discovery_share)
        log.info("Quota available today: %d units across %d key(s); discovery budget %d",
                 available, len(tracker.keys), discovery_budget)
        status = "ok"
        try:
            if not comments_only:
                for b in brands:
                    try:
                        col.resolve_channel(b)
                        new = col.discover_uploads(b, s.max_new_videos_per_brand)
                        for q in b.searches:
                            if tracker.units_this_run + 100 > discovery_budget:
                                log.info("Discovery budget reached; remaining searches stay queued")
                                break
                            new += col.discover_search(b, q, s.search_max_pages, s.max_new_videos_per_brand - new)
                    except YouTubeError as exc:
                        conn.rollback()
                        log.error("[%s] discovery failed: %s", b.slug, exc)
                        status = "partial"
            if not discovery_only:
                video_ids = None
                if priced_only:
                    # Only videos with a known price (catalog product or price in title/description)
                    video_ids = [r["video_id"] for r in conn.execute(
                        """SELECT v.video_id FROM videos v LEFT JOIN products p ON p.id = v.product_id
                           WHERE coalesce(p.price_pkr, v.extracted_price_pkr) IS NOT NULL""").fetchall()]
                    log.info("Priced-only: %d videos have a price", len(video_ids))
                col.collect_comments(max_videos or s.max_videos_per_run, max_pages_per_video,
                                     video_ids=video_ids, brand_id=brands[0].id if brand_slug else None)
        except QuotaExhausted as exc:
            log.warning("Stopping collection: %s", exc)
            status = "partial"
        stats.update(col.stats, units_used=tracker.units_this_run, _status=status)
        log.info("Collection finished (%s): %s", status, {k: v for k, v in stats.items() if k != "_status"})
        return dict(stats)


def run_catalog(brand_slug: str | None = None, max_products: int | None = None, force: bool = False) -> dict:
    s = get_settings()
    with run_logged("catalog") as stats, connect() as conn:
        for b in get_brands(conn, brand_slug):
            try:
                stats[b.slug] = collect_catalog(conn, b, s, max_products=max_products, force=force)
            except Exception as exc:     # one broken website must not stop the others
                log.error("[%s] catalog failed: %s", b.slug, exc)
                stats[b.slug] = f"error: {exc}"
                stats["_status"] = "partial"
        return dict(stats)


def run_match(brand_slug: str | None = None, rematch_all: bool = False) -> dict:
    with run_logged("match") as stats, connect() as conn:
        stats.update(run_matching(conn, get_brands(conn, brand_slug), get_settings(), rematch_all))
        return dict(stats)


def run_sentiment_job(limit: int | None = None, rescore: bool = False) -> dict:
    with job_lock("sentiment"), run_logged("sentiment") as stats, connect() as conn:
        if rescore:
            stats["marked_for_rescoring"] = mark_all_for_rescoring(conn)
        stats.update(run_sentiment(conn, get_settings(), limit=limit))
        return dict(stats)


def run_refresh() -> dict:
    with run_logged("refresh") as stats:
        stats.update(refresh_summaries())
        return dict(stats)


def run_daily() -> dict:
    """Full pipeline: catalog (if due) -> collect -> match -> sentiment -> refresh."""
    apply_schema()
    out = {"catalog": run_catalog()}
    try:
        out["collect"] = run_collection()
    except QuotaExhausted as exc:      # e.g. no API keys configured
        log.error("Collection skipped: %s", exc)
        out["collect"] = f"skipped: {exc}"
    out["match"] = run_match()
    out["sentiment"] = run_sentiment_job()
    out["refresh"] = run_refresh()
    return out


def sample_run(brand_slug: str, videos: int = 5, max_comment_pages: int = 3, max_products: int = 60) -> dict:
    """Small end-to-end proof: 1 brand, N videos (~100 + N*pages units)."""
    s = get_settings()
    apply_schema()
    result: dict = {}
    print(f"\n== 1/6 catalog: up to {max_products} products for '{brand_slug}' ==")
    result["catalog"] = run_catalog(brand_slug, max_products=max_products)

    print(f"\n== 2/6 YouTube search: {videos} videos ==")
    with connect() as conn, connect(autocommit=True) as qconn:
        brand = get_brands(conn, brand_slug)[0]
        tracker, col = _make_collector(conn, qconn)
        query = brand.searches[0]
        col.discover_search(brand, query, max_pages=1, limit=videos, max_results=min(50, videos * 3))
        video_ids = [r["video_id"] for r in conn.execute(
            "SELECT video_id FROM videos WHERE brand_id = %s AND discovered_via = %s ORDER BY view_count DESC NULLS LAST LIMIT %s",
            (brand.id, f"search:{query}", videos)).fetchall()]
        # forget this tiny search so the daily job later runs the full query
        conn.execute("DELETE FROM collection_progress WHERE task_type = 'search' AND task_key = %s",
                     (f"{brand.slug}|{query}",))
        conn.commit()
        print(f"   found {len(video_ids)} videos: {video_ids}")

        print(f"\n== 3/6 comments (max {max_comment_pages} pages/video) ==")
        col.collect_comments(len(video_ids), max_comment_pages, video_ids=video_ids)
        result["collect"] = {**col.stats, "units_used": tracker.units_this_run}
        print(f"   {col.stats['comments_new']} new comments, {tracker.units_this_run} quota units used")

    print("\n== 4/6 item matching ==")
    result["match"] = run_match(brand_slug)
    print("\n== 5/6 sentiment ==")
    result["sentiment"] = run_sentiment_job()
    print("\n== 6/6 refresh summaries ==")
    result["refresh"] = run_refresh()

    from .export import export_dataset
    out = s.data_dir.parent / "exports" / f"sample_{brand_slug}.csv"
    rows = export_dataset("csv", out, brand_slug=brand_slug)
    result["export"] = {"path": str(out), "rows": rows}

    with connect() as conn:
        summary = conn.execute(
            """
            SELECT p.name AS item, p.category, p.price_pkr, s.total_comments, s.positive, s.neutral, s.negative,
                   round(s.avg_score::numeric, 3) AS avg_score
            FROM mv_item_summary s JOIN products p ON p.id = s.product_id
            WHERE s.brand_id = (SELECT id FROM brands WHERE slug = %s)
            ORDER BY s.total_comments DESC
            """,
            (brand_slug,),
        ).fetchall()
    print("\n== Result ==")
    for r in summary:
        print(f"  {r['item'][:45]:<45} {r['category']:<14} comments={r['total_comments']:<5} "
              f"+{r['positive']} ={r['neutral']} -{r['negative']} avg={r['avg_score']}")
    print(f"\nDataset exported to {out} ({rows} rows)")
    result["summary"] = [dict(r) for r in summary]
    return result
