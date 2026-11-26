#!/usr/bin/env python3
"""Build a Yandex Market YML feed from publicly accessible Jool.ru catalog pages."""
import re, time, html, logging, os
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse, urldefrag
import requests
import ssl
from requests.adapters import HTTPAdapter

class TLSAdapter(HTTPAdapter):
    def init_poolmanager(self, connections, maxsize, block=False, **kwargs):
        context = ssl.create_default_context()
        context.set_ciphers("DEFAULT@SECLEVEL=1")
        kwargs["ssl_context"] = context
        return super().init_poolmanager(
            connections, maxsize, block=block, **kwargs
        )
from bs4 import BeautifulSoup
from xml.etree.ElementTree import Element, SubElement, ElementTree

BASE = "https://jool.ru/"
SITEMAP = urljoin(BASE, "sitemap.xml")
OUT = "docs/yml.xml"
HEADERS = {"User-Agent": "JoolYmlFeedBot/1.0 (catalog feed; respectful crawling)"}
DELAY = 1.0
TIMEOUT = 25
logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
session = requests.Session()
session.mount("https://jool.ru/", TLSAdapter())
session.headers.update(HEADERS)

def get_soup(url):
    time.sleep(DELAY)
    r = session.get(url, timeout=TIMEOUT)
    r.raise_for_status()
    r.encoding = r.apparent_encoding or r.encoding
    return BeautifulSoup(r.text, "html.parser")

def text_of(node):
    return node.get_text(" ", strip=True) if node else ""

def abs_url(url):
    return urljoin(BASE, url.strip()) if url else ""

def clean_price(value):
    if not value: return ""
    m = re.search(r"\d[\d\s\u00a0]*(?:[.,]\d{1,2})?", value.replace("\u202f", " "))
    return re.sub(r"\s+", "", m.group(0)).replace(",", ".") if m else ""

def sitemap_categories():
    soup = get_soup(SITEMAP)
    urls = []
    for loc in soup.find_all("loc"):
        u = text_of(loc)
        path = urlparse(u).path.lower()
        if re.search(r"/category[_-]?\d+\.html$", path):
            urls.append(u)
    return sorted(set(urls))

def category_pages(first_url):
    """Follow same-category pagination links found in the page."""
    todo, seen = [first_url], set()
    while todo:
        url = todo.pop(0)
        if url in seen: continue
        seen.add(url)
        try:
            soup = get_soup(url)
        except Exception as e:
            logging.warning("Category failed %s: %s", url, e)
            continue
        yield url, soup
        for a in soup.select("a[href]"):
            href = abs_url(a.get("href"))
            if urlparse(href).netloc not in ("jool.ru", "www.jool.ru"): continue
            path = urlparse(href).path
            # only follow category pages, avoiding product pages and unrelated links
            if re.search(r"/category[_-]?\d+\.html$", path) and href not in seen:
                # only same category id or obvious page variants
                if re.search(r"/category[_-]?\d+", path):
                    todo.append(href)

def parse_listing(soup, category_id):
    for card in soup.select("div.catalog-item"):
        a = card.select_one('a[href*="product_"], a[href*=".html"]')
        name_node = card.select_one('[itemprop="name"]')
        img = card.select_one('img[itemprop="contentURL"], img[src]')
        name = text_of(name_node) or (img.get("alt", "").strip() if img else "")
        href = abs_url(a.get("href")) if a else ""
        pid = ""
        m = re.search(r"product_(\d+)\.html", href)
        if m: pid = m.group(1)
        if not pid:
            m = re.search(r"catalog-item-(\d+)", str(card))
            if m: pid = m.group(1)
        image = abs_url(img.get("src")) if img else ""
        price_node = card.select_one('[itemprop="price"]')
        price = clean_price(price_node.get("content") or text_of(price_node)) if price_node else ""
        if pid and href and name:
            yield {"id": pid, "url": href, "name": name, "image": image,
                   "price": price, "category_id": category_id}

