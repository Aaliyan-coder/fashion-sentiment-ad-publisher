from app.catalog.robots import Robots

TXT = """
User-agent: Googlebot
Disallow:

User-agent: *
Disallow: /*?*start=
Disallow: *demandware.store*
Disallow: /checkout
Allow: /checkout/help
Crawl-delay: 3

User-agent: BadBot
Disallow: /
Sitemap: https://x.pk/sitemap_index.xml
"""
UA = "PKFashionSentimentBot/1.0 (research)"


def test_wildcards_and_precedence():
    r = Robots(TXT)
    assert r.can_fetch(UA, "https://x.pk/collections/lawn/products/A1.html")
    assert not r.can_fetch(UA, "https://x.pk/collections/lawn?sz=12&start=24")
    assert not r.can_fetch(UA, "https://x.pk/on/demandware.store/Sites/x")
    assert not r.can_fetch(UA, "https://x.pk/checkout/pay")
    assert r.can_fetch(UA, "https://x.pk/checkout/help")          # longer Allow wins
    assert r.crawl_delay(UA) == 3
    assert not r.can_fetch("BadBot/2.0", "https://x.pk/anything")
    assert r.sitemaps == ["https://x.pk/sitemap_index.xml"]


def test_end_anchor():
    r = Robots("User-agent: *\nDisallow: /*.pdf$")
    assert not r.can_fetch(UA, "https://x.pk/a/b.pdf")
    assert r.can_fetch(UA, "https://x.pk/a/b.pdf?x=1")
