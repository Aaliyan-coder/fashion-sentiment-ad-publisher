"""Synthetic DEMO data so the website can be tried before any API key exists.

Everything created here is clearly marked (video ids 'demo_...', products with
source='demo' and "DEMO" in the name, model_name='demo-seed') and is removed
with `python -m app.cli purge-demo`. Never mix demo data into real analysis.
"""
from __future__ import annotations

import datetime as dt
import random

from .brands import get_brands
from .config import get_settings
from .db import connect, refresh_summaries
from .nlp.clean import clean_comment
from .nlp.language import detect_language
from .text_rules import aspect_rules

TEMPLATES = {
    "positive": {
        "english": ["Absolutely love this suit, the fabric quality is amazing ❤️",
                    "Beautiful design and colours, totally worth the price",
                    "Ordered last week, delivery was quick and the fit is perfect",
                    "Gorgeous embroidery, my mom loved it 😍", "Best lawn collection this year!"],
        "roman_urdu": ["Bohat khubsurat design hai, kapra bhi acha hai",
                       "Mashallah bohat pyara suit hai 😍",
                       "Qeemat ke hisaab se zabardast quality hai",
                       "Maine order kiya tha, delivery jaldi aa gayi, bohat pasand aya"],
        "urdu": ["بہت خوبصورت ڈیزائن ہے، کپڑا بھی اچھا ہے", "ماشاءاللہ بہت پیارا سوٹ ہے"],
        "mixed": ["Design bohat beautiful hai, quality bhi best hai", "Love this suit, rang bohat pyara hai ❤️"],
    },
    "neutral": {
        "english": ["What is the price of the second suit?", "Is this available in medium size?",
                    "Which fabric is this, lawn or cambric?", "Please share the article code"],
        "roman_urdu": ["Is suit ki qeemat kya hai?", "Ye medium size mein mil jaye ga?",
                       "Article number kya hai is ka?"],
        "urdu": ["اس سوٹ کی قیمت کیا ہے؟", "کیا یہ میڈیم سائز میں دستیاب ہے؟"],
        "mixed": ["Price kya hai is suit ki please batayein", "Delivery kitne din mein hoti hai Lahore mein?"],
    },
    "negative": {
        "english": ["Very disappointed, the colour faded after the first wash",
                    "Too expensive for this quality", "Delivery took three weeks and the size was wrong",
                    "Fabric is thin and see through, not worth it 👎"],
        "roman_urdu": ["Bilkul bekar quality hai, paise zaya ho gaye", "Bohat mehnga hai aur kapra bhi patla hai",
                       "Delivery bohat late aayi aur size bhi chota tha"],
        "urdu": ["بہت مہنگا ہے اور کپڑا بھی اچھا نہیں", "ڈیلیوری بہت دیر سے آئی"],
        "mixed": ["Quality bilkul achi nahi hai, very disappointed", "Itna expensive aur fitting bhi kharab"],
    },
}
PRODUCTS = [
    ("DEMO Printed Lawn 3-Piece Suit - Summer '26", "lawn", 4990),
    ("DEMO Embroidered Cambric Kurta", "kurta", 3290),
    ("DEMO Unstitched Khaddar 2-Piece", "unstitched", 6500),
    ("DEMO Classic Nida Abaya", "abaya", 8990),
]
LANG_WEIGHTS = {"english": 0.35, "roman_urdu": 0.35, "urdu": 0.15, "mixed": 0.15}


def _probs(label: str, rng: random.Random) -> tuple[float, float, float, float, float]:
    conf = rng.uniform(0.55, 0.97)
    rest = 1 - conf
    split = rng.uniform(0.2, 0.8)
    if label == "positive":
        pp, pu, pn = conf, rest * split, rest * (1 - split)
    elif label == "negative":
        pn, pu, pp = conf, rest * split, rest * (1 - split)
    else:
        pu, pp, pn = conf, rest * split, rest * (1 - split)
    return round((pp - pn + 1) / 2, 4), round(conf, 4), round(pn, 4), round(pu, 4), round(pp, 4)