def enrich_product(item):
    try:
        soup = get_soup(item["url"])
    except Exception as e:
        logging.warning("Product failed %s: %s", item["url"], e)
        return item
    def prop(name):
        node = soup.select_one(f'[itemprop="{name}"]')
        if not node: return ""
        return (node.get("content") or node.get("href") or node.get("src") or text_of(node)).strip()
    item["name"] = prop("name") or item["name"]
    item["sku"] = prop("sku") or item["id"]
    item["price"] = clean_price(prop("price")) or item["price"]
    item["description"] = prop("description")
    item["image"] = abs_url(prop("contentURL")) or item["image"]
    # Prefer the canonical URL if supplied
    canonical = soup.select_one('link[rel="canonical"]')
    if canonical and canonical.get("href"): item["url"] = abs_url(canonical["href"])
    # Product detail page may expose manufacturer as brand/vendor
    item["vendor"] = prop("brand") or prop("manufacturer")
    # Availability is only set when the source explicitly exposes it.
    avail = soup.select_one('[itemprop="availability"]')
    if avail:
        val = (avail.get("href") or text_of(avail)).lower()
        item["available"] = "false" if ("outofstock" in val or "нет в наличии" in val) else "true"
    else:
        item["available"] = "true"  # listing presence alone is not a verified stock quantity
    return item

def xml_text(parent, tag, value):
    if value:
        SubElement(parent, tag).text = str(value)

def build_feed(items, categories):
    root = Element("yml_catalog", date=datetime.now(timezone.utc).astimezone().isoformat(timespec="minutes"))
    shop = SubElement(root, "shop")
    xml_text(shop, "name", "Jool")
    xml_text(shop, "company", "Jool")
    xml_text(shop, "url", BASE)
    currencies = SubElement(shop, "currencies")
    SubElement(currencies, "currency", id="RUB", rate="1")
    cats = SubElement(shop, "categories")
    for cid, label in categories.items():
        SubElement(cats, "category", id=str(cid)).text = label
    offers = SubElement(shop, "offers")
    for p in items:
        if not p.get("price"):
            logging.warning("Skip product without parsed price: %s %s", p.get("id"), p.get("url"))
            continue
        offer = SubElement(offers, "offer", id=str(p["sku"]), available=p.get("available", "true"))
        xml_text(offer, "url", p["url"])
        xml_text(offer, "price", p["price"])
        xml_text(offer, "currencyId", "RUB")
        xml_text(offer, "categoryId", p["category_id"])
        xml_text(offer, "name", p["name"])
        xml_text(offer, "vendor", p.get("vendor", ""))
        if p.get("image"): xml_text(offer, "picture", p["image"])
        xml_text(offer, "description", p.get("description", ""))
    os.makedirs("docs", exist_ok=True)
    ElementTree(root).write(OUT, encoding="utf-8", xml_declaration=True)
    logging.info("Wrote %s", OUT)

def main():
    categories = {}
    collected = {}
    cat_urls = sitemap_categories()
    logging.info("Found %d category URLs in sitemap", len(cat_urls))
    for n, cat_url in enumerate(cat_urls, 1):
        cid_match = re.search(r"category[_-]?(\d+)", urlparse(cat_url).path)
        if not cid_match: continue
        cid = cid_match.group(1)
        try:
            for page_url, soup in category_pages(cat_url):
                title = text_of(soup.select_one("h1")) or f"Категория {cid}"
                categories.setdefault(cid, title)
                for item in parse_listing(soup, cid):
                    collected.setdefault(item["id"], item)
        except Exception as e:
            logging.warning("Category error %s: %s", cat_url, e)
        logging.info("Categories processed %d/%d; products discovered: %d", n, len(cat_urls), len(collected))
    products = []
    for i, item in enumerate(collected.values(), 1):
        products.append(enrich_product(item))
        if i % 25 == 0: logging.info("Product details processed: %d/%d", i, len(collected))
    if not products:
        raise SystemExit("No products discovered. Inspect site markup/selectors before publishing.")
    build_feed(products, categories)
    logging.info("Discovered %d products; feed generated.", len(products))

if __name__ == "__main__":
    import os
    main()
