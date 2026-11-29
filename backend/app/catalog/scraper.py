"""Polite product-catalog collection from brand websites.

* Respects robots.txt (including Crawl-delay) for our User-Agent.
* Rate-limits per host and caches responses on disk (requests-cache).
* Strategy "shopify": the public storefront /products.json feed (structured).
* Strategy "sitemap": sitemap.xml -> product pages -> schema.org JSON-LD / meta tags.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Iterator
from urllib.parse import urlparse

import psycopg
import requests
import requests_cache
from bs4 import BeautifulSoup

from ..brands import BrandConfig
from ..config import Settings
from ..text_rules import category_rules, detect_category
from .robots import Robots

log = logging.getLogger(__name__)


@dataclass
class CatalogItem:
    external_id: str
    name: str
    url: str | None
    price: float | None
    compare_at_price: float | None = None
    currency: str = "PKR"
    sku: str | None = None
    collection: str | None = None
    hints: str = ""          # extra text for category detection (product type, tags, breadcrumbs)
    in_stock: bool | None = None


class PoliteSession:
    def __init__(self, settings: Settings):
        cache_dir = settings.data_dir / "http_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        self.session = requests_cache.CachedSession(
            str(cache_dir / "catalog"),
            backend="sqlite",
            expire_after=dt.timedelta(hours=settings.catalog_cache_hours),
            allowable_codes=(200, 404),
        )
        self.user_agent = settings.catalog_user_agent
        self.session.headers.update({"User-Agent": self.user_agent, "Accept-Language": "en-PK,en;q=0.9"})
        self.delay = settings.catalog_request_delay
        self._robots: dict[str, Robots | None] = {}
        self._last_request: dict[str, float] = {}
        self._host_delay: dict[str, float] = {}   # grows when a host answers 429
        self._blocked: set[str] = set()           # hosts that kept answering 429 this run

    def robots(self, url: str) -> Robots | None:
        parts = urlparse(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            rp: Robots | None
            try:
                resp = self._raw_get(f"{origin}/robots.txt")
                if resp.status_code == 200:
                    rp = Robots(resp.text)
                elif resp.status_code in (401, 403):
                    rp = Robots.disallow_all()     # treat as "do not crawl"
                else:
                    rp = None                      # no robots.txt -> everything allowed
            except requests.RequestException as exc:
                log.warning("robots.txt for %s unavailable (%s); skipping host to be safe", origin, exc)
                rp = Robots.disallow_all()
            self._robots[origin] = rp
        return self._robots[origin]

    def allowed(self, url: str) -> bool:
        rp = self.robots(url)
        return True if rp is None else rp.can_fetch(self.user_agent, url)

    def sitemaps(self, base: str) -> list[str]:
        rp = self.robots(base)
        declared = rp.sitemaps if rp else []
        # robots.txt often lists only part of the sitemaps; also try the standard locations
        return list(dict.fromkeys([*declared, f"{base}/sitemap_index.xml", f"{base}/sitemap.xml"]))

    def _throttle(self, url: str) -> None:
        host = urlparse(url).netloc
        rp = self._robots.get(f"{urlparse(url).scheme}://{host}")
        delay = max(self.delay, self._host_delay.get(host, 0),
                    float((rp.crawl_delay(self.user_agent) if rp else None) or 0))
        wait = self._last_request.get(host, 0) + delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)

    def _raw_get(self, url: str, retries: int = 3, block_on_429: bool = True, **kw) -> requests.Response:
        host = urlparse(url).netloc
        for attempt in range(retries + 1):
            self._throttle(url)
            resp = self.session.get(url, timeout=30, **kw)
            if not getattr(resp, "from_cache", False):
                self._last_request[host] = time.monotonic()
            if resp.status_code not in (429, 502, 503, 504):
                return resp
            if resp.status_code == 429:
                # the site asks us to slow down: permanently widen the gap for this host
                self._host_delay[host] = min(60.0, max(5.0, 2 * self._host_delay.get(host, self.delay)))
            # A second 429 in a row means the site does not want automated clients
            # (common on Shopify); stop instead of retrying for minutes.
            if attempt == retries or (resp.status_code == 429 and attempt >= 1):
                break
            retry_after = resp.headers.get("Retry-After", "")
            wait = min(120.0, float(retry_after)) if retry_after.isdigit() else 5 * 2 ** attempt
            log.warning("%s -> HTTP %s, retrying in %.0fs", url, resp.status_code, wait)
            time.sleep(wait)
        if resp.status_code == 429 and block_on_429:
            log.warning("%s keeps rate-limiting us; no more requests to it this run", host)
            self._blocked.add(host)
        return resp

    def get(self, url: str, **kw) -> requests.Response | None:
        if urlparse(url).netloc in self._blocked:
            return None
        if not self.allowed(url):
            log.info("robots.txt disallows %s; skipped", url)
            return None
        try:
            return self._raw_get(url, **kw)
        except requests.RequestException as exc:
            log.warning("GET %s failed: %s", url, exc)
            return None


# ---------------------------------------------------------------------- #
# Strategies
# ---------------------------------------------------------------------- #
def _float(v) -> float | None:
    try:
        f = float(str(v).replace(",", ""))
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def is_shopify(sess: PoliteSession, base: str) -> bool:
    """True if the public /products.json feed is usable. A single probe: if it is rate-limited
    we simply use the sitemap strategy (Shopify product pages carry JSON-LD too)."""
    url = f"{base}/products.json?limit=1"
    if not sess.allowed(url):
        return False
    try:
        resp = sess._raw_get(url, retries=0, block_on_429=False)
    except requests.RequestException:
        return False
    if resp.status_code != 200:
        return False
    try:
        return "products" in resp.json()
    except ValueError:
        return False


def fetch_shopify(sess: PoliteSession, base: str, max_products: int) -> Iterator[CatalogItem]:
    page, count = 1, 0
    while count < max_products:
        resp = sess.get(f"{base}/products.json?limit=250&page={page}")
        if resp is None or resp.status_code != 200:
            break
        try:
            products = resp.json().get("products") or []
        except ValueError:
            break
        if not products:
            break
        for p in products:
            variants = p.get("variants") or []
            prices = [x for x in (_float(v.get("price")) for v in variants) if x]
            compare = [x for x in (_float(v.get("compare_at_price")) for v in variants) if x]
            tags = p.get("tags") or []
            if isinstance(tags, str):
                tags = [t.strip() for t in tags.split(",")]
            yield CatalogItem(
                external_id=f"shopify:{p['id']}",
                name=p.get("title", "").strip(),
                url=f"{base}/products/{p.get('handle')}",
                price=min(prices) if prices else None,
                compare_at_price=max(compare) if compare else None,
                sku=next((v.get("sku") for v in variants if v.get("sku")), None),
                collection=p.get("product_type") or None,
                hints=" ".join([p.get("product_type") or "", " ".join(tags), p.get("handle") or ""]),
                in_stock=any(v.get("available") for v in variants) if variants else None,
            )
            count += 1
            if count >= max_products:
                return
        page += 1


def _sitemap_locs(xml: str) -> tuple[list[str], list[str]]:
    """(child sitemaps, page urls). Only each entry's own <loc>, not nested <image:loc>."""
    soup = BeautifulSoup(xml, "xml")
    def own_loc(node):
        loc = node.find("loc", recursive=False)
        return loc.get_text(strip=True) if loc else None
    child_maps = [u for u in (own_loc(sm) for sm in soup.find_all("sitemap")) if u]
    urls = [u for u in (own_loc(n) for n in soup.find_all("url")) if u]
    return child_maps, urls


