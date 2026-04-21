"""
G2 Category Scraper
Scrapes product names and descriptions from a G2 category page.

Requirements:
    pip install playwright beautifulsoup4 lxml
    python -m playwright install chromium
"""

import asyncio
import csv
import json
import time
from dataclasses import dataclass, asdict
from typing import Optional

from playwright.async_api import async_playwright, Page


TARGET_URL = "https://www.g2.com/categories/contact-center"
OUTPUT_CSV = "g2_products.csv"
OUTPUT_JSON = "g2_products.json"


@dataclass
class Product:
    name: str
    description: str
    url: Optional[str] = None


async def scroll_to_bottom(page: Page) -> None:
    """Scroll down gradually so lazy-loaded cards appear."""
    prev_height = 0
    for _ in range(30):
        height = await page.evaluate("document.body.scrollHeight")
        if height == prev_height:
            break
        prev_height = height
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await page.wait_for_timeout(1200)


async def extract_products(page: Page) -> list[Product]:
    products = []

    # G2 product cards selector (as of 2025)
    cards = await page.query_selector_all("[data-testid='product-listing']")

    # Fallback: older selector pattern
    if not cards:
        cards = await page.query_selector_all(".product-listing")

    for card in cards:
        # --- name ---
        name_el = await card.query_selector(
            "[data-testid='product-name'], "
            ".product-listing__product-name a, "
            "h3 a"
        )
        if not name_el:
            continue
        name = (await name_el.inner_text()).strip()

        # --- description ---
        desc_el = await card.query_selector(
            "[data-testid='product-description'], "
            ".product-listing__description, "
            "p.ws-pw"
        )
        description = (await desc_el.inner_text()).strip() if desc_el else ""

        # --- product page link ---
        link_el = await card.query_selector("a[href*='/products/']")
        url = await link_el.get_attribute("href") if link_el else None
        if url and not url.startswith("http"):
            url = "https://www.g2.com" + url

        products.append(Product(name=name, description=description, url=url))

    return products


async def get_total_pages(page: Page) -> int:
    """Try to read the total number of pages from pagination."""
    try:
        last_page_el = await page.query_selector(
            "[data-testid='pagination-last'], "
            ".pagination__last a, "
            "a[aria-label='Last Page']"
        )
        if last_page_el:
            text = await last_page_el.inner_text()
            return int(text.strip())

        # fallback: find the highest page number link
        page_links = await page.query_selector_all(
            ".pagination a[data-page], "
            "[data-testid='pagination'] a"
        )
        numbers = []
        for el in page_links:
            t = (await el.inner_text()).strip()
            if t.isdigit():
                numbers.append(int(t))
        if numbers:
            return max(numbers)
    except Exception:
        pass
    return 1


def page_url(base: str, page_num: int) -> str:
    sep = "&" if "?" in base else "?"
    return base if page_num == 1 else f"{base}{sep}page={page_num}"


async def scrape(headless: bool = True) -> list[Product]:
    all_products: list[Product] = []

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=headless)
        context = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1440, "height": 900},
            locale="en-US",
        )

        page = await context.new_page()

        # Block unnecessary resources to speed things up
        await page.route(
            "**/*.{png,jpg,jpeg,gif,webp,svg,woff,woff2,ttf,mp4}",
            lambda r: r.abort(),
        )

        print(f"Opening {TARGET_URL} ...")
        await page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=60_000)

        # Wait for product cards to render
        await page.wait_for_timeout(3000)
        await scroll_to_bottom(page)

        total = await get_total_pages(page)
        print(f"Total pages: {total}")

        products = await extract_products(page)
        all_products.extend(products)
        print(f"Page 1 — {len(products)} products found")

        for pg in range(2, total + 1):
            url = page_url(TARGET_URL, pg)
            print(f"Opening page {pg}: {url}")
            await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            await page.wait_for_timeout(2500)
            await scroll_to_bottom(page)

            products = await extract_products(page)
            all_products.extend(products)
            print(f"Page {pg} — {len(products)} products found")

            time.sleep(1)  # polite delay between pages

        await browser.close()

    return all_products


def save_results(products: list[Product]) -> None:
    # CSV
    with open(OUTPUT_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["name", "description", "url"])
        writer.writeheader()
        writer.writerows(asdict(p) for p in products)
    print(f"Saved {len(products)} rows → {OUTPUT_CSV}")

    # JSON
    with open(OUTPUT_JSON, "w", encoding="utf-8") as f:
        json.dump([asdict(p) for p in products], f, ensure_ascii=False, indent=2)
    print(f"Saved {len(products)} rows → {OUTPUT_JSON}")


async def main() -> None:
    products = await scrape(headless=True)

    if not products:
        print(
            "\nNo products extracted. G2 may have changed its HTML structure.\n"
            "Try running with headless=False to inspect the page manually:\n"
            "  products = await scrape(headless=False)"
        )
        return

    save_results(products)
    print("\nSample results:")
    for p in products[:3]:
        print(f"  {p.name!r}: {p.description[:80]}...")


if __name__ == "__main__":
    asyncio.run(main())
