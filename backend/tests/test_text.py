"""Unit tests for the pure-Python pieces (no DB, no API key, no model needed).
Run from backend/:  python -m pytest -q"""
from app.brands import BrandConfig
from app.catalog.matcher import ProductMatcher
from app.catalog.prices import best_price, extract_prices
from app.config import get_settings
from app.nlp.clean import clean_comment
from app.nlp.language import detect_language
from app.text_rules import aspect_rules, category_rules, detect_category

S = get_settings()


# ---- prices ------------------------------------------------------------------
def test_prices_formats():
    assert extract_prices("Price Rs 4,990 only") == [4990]
    assert extract_prices("Rs.4990/-") == [4990]
    assert extract_prices("PKR 5k") == [5000]
    assert extract_prices("5,500 PKR") == [5500]
    assert extract_prices("only 3.5k rupees") == [3500]
    assert extract_prices("price: 2500") == [2500]
    assert extract_prices("Rs 4,990 and Rs 6,490") == [4990, 6490]


def test_prices_ignore_noise():
    assert extract_prices("Summer 2026 vol 3, 10 likes") == []
    assert extract_prices("Rs 50") == []           # below plausible clothing price


def test_best_price_most_frequent():
    assert best_price("Rs 4,990", "now Rs 4990/- also Rs 6,000") == 4990


# ---- language ----------------------------------------------------------------
def test_language():
    assert detect_language("Absolutely love this suit, the quality is amazing") == "english"
    assert detect_language("Bohat khubsurat design hai, kapra bhi acha hai") == "roman_urdu"
    assert detect_language("بہت خوبصورت ڈیزائن ہے") == "urdu"
    assert detect_language("Design bohat beautiful hai, quality bhi best hai") == "mixed"
    assert detect_language("😍😍😍") == "unknown"


# ---- cleaning ----------------------------------------------------------------
def test_clean_keeps_emoji_as_text():
    c = clean_comment("Loved it ❤️ https://khaadi.com/x")
    assert "red heart" in c.text and "http" not in c.text and not c.is_spam
    assert "❤" in c.text_raw_emoji


def test_spam():
    assert clean_comment("Subscribe to my channel for more!!").is_spam
    assert clean_comment("https://bit.ly/abc").is_spam
    assert clean_comment("whatsapp me 0300-1234567").is_spam
    assert not clean_comment("Sooooo pretty").is_spam
    assert clean_comment("Sooooo pretty").text == "Sooo pretty"


# ---- categories & aspects -----------------------------------------------------
def test_categories():
    rules = category_rules(str(S.categories_config))
    assert detect_category("Khaadi Lawn 3-piece suit summer", rules) == "lawn"
    assert detect_category("J. kurta review", rules) == "kurta"
    assert detect_category("new abaya haul", rules) == "abaya"
    assert detect_category("unstitched 2 piece", rules) == "unstitched"
    assert detect_category("vlog day out", rules) is None


def test_aspects():
    rules = aspect_rules(str(S.aspects_config))
    assert set(rules.all("too expensive and the fabric is thin")) == {"price", "quality"}
    assert rules.all("delivery late aayi") == ["delivery"]
    assert "size_fit" in rules.all("size bhi chota tha")


# ---- matching ----------------------------------------------------------------
BRAND = BrandConfig(slug="khaadi", name="Khaadi", aliases=["khaadi"], search_name="Khaadi", searches=[],
                    youtube_handle=None, website=None)
PRODUCTS = [
    {"id": 1, "name": "Gulnaz - Printed Lawn 3 Piece Suit", "category": "lawn", "sku": "LSM24-101"},
    {"id": 2, "name": "Rang Rasiya Embroidered Kurta", "category": "kurta", "sku": None},
    {"id": 3, "name": "Printed Lawn Suit", "category": "lawn", "sku": None},
]


def _matcher():
    return ProductMatcher(PRODUCTS, BRAND, category_rules(str(S.categories_config)), 0.72)


def test_match_distinctive_name():
    r = _matcher().match("Khaadi Gulnaz lawn suit review | worth it?", "", [])
    assert r.product_id == 1 and r.method == "fuzzy" and r.confidence >= 0.72


def test_match_typo_and_code():
    m = _matcher()
    assert m.match("Khaadi Rang Rasia kurta haul", "").product_id == 2          # fuzzy token typo
    assert m.match("unboxing", "Article: LSM24-101 bought online").method == "code"


def test_match_falls_back_to_general_category():
    r = _matcher().match("Khaadi lawn haul 2026", "", [])
    assert r.product_id is None and r.method == "general" and r.category == "lawn"