def seed_demo(comments_per_product: int = 120, seed: int = 7) -> dict:
    rng = random.Random(seed)
    rules = aspect_rules(str(get_settings().aspects_config))
    now = dt.datetime.now(dt.timezone.utc)
    stats = {"products": 0, "videos": 0, "comments": 0}
    with connect() as conn:
        for b in get_brands(conn):
            for pi, (name, cat, price) in enumerate(PRODUCTS):
                pid = conn.execute(
                    """
                    INSERT INTO products (brand_id, external_id, name, category, price_pkr, url, source)
                    VALUES (%s, %s, %s, %s, %s, NULL, 'demo')
                    ON CONFLICT (brand_id, external_id) DO UPDATE SET name = EXCLUDED.name
                    RETURNING id
                    """,
                    (b.id, f"demo:{pi}", name, cat, price + rng.choice([0, 500, 1000])),
                ).fetchone()["id"]
                stats["products"] += 1
                pos_share = rng.uniform(0.35, 0.75)
                neg_share = rng.uniform(0.08, 0.35) * (1 - pos_share)
                comment_rows, sentiment_rows = [], []
                for vi in range(2):
                    vid = f"demo_{b.slug}_{pi}_{vi}"
                    published = now - dt.timedelta(days=rng.randint(30, 540))
                    conn.execute(
                        """
                        INSERT INTO videos (video_id, brand_id, title, description, channel_name, published_at,
                                            view_count, like_count, comment_count, discovered_via, product_id,
                                            item_category, match_confidence, match_method, matched_at,
                                            comments_status)
                        VALUES (%s, %s, %s, 'Synthetic demo video', 'DEMO CHANNEL', %s, %s, %s, %s, 'demo',
                                %s, %s, 1.0, 'demo', now(), 'done')
                        ON CONFLICT (video_id) DO NOTHING
                        """,
                        (vid, b.id, f"DEMO - {b.search_name} {cat} haul #{vi + 1}", published,
                         rng.randint(5_000, 400_000), rng.randint(100, 9_000), comments_per_product // 2,
                         pid, cat),
                    )
                    stats["videos"] += 1
                    for ci in range(comments_per_product // 2):
                        r = rng.random()
                        label = "positive" if r < pos_share else "negative" if r < pos_share + neg_share else "neutral"
                        lang = rng.choices(list(LANG_WEIGHTS), weights=list(LANG_WEIGHTS.values()))[0]
                        text = rng.choice(TEMPLATES[label][lang])
                        cid = f"demo_c_{b.slug}_{pi}_{vi}_{ci}"
                        c = clean_comment(text)
                        when = published + dt.timedelta(days=rng.randint(0, 400), minutes=rng.randint(0, 1440))
                        comment_rows.append((cid, vid, b.id, pid, ci % 7 == 0, f"demo_user_{rng.randint(1, 999)}",
                                             text, c.text, detect_language(c.text_raw_emoji),
                                             int(rng.paretovariate(1.2)) - 1, min(when, now)))
                        sentiment_rows.append((cid, label, *_probs(label, rng), rules.all(c.text)))
                with conn.cursor() as cur:
                    cur.executemany(
                        """
                        INSERT INTO comments (comment_id, video_id, brand_id, product_id, is_reply, author,
                                              comment_text, clean_text, language, like_count, published_at,
                                              needs_scoring)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, FALSE)
                        ON CONFLICT (comment_id) DO NOTHING
                        """,
                        comment_rows,
                    )
                    cur.executemany(
                        """
                        INSERT INTO sentiment (comment_id, label, score, confidence, prob_negative, prob_neutral,
                                               prob_positive, aspects, model_name)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'demo-seed')
                        ON CONFLICT (comment_id) DO NOTHING
                        """,
                        sentiment_rows,
                    )
                stats["comments"] += len(comment_rows)
        conn.commit()
    refresh_summaries()
    return stats


def purge_demo() -> dict:
    with connect() as conn:
        c = conn.execute(r"DELETE FROM comments WHERE video_id LIKE 'demo\_%'").rowcount
        v = conn.execute(r"DELETE FROM videos WHERE video_id LIKE 'demo\_%'").rowcount
        p = conn.execute("DELETE FROM products WHERE source = 'demo'").rowcount
        conn.commit()
    refresh_summaries()
    return {"comments": c, "videos": v, "products": p}
