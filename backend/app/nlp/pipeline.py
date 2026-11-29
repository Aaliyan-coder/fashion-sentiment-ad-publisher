"""Score every comment flagged needs_scoring: clean -> spam check -> language ->
aspects -> transformer sentiment. Only new/changed comments are processed."""
from __future__ import annotations

import logging
import time

import psycopg

from ..config import Settings
from ..text_rules import aspect_rules
from .clean import clean_comment
from .language import detect_language

log = logging.getLogger(__name__)


def model_input(clean_demojized: str, clean_raw: str, mode: str) -> str:
    return clean_raw if mode == "raw" else clean_demojized


def run_sentiment(conn: psycopg.Connection, settings: Settings, limit: int | None = None,
                  model=None) -> dict:
    rules = aspect_rules(str(settings.aspects_config))
    stats = {"processed": 0, "scored": 0, "spam": 0, "seconds": 0.0}
    t0 = time.perf_counter()
    batch_size = settings.sentiment_db_batch
    while limit is None or stats["processed"] < limit:
        take = batch_size if limit is None else min(batch_size, limit - stats["processed"])
        rows = conn.execute(
            "SELECT comment_id, comment_text FROM comments WHERE needs_scoring ORDER BY comment_id LIMIT %s",
            (take,),
        ).fetchall()
        if not rows:
            break
        if model is None:
            from .model import SentimentModel   # heavy import only when there is work to do
            model = SentimentModel(settings.sentiment_model, settings.sentiment_batch_size,
                                   settings.sentiment_max_length)

        cleaned = [clean_comment(r["comment_text"]) for r in rows]
        updates, to_score = [], []
        for r, c in zip(rows, cleaned):
            lang = detect_language(c.text_raw_emoji)
            updates.append((c.text, lang, c.is_spam, r["comment_id"]))
            if not c.is_spam:
                to_score.append((r["comment_id"], c, lang))
        preds = model.predict([model_input(c.text, c.text_raw_emoji, settings.sentiment_text_mode)
                               for _, c, _ in to_score]) if to_score else []

        with conn.cursor() as cur:
            cur.executemany(
                "UPDATE comments SET clean_text = %s, language = %s, is_spam = %s, needs_scoring = FALSE "
                "WHERE comment_id = %s",
                updates,
            )
            cur.executemany(
                """
                INSERT INTO sentiment (comment_id, label, score, confidence, prob_negative, prob_neutral,
                                       prob_positive, aspects, model_name, scored_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (comment_id) DO UPDATE SET
                    label = EXCLUDED.label, score = EXCLUDED.score, confidence = EXCLUDED.confidence,
                    prob_negative = EXCLUDED.prob_negative, prob_neutral = EXCLUDED.prob_neutral,
                    prob_positive = EXCLUDED.prob_positive, aspects = EXCLUDED.aspects,
                    model_name = EXCLUDED.model_name, scored_at = now()
                """,
                [
                    (cid, p.label, p.score, p.confidence, p.prob_negative, p.prob_neutral, p.prob_positive,
                     rules.all(c.text), model.model_name)
                    for (cid, c, _), p in zip(to_score, preds)
                ],
            )
            # spam comments must not keep a stale score from before they were flagged
            spam_ids = [u[3] for u in updates if u[2]]
            if spam_ids:
                cur.execute("DELETE FROM sentiment WHERE comment_id = ANY(%s)", (spam_ids,))
        conn.commit()
        stats["processed"] += len(rows)
        stats["scored"] += len(to_score)
        stats["spam"] += len(rows) - len(to_score)
        rate = stats["processed"] / max(time.perf_counter() - t0, 1e-6)
        log.info("Sentiment: %d processed (%d scored, %d spam) - %.1f comments/s",
                 stats["processed"], stats["scored"], stats["spam"], rate)
    stats["seconds"] = round(time.perf_counter() - t0, 1)
    return stats


def mark_all_for_rescoring(conn: psycopg.Connection) -> int:
    n = conn.execute("UPDATE comments SET needs_scoring = TRUE WHERE NOT needs_scoring").rowcount
    conn.commit()
    return n
