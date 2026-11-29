"""Export the flat comment dataset (v_comment_dataset) to CSV or Parquet, streaming."""
from __future__ import annotations

import datetime as dt
import decimal
import logging
from pathlib import Path

from psycopg import sql

from .db import connect

log = logging.getLogger(__name__)

COLUMNS = [
    ("brand", "string"), ("brand_slug", "string"), ("item", "string"), ("item_category", "string"),
    ("price", "float64"), ("price_source", "string"), ("match_confidence", "float32"),
    ("video_id", "string"), ("video_title", "string"), ("channel_name", "string"),
    ("video_published_at", "timestamp"), ("view_count", "int64"),
    ("comment_id", "string"), ("comment_text", "string"), ("author", "string"), ("like_count", "int64"),
    ("published_at", "timestamp"), ("is_reply", "bool"), ("language", "string"),
    ("sentiment", "string"), ("sentiment_score", "float32"), ("sentiment_confidence", "float32"),
    ("aspects", "string"),
]


def _query(brand_slug: str | None, limit: int | None) -> sql.Composed:
    q = sql.SQL("SELECT {cols} FROM v_comment_dataset").format(
        cols=sql.SQL(", ").join(sql.Identifier(c) for c, _ in COLUMNS))
    if brand_slug:
        q += sql.SQL(" WHERE brand_slug = {}").format(sql.Literal(brand_slug))
    q += sql.SQL(" ORDER BY published_at")
    if limit:
        q += sql.SQL(" LIMIT {}").format(sql.Literal(int(limit)))
    return q


def export_dataset(fmt: str, out: Path, brand_slug: str | None = None, limit: int | None = None) -> int:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "csv":
        return _export_csv(out, brand_slug, limit)
    if fmt == "parquet":
        return _export_parquet(out, brand_slug, limit)
    raise ValueError("format must be csv or parquet")


def _export_csv(out: Path, brand_slug: str | None, limit: int | None) -> int:
    with connect() as conn, conn.cursor() as cur, out.open("wb") as f:
        f.write("﻿".encode())                       # BOM: Excel then shows Urdu correctly
        copy_sql = sql.SQL("COPY ({}) TO STDOUT WITH (FORMAT csv, HEADER true)").format(_query(brand_slug, limit))
        with cur.copy(copy_sql) as copy:
            for chunk in copy:
                f.write(chunk)
        n = cur.rowcount
    log.info("Exported %d rows to %s", n, out)
    return n


def _export_parquet(out: Path, brand_slug: str | None, limit: int | None) -> int:
    import pyarrow as pa
    import pyarrow.parquet as pq

    types = {"string": pa.string(), "float64": pa.float64(), "float32": pa.float32(), "int64": pa.int64(),
             "bool": pa.bool_(), "timestamp": pa.timestamp("us", tz="UTC")}
    schema = pa.schema([(c, types[t]) for c, t in COLUMNS])

    def fix(v):
        return float(v) if isinstance(v, decimal.Decimal) else v

    n = 0
    with connect() as conn, conn.cursor(name="export_cursor") as cur:
        cur.itersize = 50_000
        cur.execute(_query(brand_slug, limit))
        with pq.ParquetWriter(str(out), schema, compression="zstd") as writer:
            while True:
                rows = cur.fetchmany(50_000)
                if not rows:
                    break
                batch = {c: [fix(r[c]) for r in rows] for c, _ in COLUMNS}
                for c, t in COLUMNS:
                    if t == "timestamp":
                        batch[c] = [v.astimezone(dt.timezone.utc) if v else None for v in batch[c]]
                writer.write_table(pa.Table.from_pydict(batch, schema=schema))
                n += len(rows)
    log.info("Exported %d rows to %s", n, out)
    return n
