"""Shared text helpers: normalisation and whole-word keyword matching
(used by category detection, aspect tagging and brand-alias filtering)."""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import emoji
import yaml

# Letters/digits in Latin + Arabic-script (Urdu) ranges count as "word" characters.
_WORD = r"0-9a-z؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿"
_NON_WORD_RUN = re.compile(rf"[^{_WORD}]+")


def normalize(text: str) -> str:
    """Lowercase, drop emojis and punctuation, collapse whitespace."""
    text = emoji.replace_emoji((text or "").lower(), replace=" ")
    return _NON_WORD_RUN.sub(" ", text).strip()


def phrase_pattern(phrases: list[str]) -> re.Pattern | None:
    """Regex that matches any phrase as a whole word (phrases may contain spaces/dots)."""
    cleaned = sorted({p.strip().lower() for p in phrases if p and p.strip()}, key=len, reverse=True)
    if not cleaned:
        return None
    parts = []
    for p in cleaned:
        # allow any run of whitespace/punctuation between words of a phrase
        words = [re.escape(w) for w in re.split(r"[\s\-]+", p) if w]
        parts.append(r"[\s\-_]*".join(words))
    return re.compile(rf"(?<![{_WORD}])(?:{'|'.join(parts)})(?![{_WORD}])", re.IGNORECASE)


class KeywordRules:
    """Ordered name -> keywords rules loaded from YAML."""

    def __init__(self, rules: list[tuple[str, list[str]]]):
        self.rules = [(name, phrase_pattern(kws)) for name, kws in rules]

    def first(self, text: str) -> tuple[str, str] | None:
        """First rule (in order) that matches -> (name, matched_text)."""
        low = (text or "").lower()
        for name, pat in self.rules:
            if pat is not None:
                m = pat.search(low)
                if m:
                    return name, m.group(0)
        return None

    def all(self, text: str) -> list[str]:
        low = (text or "").lower()
        return [name for name, pat in self.rules if pat is not None and pat.search(low)]


@lru_cache
def category_rules(path: str) -> KeywordRules:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return KeywordRules([(c["name"], [str(k) for k in c.get("keywords", [])]) for c in data.get("categories", [])])


@lru_cache
def aspect_rules(path: str) -> KeywordRules:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return KeywordRules([(name, [str(k) for k in kws]) for name, kws in (data.get("aspects") or {}).items()])


def detect_category(text: str, rules: KeywordRules) -> str | None:
    hit = rules.first(text)
    return hit[0] if hit else None