DEFAULT_PRODUCT_URL_REGEX = r"/products?/|/p/[\w-]|\.html?$"
NON_PRODUCT_URL = re.compile(
    r"/(blogs?|pages?|polic(y|ies)|privacy|terms|faqs?|contact[\w-]*|about[\w-]*|stores?|store-locator|careers?|"
    r"shipping[\w-]*|returns?[\w-]*|exchange[\w-]*|track[\w-]*|account|cart|checkout|search|wishlist|size-guide)"
    r"(/|\.html?$|$)|\.(jpe?g|png|webp|gif|svg|pdf)$",
    re.IGNORECASE,
)


def product_urls_from_sitemaps(sess: PoliteSession, base: str, url_regex: re.Pattern,
                               limit: int) -> list[str]:
    """Walk sitemap indexes (product sitemaps first) and collect product-page URLs."""
    queue = list(sess.sitemaps(base))
    seen_maps: set[str] = set()
    found: dict[str, None] = {}
    while queue and len(found) < limit and len(seen_maps) < 60:
        sm = queue.pop(0)
        if sm in seen_maps:
            continue
        seen_maps.add(sm)
        resp = sess.get(sm)
        if resp is None or resp.status_code != 200:
            continue
        children, urls = _sitemap_locs(resp.text)
        # stable sort: every product sitemap is visited before any other sitemap
        queue = sorted(queue + children, key=lambda u: 0 if "product" in u.lower() else 1)
        for u in urls:
            if url_regex.search(u) and not NON_PRODUCT_URL.search(u):
                found.setdefault(u)
                if len(found) >= limit:
                    break
    return list(found)


