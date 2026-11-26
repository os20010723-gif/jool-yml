
#!/usr/bin/env python3
import os
import re
import time
import logging
from datetime import datetime
from urllib.parse import urljoin, urlparse
from xml.etree.ElementTree import Element, SubElement, ElementTree

import requests
from bs4 import BeautifulSoup

BASE = "https://jool.ru/"
SITEMAP = urljoin(BASE, "sitemap.xml")
OUT = "docs/yml.xml"

DELAY = 1
TIMEOUT = 25

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s: %(message)s"
)

session = requests.Session()
session.headers.update({
    "User-Agent": "Mozilla/5.0 (compatible; JoolYmlFeedBot/1.0)"
})


def get_soup(url):
    time.sleep(DELAY)
    response = session.get(url, timeout=TIMEOUT)
    response.raise_for_status()

    if not response.encoding or response.encoding.lower() == "iso-8859-1":
        response.encoding = response.apparent_encoding

    return BeautifulSoup(response.text, "html.parser")


def text_of(node):
    return node.get_text(" ", strip=True) if node else ""


def absolute_url(url):
    if not url:
        return ""
    return urljoin(BASE, url.strip())


def clean_price(value):
    if not value:
        return ""
    match = re.search(r"\d[\d\s\u00a0\u202f]*(?:[.,]\d{1,2})?", value)
    if not match:
        return ""
    return re.sub(r"\s+", "", match.group(0).replace("\u00a0", "").replace("\u202f", "")).replace(",", ".")


def sitemap_categories():
    soup = get_soup(SITEMAP)
    result = set()

    for loc in soup.find_all("loc"):
        url = text_of(loc)
        path = urlparse(url).path.lower()

        if re.search(r"/category[_-]?\d+\.html$", path):
            result.add(url)

    return sorted(result)


def category_id_from_url(url):
    match = re.search(
        r"/category[_-]?(\d+)(?:_offset_\d+)?(?:/|\.html)?$",
        urlparse(url).path,
        re.I
    )
    return match.group(1) if match else None


def category_pages(first_url):
    category_id = category_id_from_url(first_url)
    queue = [first_url]
    seen = set()

    while queue:
        url = queue.pop(0)

        if url in seen:
            continue

        seen.add(url)

        try:
            soup = get_soup(url)
        except Exception as error:
            logging.warning("Не удалось открыть страницу %s: %s", url, error)
            continue

        yield url, soup

        # Берём ссылки пагинации только этой категории
        for link in soup.select("ul.pagination a[href]"):
            next_url = absolute_url(link.get("href"))

            if category_id_from_url(next_url) != category_id:
                continue

            if next_url not in seen:
                queue.append(next_url)


def parse_products(soup, category_id):
    for card in soup.select("div.catalog-item"):
        title_link = card.select_one("a.title[href]")
        if not title_link:
            title_link = card.select_one('a[href*="product_"]')

        name_node = card.select_one('[itemprop="name"]')
        name = text_of(name_node)

        if not name:
            name = text_of(title_link)

        if not name or not title_link:
            continue

        product_url = absolute_url(title_link.get("href"))

        match = re.search(r"product_(\d+)\.html", product_url)
        if not match:
            match = re.search(r"catalog-item-(\d+)", str(card))

        if not match:
            continue

        product_id = match.group(1)

        sku_node = card.select_one("span.articul b")
        sku = text_of(sku_node) or product_id

        price_node = card.select_one("span.price")
        price = clean_price(text_of(price_node))

        availability_text = text_of(card.select_one("span.avail")).lower()

        if "в наличии" in availability_text and "нет в наличии" not in availability_text:
            available = "true"
        else:
            available = "false"

        description = text_of(
            card.select_one(".short-info[itemprop='description']")
        )

        yield {
            "id": product_id,
            "sku": sku,
            "url": product_url,
            "name": name,
            "price": price,
            "available": available,
            "description": description,
            "category_id": category_id,
        }


def add_text(parent, tag, value):
    if value:
        SubElement(parent, tag).text = str(value)


def build_feed(products, categories):
    root = Element(
        "yml_catalog",
        date=datetime.now().strftime("%Y-%m-%d %H:%M")
    )

    shop = SubElement(root, "shop")
    add_text(shop, "name", "Jool")
    add_text(shop, "company", "Jool")
    add_text(shop, "url", BASE)

    currencies = SubElement(shop, "currencies")
    SubElement(currencies, "currency", id="RUB", rate="1")

    category_element = SubElement(shop, "categories")

    for category_id, category_name in sorted(categories.items()):
        SubElement(
            category_element,
            "category",
            id=str(category_id)
        ).text = category_name

    offers = SubElement(shop, "offers")

    for product in products:
        if not product["price"]:
            logging.warning(
                "Пропущен товар без цены: %s",
                product["name"]
            )
            continue

        offer = SubElement(
            offers,
            "offer",
            id=product["id"],
            available=product["available"]
        )

        add_text(offer, "url", product["url"])
        add_text(offer, "price", product["price"])
        add_text(offer, "currencyId", "RUB")
        add_text(offer, "categoryId", product["category_id"])
        add_text(offer, "name", product["name"])
        add_text(offer, "vendorCode", product["sku"])
        add_text(offer, "description", product["description"])

    os.makedirs("docs", exist_ok=True)

    ElementTree(root).write(
        OUT,
        encoding="utf-8",
        xml_declaration=True
    )

    logging.info("Фид записан: %s", OUT)


def main():
    logging.info("Получаем список категорий...")
    category_urls = sitemap_categories()

    logging.info("Найдено категорий: %d", len(category_urls))

    categories = {}
    products = {}

    for number, category_url in enumerate(category_urls, 1):
        category_id = category_id_from_url(category_url)

        if not category_id:
            continue

        logging.info(
            "Категория %d из %d: %s",
            number,
            len(category_urls),
            category_url
        )

        for page_url, soup in category_pages(category_url):
            category_name = text_of(soup.select_one("h1"))

            if not category_name:
                category_name = "Категория " + category_id

            categories.setdefault(category_id, category_name)

            for product in parse_products(soup, category_id):
                products.setdefault(product["id"], product)

        logging.info("Найдено товаров: %d", len(products))

    if not products:
        raise SystemExit(
            "Товары не найдены. Проверьте доступность сайта и HTML."
        )

    build_feed(list(products.values()), categories)

    logging.info("Готово! Всего товаров: %d", len(products))


if __name__ == "__main__":
    main()
