"""Extract PKR prices from free text: "Rs 4,990", "Rs.4990/-", "PKR 5k", "5,500 PKR", "3.5k rupees"."""
from __future__ import annotations

import re
from collections import Counter

MIN_PRICE = 300
MAX_PRICE = 1_000_000

_CUR = r"(?:rs\.?|pkr|rupees?|rupay|₨|روپے)"
_NUM = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_K = r"(k|thousand|hazar|hazaar)?"

# "Rs 4,990" / "PKR 5k" / "Rs.4990/-"
_PREFIX = re.compile(rf"(?<![a-z0-9]){_CUR}\s*[:\-]?\s*{_NUM}\s*{_K}(?![a-z0-9])", re.IGNORECASE)
# "4,990 Rs" / "5k PKR" / "4990/- rupees"
_SUFFIX = re.compile(rf"(?<![\d.,]){_NUM}\s*{_K}\s*(?:/-)?\s*{_CUR}(?![a-z])", re.IGNORECASE)
# "price: 4990" / "price 5k" / "only 3500/-"
_PRICE_WORD = re.compile(rf"(?:price|qeemat|keemat|قیمت)\s*(?:is|hai|:|-|=)?\s*{_NUM}\s*{_K}(?:\s*/-)?", re.IGNORECASE)
_SLASH_DASH = re.compile(rf"(?<![\d.,]){_NUM}\s*/-")


def _to_value(num: str, k: str | None) -> float | None:
    try:
        value = float(num.replace(",", ""))
    except ValueError:
        return None
    if k:
        value *= 1000
    return value if MIN_PRICE <= value <= MAX_PRICE else None


def extract_prices(text: str) -> list[float]:
    """All plausible prices in order of appearance (duplicates kept)."""
    if not text:
        return []
    found: list[tuple[int, float]] = []
    for pattern in (_PREFIX, _SUFFIX, _PRICE_WORD, _SLASH_DASH):
        for m in pattern.finditer(text):
            value = _to_value(m.group(1), m.group(2) if pattern.groups >= 2 else None)
            if value is not None:
                found.append((m.start(), value))
    # the same span can match several patterns; keep one value per start position
    by_pos: dict[int, float] = {}
    for pos, value in sorted(found):
        if not any(abs(pos - p) < 3 for p in by_pos):
            by_pos[pos] = value
    return [v for _, v in sorted(by_pos.items())]


def best_price(*texts: str) -> float | None:
    """Most frequently mentioned price (ties -> first mentioned)."""
    prices = [p for t in texts for p in extract_prices(t)]
    if not prices:
        return None
    counts = Counter(prices)
    top = max(counts.values())
    return next(p for p in prices if counts[p] == top)