def _iter_jsonld(node) -> Iterator[dict]:
    if isinstance(node, list):
        for n in node:
            yield from _iter_jsonld(n)
    elif isinstance(node, dict):
        yield node
        for key in ("@graph", "itemListElement", "mainEntity"):
            if key in node:
                yield from _iter_jsonld(node[key])


def _types(node: dict) -> set[str]:
    t = node.get("@type", [])
    return {t} if isinstance(t, str) else set(t)


_GA4_ITEMS = re.compile(r'"items"\s*:\s*\[')


def _ga4_item(html: str) -> dict | None:
    """First GA4 ecommerce item with a price, found by bracket-matching the "items": [...] array."""
    for m in _GA4_ITEMS.finditer(html):
        start = m.end() - 1
        depth, in_str, esc = 0, False, False
        for i in range(start, min(len(html), start + 20_000)):
            ch = html[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    try:
                        items = json.loads(html[start:i + 1])
                    except ValueError:
                        break
                    for it in items:
                        if isinstance(it, dict) and _float(it.get("price")) and (it.get("item_name") or it.get("item_id")):
                            return it
                    break
    return None


def parse_product_page(html: str, url: str) -> CatalogItem | None:
    soup = BeautifulSoup(html, "lxml")
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or script.get_text() or "")
        except (ValueError, TypeError):
            continue
        for node in _iter_jsonld(data):
            if "Product" not in _types(node) and "ProductGroup" not in _types(node):
                continue
            offers = node.get("offers") or {}
            offer_list = offers if isinstance(offers, list) else [offers]
            prices, currency, in_stock = [], "PKR", None
            for o in offer_list:
                for k in ("price", "lowPrice"):
                    v = _float(o.get(k))
                    if v:
                        prices.append(v)
                currency = o.get("priceCurrency") or currency
                avail = str(o.get("availability", ""))
                if avail:
                    in_stock = bool(in_stock) or "InStock" in avail
            category = node.get("category")
            if isinstance(category, dict):
                category = category.get("name")
            return CatalogItem(
                external_id=f"url:{url}",
                name=str(node.get("name", "")).strip(),
                url=url,
                price=min(prices) if prices else None,
                currency=currency,
                sku=str(node.get("sku")) if node.get("sku") else None,
                collection=str(category) if category else None,
                hints=" ".join(filter(None, [str(category or ""), urlparse(url).path])),
                in_stock=in_stock,
            )
    def meta(prop: str) -> str | None:
        tag = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
        return tag.get("content") if tag else None

    h1 = soup.find("h1")
    title = (h1.get_text(" ", strip=True) if h1 else None) or meta("og:title")

    # Fallback 1: Google Analytics 4 ecommerce dataLayer ("items":[{"item_name":..,"price":..}]),
    # used by Salesforce Commerce Cloud, Magento and many custom stores.
    ga = _ga4_item(html)
    if ga:
        cats = [str(ga[k]) for k in ("item_category", "item_category2", "item_category3") if ga.get(k)]
        return CatalogItem(
            external_id=f"url:{url}",
            name=(title or str(ga.get("item_name") or "")).strip(),
            url=url,
            price=_float(ga.get("price")),
            currency=str(ga.get("currency") or "PKR"),
            sku=str(ga["item_id"]) if ga.get("item_id") else None,
            collection=cats[0] if cats else None,
            hints=" ".join([*cats, urlparse(url).path]),
        )

    # Fallback 2: OpenGraph / product meta tags
    price = _float(meta("product:price:amount") or meta("og:price:amount"))
    name = meta("og:title")
    if name and price:
        return CatalogItem(
            external_id=f"url:{url}", name=name.strip(), url=url, price=price,
            currency=meta("product:price:currency") or "PKR", hints=urlparse(url).path,
        )
    return None


