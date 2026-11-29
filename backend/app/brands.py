"""Brand config loading and syncing to the database."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from functools import cached_property

import psycopg
import yaml

from .config import get_settings
from .text_rules import phrase_pattern

log = logging.getLogger(__name__)


@dataclass
class BrandConfig:
    slug: str
    name: str
    aliases: list[str]
    search_name: str
    searches: list[str]
    youtube_handle: str | None
    website: str | None
    catalog: dict = field(default_factory=dict)
    active: bool = True
    id: int | None = None
    youtube_channel_id: str | None = None
    uploads_playlist_id: str | None = None

    @cached_property
    def alias_pattern(self) -> re.Pattern:
        pat = phrase_pattern(self.aliases + [self.name, self.search_name])
        assert pat is not None
        return pat

    def mentioned_in(self, *texts: str) -> bool:
        return any(t and self.alias_pattern.search(t.lower()) for t in texts)


def load_brand_configs() -> list[BrandConfig]:
    raw = yaml.safe_load(get_settings().brands_config.read_text(encoding="utf-8")) or {}
    templates = (raw.get("defaults") or {}).get("search_templates", [])
    brands: list[BrandConfig] = []
    seen: set[str] = set()
    for b in raw.get("brands", []):
        slug = str(b["slug"]).strip()
        if slug in seen:
            raise ValueError(f"Duplicate brand slug in brands.yaml: {slug}")
        seen.add(slug)
        search_name = b.get("search_name") or b["name"]
        searches = [t.format(name=search_name) for t in templates] + list(b.get("extra_searches") or [])
        brands.append(
            BrandConfig(
                slug=slug,
                name=b["name"],
                aliases=[str(a).lower() for a in b.get("aliases") or []],
                search_name=search_name,
                searches=list(dict.fromkeys(searches)),
                youtube_handle=b.get("youtube_handle"),
                website=(b.get("website") or "").rstrip("/") or None,
                catalog=b.get("catalog") or {"type": "auto"},
                active=b.get("active", True),
            )
        )
    return brands


def sync_brands(conn: psycopg.Connection) -> list[BrandConfig]:
    """Upsert brands from YAML; returns configs enriched with DB ids/channel ids."""
    configs = load_brand_configs()
    for bc in configs:
        row = conn.execute(
            """
            INSERT INTO brands (slug, name, aliases, website, youtube_handle, active)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (slug) DO UPDATE SET
                name = EXCLUDED.name, aliases = EXCLUDED.aliases, website = EXCLUDED.website,
                youtube_handle = EXCLUDED.youtube_handle, active = EXCLUDED.active,
                -- forget a resolved channel if the handle changed
                youtube_channel_id = CASE WHEN brands.youtube_handle IS DISTINCT FROM EXCLUDED.youtube_handle
                                          THEN NULL ELSE brands.youtube_channel_id END,
                uploads_playlist_id = CASE WHEN brands.youtube_handle IS DISTINCT FROM EXCLUDED.youtube_handle
                                           THEN NULL ELSE brands.uploads_playlist_id END,
                updated_at = now()
            RETURNING id, youtube_channel_id, uploads_playlist_id
            """,
            (bc.slug, bc.name, bc.aliases, bc.website, bc.youtube_handle, bc.active),
        ).fetchone()
        bc.id = row["id"]
        bc.youtube_channel_id = row["youtube_channel_id"]
        bc.uploads_playlist_id = row["uploads_playlist_id"]
    conn.commit()
    log.info("Synced %d brands from %s", len(configs), get_settings().brands_config.name)
    return configs


def get_brands(conn: psycopg.Connection, slug: str | None = None, active_only: bool = True) -> list[BrandConfig]:
    brands = sync_brands(conn)
    if slug:
        brands = [b for b in brands if b.slug == slug]
        if not brands:
            raise ValueError(f"Unknown brand slug '{slug}'. Check config/brands.yaml.")
    elif active_only:
        brands = [b for b in brands if b.active]
    return brands
