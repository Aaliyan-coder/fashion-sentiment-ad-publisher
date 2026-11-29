"""Command line interface.  Run from the backend/ folder:   python -m app.cli --help"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Optional

import typer

from .config import get_settings

app = typer.Typer(add_completion=False, no_args_is_help=True, pretty_exceptions_enable=False, help="PK Fashion Sentiment pipeline")


def _setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    for noisy in ("urllib3", "requests_cache", "httpx", "filelock"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    # Windows consoles default to cp1252; Urdu text needs UTF-8
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


@app.callback()
def main(verbose: bool = typer.Option(False, "--verbose", "-v")) -> None:
    _setup_logging(verbose)


def _print(obj) -> None:
    typer.echo(json.dumps(obj, indent=2, default=str, ensure_ascii=False))


@app.command("init-db")
def init_db() -> None:
    """Create/upgrade all tables, indexes and materialized views, and sync brands."""
    from .brands import sync_brands
    from .db import apply_schema, connect

    apply_schema()
    with connect() as conn:
        brands = sync_brands(conn)
    typer.echo(f"Database ready. {len(brands)} brands: {', '.join(b.slug for b in brands)}")


@app.command("sync-brands")
def sync_brands_cmd() -> None:
    """Load config/brands.yaml into the database."""
    from .brands import sync_brands
    from .db import connect

    with connect() as conn:
        for b in sync_brands(conn):
            typer.echo(f"  {b.slug:<18} {b.name:<24} {len(b.searches)} searches  active={b.active}")


@app.command()
def catalog(brand: Optional[str] = typer.Option(None, help="brand slug (default: all)"),
            max_products: Optional[int] = typer.Option(None),
            force: bool = typer.Option(False, help="ignore the weekly schedule")) -> None:
    """Collect product catalogs (name, category, price, URL) from brand websites."""
    from .jobs import run_catalog

    _print(run_catalog(brand, max_products, force))


@app.command("catalog-import")
def catalog_import(path: Path) -> None:
    """Import products from a CSV: brand_slug,name,category,price_pkr,url,sku,collection."""
    from .catalog.scraper import import_catalog_csv
    from .db import connect

    with connect() as conn:
        typer.echo(f"Imported {import_catalog_csv(conn, path, get_settings())} products")


@app.command()
def collect(brand: Optional[str] = typer.Option(None, help="brand slug (default: all active)"),
            comments_only: bool = typer.Option(False, help="skip video discovery"),
            discovery_only: bool = typer.Option(False, help="only find videos, no comments"),
            max_videos: Optional[int] = typer.Option(None, help="max videos to fetch comments for"),
            max_pages_per_video: Optional[int] = typer.Option(None),
            priced_only: bool = typer.Option(False, help="only collect comments for videos with a known price")) -> None:
    """Discover videos and collect comments from the YouTube Data API (resumable)."""
    from .jobs import run_collection

    _print(run_collection(brand, comments_only, discovery_only, max_videos, max_pages_per_video, priced_only))


@app.command()
def match(brand: Optional[str] = typer.Option(None),
          rematch_all: bool = typer.Option(False, help="re-match every video, not just new ones")) -> None:
    """Link videos (and their comments) to catalog products or General / <category>."""
    from .jobs import run_match

    _print(run_match(brand, rematch_all))


@app.command()
def sentiment(limit: Optional[int] = typer.Option(None, help="max comments this run"),
              rescore: bool = typer.Option(False, help="re-score ALL comments (after changing the model)")) -> None:
    """Clean, detect language, tag aspects and score sentiment for unscored comments."""
    from .jobs import run_sentiment_job

    _print(run_sentiment_job(limit, rescore))


@app.command()
def refresh() -> None:
    """Refresh the pre-aggregated summary views used by the website."""
    from .jobs import run_refresh

    _print(run_refresh())


@app.command()
def daily() -> None:
    """Full pipeline once: catalog (if due) -> collect -> match -> sentiment -> refresh."""
    from .jobs import run_daily

    _print(run_daily())


@app.command("sample-run")
def sample_run_cmd(brand: str = typer.Option("khaadi"), videos: int = typer.Option(5),
                   max_comment_pages: int = typer.Option(3), max_products: int = typer.Option(60)) -> None:
    """Small end-to-end proof: one brand, a few videos (~100-150 quota units)."""
    from .jobs import sample_run

    sample_run(brand, videos, max_comment_pages, max_products)


@app.command()
def export(fmt: str = typer.Option("csv", "--format", help="csv | parquet"),
           out: Optional[Path] = typer.Option(None),
           brand: Optional[str] = typer.Option(None),
           limit: Optional[int] = typer.Option(None)) -> None:
    """Export the dataset (one row per comment) to CSV or Parquet."""
    from .export import export_dataset

    out = out or get_settings().data_dir.parent / "exports" / f"comments_{brand or 'all'}.{fmt}"
    n = export_dataset(fmt, out, brand, limit)
    typer.echo(f"Wrote {n} rows to {out}")


@app.command()
def quota() -> None:
    """Show today's quota usage per API key."""
    from .db import connect
    from .youtube.quota import QuotaTracker

    s = get_settings()
    with connect(autocommit=True) as conn:
        _print(QuotaTracker(conn, s.api_keys, s.youtube_daily_quota_per_key, s.youtube_quota_reserve).summary())