def fetch_sitemap_catalog(sess: PoliteSession, base: str, max_products: int,
                          url_regex: str | None = None) -> Iterator[CatalogItem]:
    pattern = re.compile(url_regex or DEFAULT_PRODUCT_URL_REGEX, re.IGNORECASE)
    urls = product_urls_from_sitemaps(sess, base, pattern, max_products)
    log.info("%s: %d candidate product URLs from sitemap", base, len(urls))
    for url in urls:
        resp = sess.get(url)
        if resp is None or resp.status_code != 200:
            continue
        item = parse_product_page(resp.text, url)
        if item and item.name:
            yield item


# ---------------------------------------------------------------------- #
# Orchestration
# ---------------------------------------------------------------------- #
def collect_catalog(conn: psycopg.Connection, brand: BrandConfig, settings: Settings,
                    max_products: int | None = None, force: bool = False) -> int:
    from ..youtube.collector import Progress   # shared checkpoint table

    ctype = (brand.catalog or {}).get("type", "auto")
    if ctype == "none" or not brand.website:
        log.info("[%s] catalog disabled", brand.slug)
        return 0
    prog = Progress(conn, "catalog", brand.slug, brand.id)
    if not force and not prog.is_due():
        log.info("[%s] catalog fresh (next run after %s)", brand.slug, prog.row["next_run_after"])
        return 0
    conn.commit()

    max_products = max_products or settings.catalog_max_products_per_brand
    sess = PoliteSession(settings)
    rules = category_rules(str(settings.categories_config))
    base = brand.website
    if ctype == "auto":
        ctype = "shopify" if is_shopify(sess, base) else "sitemap"
        log.info("[%s] catalog strategy: %s", brand.slug, ctype)
    items = (fetch_shopify(sess, base, max_products) if ctype == "shopify"
             else fetch_sitemap_catalog(sess, base, max_products, brand.catalog.get("product_url_regex")))

    # page titles often end with the brand, e.g. "XOXO Body Mist Sapphire PK"
    brand_suffix = re.compile(
        rf"[\s\-|–:]*(?:{'|'.join(re.escape(a) for a in [brand.name, brand.search_name, *brand.aliases])})"
        r"(?:\s+(?:pk|pakistan|official))?\s*$", re.IGNORECASE)
    count = 0
    try:
        for item in items:
            item.name = brand_suffix.sub("", item.name).strip() or item.name
            category = (detect_category(f"{item.name} {item.collection or ''} {item.hints}", rules) or "other")
            conn.execute(
                """
                INSERT INTO products (brand_id, external_id, name, category, collection, price_pkr,
                                      compare_at_price_pkr, currency, url, sku, in_stock, source)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'catalog')
                ON CONFLICT (brand_id, external_id) DO UPDATE SET
                    name = EXCLUDED.name, category = EXCLUDED.category, collection = EXCLUDED.collection,
                    price_pkr = EXCLUDED.price_pkr, compare_at_price_pkr = EXCLUDED.compare_at_price_pkr,
                    currency = EXCLUDED.currency, url = EXCLUDED.url, sku = EXCLUDED.sku,
                    in_stock = EXCLUDED.in_stock, last_seen_at = now()
                """,
                (brand.id, item.external_id, item.name[:500], category, item.collection, item.price,
                 item.compare_at_price, item.currency, item.url, item.sku, item.in_stock),
            )
            count += 1
            if count % 100 == 0:
                conn.commit()
                log.info("[%s] %d products saved", brand.slug, count)
    except Exception as exc:
        conn.rollback()
        prog = Progress(conn, "catalog", brand.slug, brand.id)
        prog.failed(repr(exc))
        conn.commit()
        raise
    prog = Progress(conn, "catalog", brand.slug, brand.id)
    blocked = urlparse(base).netloc in sess._blocked
    prog.done(dt.timedelta(days=settings.catalog_recheck_days), count,
              meta={"strategy": ctype, "rate_limited": blocked})
    conn.commit()
    if blocked:
        log.warning("[%s] the website refused automated requests (HTTP 429); saved %d products. "
                    "You can add its catalog with: python -m app.cli catalog-import <file.csv>", brand.slug, count)
    log.info("[%s] catalog done: %d products", brand.slug, count)
    return count


