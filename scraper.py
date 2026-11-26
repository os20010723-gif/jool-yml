
import re
import os
import time
import logging
from datetime import datetime
from urllib.parse import urljoin, urlparse
from xml.etree.ElementTree import Element, SubElement, ElementTree

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

BASE = "https://jool.ru/"
OUT = "docs/yml.xml"
DELAY = 1

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")


def absolute_url(url):
    return urljoin(BASE, url.strip()) if url else ""


def text_of(node):
    return node.get_text(" ", strip=True) if node else ""


def clean_price(value):
    match = re.search(r"\d[\d\s\u00a0\u202f]*(?:[.,]\d{1,2})?", value or "")
    if not match:
        return ""
    return re.sub(r"\s+", "", match.group(0)).replace(",", ".")


def get_soup(page, url):
    time.sleep(DELAY)
    response = page.goto(url, wait_until="domcontentloaded", timeout=60000)
    if not response or response.status >= 400:
        raise RuntimeError(f"Не удалось открыть {url}")
    return BeautifulSoup(page.content(), "html.parser")


def category_id(url):
    match = re.search(
        r"/category[_-]?(\d+)(?:_offset_\d+)?(?:/|\.html)?$",
        urlparse(url).path,
        re.I
    )
    return match.group(1) if match else None


def get_categories(soup):
    result = set()
    for loc in soup.find_all("loc"):
        url = text_of(loc)
        if re.search(r"/category[_-]?\d+\.html$", urlparse(url).path, re.I):
            result.add(url)
    return sorted(result)
    
def category_pages(page, first_url):
    cid = category_id(first_url)
    queue = [first_url]
    seen = set()

    while queue:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)

        soup = None

        for attempt in range(1, 4):
            try:
                soup = get_soup(page, url)
                break
            except Exception as e:
                logging.warning(
                    "Ошибка страницы %s, попытка %d из 3: %s",
                    url, attempt, e
                )
                time.sleep(5 * attempt)

           if soup is None:
            logging.error(
                "Категория пропущена после 3 неудачных попыток: %s",
                url
            )
            continue

        yield soup

        for a in soup.select("ul.pagination a[href]"):
            next_url = absolute_url(a.get("href"))
            if category_id(next_url) == cid and next_url not in seen:
                queue.append(next_url)

def parse_products(soup, cid):
    for card in soup.select("div.catalog-item"):
        link = card.select_one("a.title[href]") or card.select_one('a[href*="product_"]')
        if not link:
            continue

        url = absolute_url(link.get("href"))
        match = re.search(r"product_(\d+)\.html", url)
        if not match:
            continue

        pid = match.group(1)
        name = text_of(card.select_one('[itemprop="name"]')) or text_of(link)
        price = clean_price(text_of(card.select_one("span.price")))
        sku = text_of(card.select_one("span.articul b")) or pid
        availability = text_of(card.select_one("span.avail")).lower()

        available = (
            "true"
            if "в наличии" in availability and "нет в наличии" not in availability
            else "false"
        )

        description = text_of(card.select_one(".short-info"))

        if name:
            yield {
                "id": pid,
                "sku": sku,
                "url": url,
                "name": name,
                "price": price,
                "available": available,
                "description": description,
                "category_id": cid
            }


def add(parent, tag, value):
    if value:
        SubElement(parent, tag).text = str(value)


def build_feed(products, categories):
    root = Element("yml_catalog", date=datetime.now().strftime("%Y-%m-%d %H:%M"))
    shop = SubElement(root, "shop")

    add(shop, "name", "Jool")
    add(shop, "company", "Jool")
    add(shop, "url", BASE)

    currencies = SubElement(shop, "currencies")
    SubElement(currencies, "currency", id="RUB", rate="1")

    cats = SubElement(shop, "categories")
    for cid, name in sorted(categories.items()):
        SubElement(cats, "category", id=cid).text = name

    offers = SubElement(shop, "offers")

    for p in products:
        if not p["price"]:
            logging.warning("Пропущен товар без цены: %s", p["name"])
            continue

        offer = SubElement(
            offers, "offer",
            id=p["id"],
            available=p["available"]
        )

        add(offer, "url", p["url"])
        add(offer, "price", p["price"])
        add(offer, "currencyId", "RUB")
        add(offer, "categoryId", p["category_id"])
        add(offer, "name", p["name"])
        add(offer, "vendorCode", p["sku"])
        add(offer, "description", p["description"])

    os.makedirs("docs", exist_ok=True)
    ElementTree(root).write(OUT, encoding="utf-8", xml_declaration=True)
    logging.info("Фид создан: %s", OUT)


def main():
    products = {}
    categories = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()

        logging.info("Открываем sitemap...")
        sitemap = get_soup(page, urljoin(BASE, "sitemap.xml"))
        urls = get_categories(sitemap)

        logging.info("Найдено категорий: %d", len(urls))

        for number, url in enumerate(urls, 1):
            cid = category_id(url)
            if not cid:
                continue

            logging.info("Категория %d/%d: %s", number, len(urls), url)

            for soup in category_pages(page, url):
                name = text_of(soup.select_one("h1")) or f"Категория {cid}"
                categories.setdefault(cid, name)

                for product in parse_products(soup, cid):
                    products.setdefault(product["id"], product)

            logging.info("Товаров найдено: %d", len(products))

        browser.close()

    if not products:
        raise RuntimeError("Товары не найдены. Проверьте доступность сайта.")

    build_feed(list(products.values()), categories)
    logging.info("Всего найдено товаров: %d", len(products))


if __name__ == "__main__":
    main()
