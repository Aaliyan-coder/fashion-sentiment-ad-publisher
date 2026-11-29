"""robots.txt parser with wildcard support ("*" and "$"), longest-match precedence
and Allow-over-Disallow ties, as in RFC 9309 / Google's spec. Python's
urllib.robotparser ignores wildcards, so rules like "Disallow: /*?*sort=" would
silently not apply."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlparse


@dataclass
class _Group:
    agents: list[str] = field(default_factory=list)
    rules: list[tuple[bool, str]] = field(default_factory=list)    # (allow, pattern)
    crawl_delay: float | None = None


def _pattern_regex(pattern: str) -> re.Pattern:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    rx = ".*".join(re.escape(part) for part in body.split("*"))
    return re.compile(rx + ("$" if anchored else ""))


class Robots:
    def __init__(self, text: str):
        self.groups: list[_Group] = []
        self.sitemaps: list[str] = []
        current: _Group | None = None
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, value = (s.strip() for s in line.split(":", 1))
            key = key.lower()
            if key == "sitemap":
                if value:
                    self.sitemaps.append(value)
            elif key == "user-agent":
                if current is None or current.rules or current.crawl_delay is not None:
                    current = _Group()
                    self.groups.append(current)
                current.agents.append(value.lower())
            elif current is None:
                continue
            elif key in ("allow", "disallow"):
                if value:                       # empty Disallow means "allow everything"
                    current.rules.append((key == "allow", value))
            elif key == "crawl-delay":
                try:
                    current.crawl_delay = float(value)
                except ValueError:
                    pass
        self._compiled: dict[str, re.Pattern] = {}

    def _group(self, user_agent: str) -> _Group | None:
        token = user_agent.split("/")[0].strip().lower()
        best, best_len = None, -1
        for g in self.groups:
            for a in g.agents:
                if a != "*" and a in token and len(a) > best_len:
                    best, best_len = g, len(a)
        if best:
            return best
        stars = [g for g in self.groups if "*" in g.agents]
        if not stars:
            return None
        merged = _Group(agents=["*"])
        for g in stars:
            merged.rules += g.rules
            merged.crawl_delay = merged.crawl_delay or g.crawl_delay
        return merged

    def can_fetch(self, user_agent: str, url: str) -> bool:
        g = self._group(user_agent)
        if g is None:
            return True
        parts = urlparse(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        best: tuple[int, bool] | None = None
        for allow, pattern in g.rules:
            rx = self._compiled.setdefault(pattern, _pattern_regex(pattern))
            if rx.match(path):
                cand = (len(pattern), allow)
                if best is None or cand[0] > best[0] or (cand[0] == best[0] and allow):
                    best = cand
        return True if best is None else best[1]

    def crawl_delay(self, user_agent: str) -> float | None:
        g = self._group(user_agent)
        return g.crawl_delay if g else None

    @classmethod
    def disallow_all(cls) -> "Robots":
        return cls("User-agent: *\nDisallow: /")
