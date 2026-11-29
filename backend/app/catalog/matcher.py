"""Link each video to a catalog product (fuzzy matching with rapidfuzz), or to
"General / <category>" when no specific product can be identified."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

import psycopg
from rapidfuzz import fuzz, process

from ..brands import BrandConfig
from ..config import Settings
from ..text_rules import KeywordRules, category_rules, detect_category, normalize
from .prices import best_price

log = logging.getLogger(__name__)

# Words that appear in many product names and therefore identify nothing.
GENERIC_TOKENS = set("""
piece pieces pc pcs suit suits unstitched stitched unstiched printed print prints embroidered embroidery
lawn shirt shirts dupatta dupattas trouser trousers shalwar salwar kameez kurta kurti kurtis dress dresses
collection collections new latest women womens woman ladies girls men mens review reviews haul unboxing
vol volume design designs edition summer winter spring autumn fall eid festive luxury pret formal formals
sale top tops bottom bottoms cotton khaddar khadar linen silk chiffon cambric jacquard dyed solid plain
digital karandi marina velvet organza net viscose wool the and with for of by in on a an ready to wear
two three one set 1pc 2pc 3pc rtw article code price rs pkr only buy online shop
black white red blue green pink yellow orange purple maroon grey gray brown beige navy teal mustard
off olive peach mint golden gold silver cream skin multi multicolor
""".split())

_CODE = re.compile(r"^(?=[a-z]*\d)(?=\d*[a-z])[a-z0-9]{4,}$|^\d{5,}$")
_YEAR = re.compile(r"^(19|20)\d{2}$")


@dataclass
class MatchResult:
    product_id: int | None
    category: str
    confidence: float
    method: str          # code | fuzzy | general | ambiguous


@dataclass
class _Entry:
    id: int
    category: str
    norm: str
    distinctive: set[str]
    codes: set[str]


class ProductMatcher:
    def __init__(self, products: list[dict], brand: BrandConfig, rules: KeywordRules, threshold: float = 0.72):
        self.brand = brand
        self.rules = rules
        self.threshold = threshold
        alias_tokens = {t for a in brand.aliases + [brand.name, brand.search_name] for t in normalize(a).split()}
        self.entries: list[_Entry] = []
        self.index: dict[str, set[int]] = {}
        for p in products:
            norm = self._strip_brand(normalize(p["name"]))
            tokens = norm.split()
            # Codes are compared with separators removed: "LSM24-101" -> "lsm24101".
            codes = {t for t in tokens if _CODE.match(t)}
            sku = re.sub(r"[^a-z0-9]", "", (p.get("sku") or "").lower())
            if _CODE.match(sku):
                codes.add(sku)
            distinctive = {
                t for t in tokens
                if t not in GENERIC_TOKENS and t not in alias_tokens and t not in codes
                and not _YEAR.match(t) and len(t) >= 3 and not t.isdigit()
            }
            entry = _Entry(p["id"], p["category"], norm, distinctive, codes)
            idx = len(self.entries)
            self.entries.append(entry)
            for t in distinctive | codes:
                self.index.setdefault(t, set()).add(idx)
        self.vocab = list(self.index)

    def _strip_brand(self, text: str) -> str:
        return re.sub(r"\s+", " ", self.brand.alias_pattern.sub(" ", text)).strip()

    def _candidates(self, tokens: set[str]) -> set[int]:
        cands: set[int] = set()
        for t in tokens:
            if t in self.index:
                cands |= self.index[t]
            elif len(t) >= 5 and self.vocab:
                for v, _score, _ in process.extract(t, self.vocab, scorer=fuzz.ratio, score_cutoff=88, limit=3):
                    cands |= self.index[v]
        return cands

    @staticmethod
    def _code_candidates(words: list[str]) -> set[str]:
        """Tokens plus joined runs of 2-3 adjacent tokens, so "lsm24 101" also yields "lsm24101"."""
        out = set(words)
        for n in (2, 3):
            out |= {"".join(words[i:i + n]) for i in range(len(words) - n + 1)}
        return out

    def _score(self, e: _Entry, title: str, tokens: set[str], token_list: list[str],
               code_tokens: set[str]) -> tuple[float, str]:
        if e.codes & code_tokens:
            return 0.97, "code"
        if not e.distinctive:
            return 0.0, "fuzzy"
        hits = sum(
            1 for t in e.distinctive
            if t in tokens or (len(t) >= 5 and process.extractOne(t, token_list, scorer=fuzz.ratio, score_cutoff=88))
        )
        coverage = hits / len(e.distinctive)
        title_sim = fuzz.token_set_ratio(e.norm, title) / 100
        return round(0.65 * coverage + 0.35 * title_sim, 4), "fuzzy"

    def detect_category(self, title: str, tags: list[str], description: str) -> tuple[str, float]:
        for text, conf in ((title, 0.6), (" ".join(tags), 0.5), (description[:2000], 0.4)):
            cat = detect_category(self._strip_brand(text.lower()), self.rules)
            if cat:
                return cat, conf
        return "other", 0.0

    def match(self, title: str, description: str = "", tags: list[str] | None = None) -> MatchResult:
        tags = tags or []
        title_n = self._strip_brand(normalize(title))
        all_n = self._strip_brand(normalize(f"{title} {' '.join(tags)} {description[:1500]}"))
        words = all_n.split()
        tokens = set(words)
        token_list = list(tokens)
        code_tokens = self._code_candidates(words)

        scored = []
        joined_hits = {i for t in code_tokens - tokens if t in self.index for i in self.index[t]}
        for idx in self._candidates(tokens) | joined_hits:
            e = self.entries[idx]
            s, method = self._score(e, title_n, tokens, token_list, code_tokens)
            if s > 0:
                scored.append((s, fuzz.token_set_ratio(e.norm, title_n), method, e))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)

        if scored and scored[0][0] >= self.threshold:
            best_score, _, method, best = scored[0]
            near = [x for x in scored if best_score - x[0] <= 0.02]
            # Many products equally plausible (e.g. a collection name shared by 10 suits):
            # do not pretend to know which one -> fall back to the category.
            if method != "code" and len(near) >= 3:
                cats = [x[3].category for x in near]
                cat = max(set(cats), key=cats.count)
                return MatchResult(None, cat, round(best_score / 2, 4), "ambiguous")
            return MatchResult(best.id, best.category, best_score, method)

        cat, conf = self.detect_category(title, tags, description)
        return MatchResult(None, cat, conf, "general")


def general_product_name(category: str) -> str:
    return f"General / {category.title()}"


def get_or_create_general(conn: psycopg.Connection, brand_id: int, category: str, cache: dict) -> int:
    key = (brand_id, category)
    if key not in cache:
        cache[key] = conn.execute(
            """
            INSERT INTO products (brand_id, external_id, name, category, is_general, source)
            VALUES (%s, %s, %s, %s, TRUE, 'general')
            ON CONFLICT (brand_id, external_id) DO UPDATE SET last_seen_at = now()
            RETURNING id
            """,
            (brand_id, f"general:{category}", general_product_name(category), category),
        ).fetchone()["id"]
    return cache[key]


def run_matching(conn: psycopg.Connection, brands: list[BrandConfig], settings: Settings,
                 rematch_all: bool = False) -> dict:
    rules = category_rules(str(settings.categories_config))
    stats = {"videos_matched": 0, "specific": 0, "general": 0, "ambiguous": 0, "comments_relinked": 0}
    general_cache: dict = {}
    for brand in brands:
        products = conn.execute(
            "SELECT id, name, category, sku FROM products WHERE brand_id = %s AND NOT is_general AND source <> 'demo'",
            (brand.id,),
        ).fetchall()
        matcher = ProductMatcher(products, brand, rules, settings.match_threshold)
        videos = conn.execute(
            """
            SELECT v.video_id, v.title, v.description, v.tags
            FROM videos v
            WHERE v.brand_id = %(b)s AND v.video_id NOT LIKE 'demo\\_%%'
              AND (%(all)s OR v.matched_at IS NULL
                   OR (v.match_method IN ('general', 'ambiguous')
                       AND v.matched_at < (SELECT max(first_seen_at) FROM products
                                           WHERE brand_id = %(b)s AND NOT is_general)))
            """,
            {"b": brand.id, "all": rematch_all},
        ).fetchall()
        for v in videos:
            r = matcher.match(v["title"], v["description"], v["tags"])
            product_id = r.product_id or get_or_create_general(conn, brand.id, r.category, general_cache)
            conn.execute(
                """
                UPDATE videos SET product_id = %s, item_category = %s, match_confidence = %s, match_method = %s,
                                  matched_at = now(), extracted_price_pkr = %s, updated_at = now()
                WHERE video_id = %s
                """,
                (product_id, r.category, r.confidence, r.method,
                 best_price(v["title"], v["description"]), v["video_id"]),
            )
            stats["videos_matched"] += 1
            stats["specific" if r.product_id else r.method] += 1
        relinked = conn.execute(
            """
            UPDATE comments c SET product_id = v.product_id
            FROM videos v
            WHERE c.video_id = v.video_id AND v.brand_id = %s AND c.product_id IS DISTINCT FROM v.product_id
            """,
            (brand.id,),
        ).rowcount
        stats["comments_relinked"] += relinked
        conn.commit()
        log.info("[%s] matched %d videos (%d products in catalog), relinked %d comments",
                 brand.slug, len(videos), len(products), relinked)
    return stats