IMPORT_COLUMNS = ["brand_slug", "name", "category", "price_pkr", "url", "sku", "collection"]


def import_catalog_csv(conn: psycopg.Connection, path, settings: Settings) -> int:
    """Load products from a CSV (columns: brand_slug,name,category,price_pkr,url,sku,collection).
    Use it for stores that block automated access. category may be blank (auto-detected)."""
    import csv

    rules = category_rules(str(settings.categories_config))
    brand_ids = {r["slug"]: r["id"] for r in conn.execute("SELECT id, slug FROM brands").fetchall()}
    n = 0
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = {"brand_slug", "name"} - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"CSV is missing columns: {', '.join(sorted(missing))}. Expected: {IMPORT_COLUMNS}")
        for row in reader:
            slug, name = (row.get("brand_slug") or "").strip(), (row.get("name") or "").strip()
            if not slug or not name:
                continue
            if slug not in brand_ids:
                raise ValueError(f"Unknown brand_slug '{slug}' (row {reader.line_num}); add it to brands.yaml first")
            url = (row.get("url") or "").strip() or None
            category = (row.get("category") or "").strip().lower() or (
                detect_category(f"{name} {row.get('collection') or ''} {url or ''}", rules) or "other")
            conn.execute(
                """
                INSERT INTO products (brand_id, external_id, name, category, collection, price_pkr, url, sku, source)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'catalog')
                ON CONFLICT (brand_id, external_id) DO UPDATE SET
                    name = EXCLUDED.name, category = EXCLUDED.category, collection = EXCLUDED.collection,
                    price_pkr = EXCLUDED.price_pkr, url = EXCLUDED.url, sku = EXCLUDED.sku, last_seen_at = now()
                """,
                (brand_ids[slug], f"csv:{url or row.get('sku') or name}", name[:500], category,
                 (row.get("collection") or "").strip() or None, _float(row.get("price_pkr")), url,
                 (row.get("sku") or "").strip() or None),
            )
            n += 1
    conn.commit()
    log.info("Imported %d products from %s", n, path)
    return n