@app.command()
def status() -> None:
    """Dataset size, collection progress and recent runs."""
    from .db import connect

    with connect() as conn:
        counts = conn.execute(
            """
            SELECT (SELECT count(*) FROM brands) AS brands,
                   (SELECT count(*) FROM products WHERE NOT is_general) AS catalog_products,
                   (SELECT count(*) FROM videos) AS videos,
                   (SELECT count(*) FROM comments) AS comments,
                   (SELECT count(*) FROM comments WHERE needs_scoring) AS comments_unscored,
                   (SELECT count(*) FROM sentiment) AS scored,
                   (SELECT count(*) FROM labels) AS hand_labels
            """
        ).fetchone()
        progress = conn.execute(
            "SELECT task_type, status, count(*) AS n FROM collection_progress GROUP BY 1, 2 ORDER BY 1, 2"
        ).fetchall()
        runs = conn.execute(
            "SELECT job, started_at, finished_at, status FROM run_log ORDER BY id DESC LIMIT 10"
        ).fetchall()
    _print({"counts": counts, "progress": progress, "recent_runs": runs})


@app.command()
def label(target: int = typer.Option(500, help="total labels wanted"),
          labeler: str = typer.Option("me")) -> None:
    """Hand-label comments in the terminal (stratified by language)."""
    from .db import connect
    from .nlp.evaluation import label_interactive

    with connect() as conn:
        label_interactive(conn, target, labeler)


@app.command("label-export")
def label_export(target: int = typer.Option(500), out: Optional[Path] = typer.Option(None)) -> None:
    """Write a CSV of comments to label in Excel/Google Sheets (default data/to_label.csv)."""
    from .db import connect
    from .nlp.evaluation import export_for_labeling

    with connect() as conn:
        export_for_labeling(conn, target, out or get_settings().data_dir / "to_label.csv")


@app.command("label-import")
def label_import(path: Path, labeler: str = typer.Option("me")) -> None:
    """Import a labelled CSV (columns comment_id,label)."""
    from .db import connect
    from .nlp.evaluation import import_labels

    with connect() as conn:
        import_labels(conn, path, labeler)


@app.command()
def evaluate(model: Optional[str] = typer.Option(None, help="model name or local path (default: SENTIMENT_MODEL)"),
             split: Optional[str] = typer.Option(None, help="train | test (default: all labels)"),
             text_mode: Optional[str] = typer.Option(None, help="demojized | raw")) -> None:
    """Accuracy and macro-F1 per language against your hand labels."""
    from .db import connect
    from .nlp.evaluation import evaluate as run_eval

    with connect() as conn:
        run_eval(conn, get_settings(), model, split, text_mode)


@app.command()
def finetune(out: Optional[Path] = typer.Option(None, help="default: models/sentiment-finetuned"),
             epochs: int = typer.Option(4), lr: float = typer.Option(2e-5), batch_size: int = typer.Option(16),
             min_roman_f1: float = typer.Option(0.65, help="skip fine-tuning if Roman Urdu F1 is already above"),
             force: bool = typer.Option(False)) -> None:
    """Fine-tune the sentiment model on your labels if Roman Urdu accuracy is weak."""
    from .db import connect
    from .nlp.evaluation import finetune as run_ft

    with connect() as conn:
        out = (out or get_settings().data_dir.parent / "models" / "sentiment-finetuned").resolve()
        run_ft(conn, get_settings(), out, epochs, lr, batch_size, min_roman_f1, force)


@app.command("seed-demo")
def seed_demo_cmd(comments_per_product: int = typer.Option(120)) -> None:
    """Insert clearly-marked synthetic DEMO data to try the website without an API key."""
    from .demo import seed_demo

    _print(seed_demo(comments_per_product))


@app.command("purge-demo")
def purge_demo_cmd() -> None:
    """Delete all DEMO data."""
    from .demo import purge_demo

    _print(purge_demo())


if __name__ == "__main__":
    app()
