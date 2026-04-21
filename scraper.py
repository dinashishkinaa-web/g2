"""
G2 Category Scraper
Scrapes product names and descriptions from any G2 category page.

Setup:
    pip install playwright beautifulsoup4 lxml
    python -m playwright install chromium

Run:
    python scraper.py
    python scraper.py --url https://www.g2.com/categories/crm --out crm_products
    python scraper.py --visible   # show browser window (useful for debugging)
"""

import argparse
import asyncio
import csv
import json
import random
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

from playwright.async_api import BrowserContext, Page, async_playwright

# ── defaults ──────────────────────────────────────────────────────────────────
DEFAULT_URL = "https://www.g2.com/categories/contact-center"
DEFAULT_OUT  = "g2_products"

# G2 CSS selectors (update here if G2 changes its markup)
SELECTORS = {
    # container for one product card
    "card": [
        "[data-testid='product-listing']",
        ".product-listing",
        "[class*='productListing']",
        "li[class*='product']",
    ],
    # product name inside a card
    "name": [
        "[data-testid='product-name']",
        ".product-listing__product-name a",
        "h3 a",
        "h4 a",
        "[class*='productName'] a",
        "[class*='product-name'] a",
    ],
    # short description inside a card
    "description": [
        "[data-testid='product-description']",
        ".product-listing__description",
        "p.ws-pw",
        "[class*='productDescription']",
        "[class*='product-description']",
        "p[class*='description']",
    ],
    # link to the product page
    "link": [
        "a[href*='/products/'][href*='/reviews']",
        "a[href*='/products/']",
    ],
    # "next page" button
    "next_page": [
        "a[aria-label='Next Page']",
        "a[rel='next']",
        "[data-testid='pagination-next']",
        ".pagination__next a",
        "li.next a",
    ],
    # wait-for selector after page load (confirms products rendered)
    "ready": [
        "[data-testid='product-listing']",
        ".product-listing",
    ],
}


@dataclass
class Product:
    name: str
    description: str
    url: Optional[str] = None


# ── helpers ───────────────────────────────────────────────────────────────────

async def first_match(page: Page, selectors: list[str]) -> Optional[object]:
    for sel in selectors:
        el = await page.query_selector(sel)
        if el:
            return el
    return None


async def query_all_matching(page_or_el, selectors: list[str]) -> list:
    for sel in selectors:
        els = await page_or_el.query_selector_all(sel)
        if els:
            return els
    return []


async def human_delay(min_ms: int = 800, max_ms: int = 2200) -> None:
    await asyncio.sleep(random.uniform(min_ms, max_ms) / 1000)


async def scroll_page(page: Page) -> None:
    """Scroll gradually so lazy-loaded cards appear."""
    prev = -1
    stale = 0
    while stale < 3:
        h = await page.evaluate("document.body.scrollHeight")
        if h == prev:
            stale += 1
        else:
            stale = 0
        prev = h
        await page.evaluate("window.scrollBy(0, window.innerHeight * 0.8)")
        await page.wait_for_timeout(random.randint(700, 1300))


async def wait_for_products(page: Page, timeout: int = 20_000) -> bool:
    for sel in SELECTORS["ready"]:
        try:
            await page.wait_for_selector(sel, timeout=timeout)
            return True
        except Exception:
            pass
    return False


# ── extraction ────────────────────────────────────────────────────────────────

async def extract_from_page(page: Page) -> list[Product]:
    cards = await query_all_matching(page, SELECTORS["card"])
    products: list[Product] = []

    for card in cards:
        # name
        name_el = await query_all_matching(card, SELECTORS["name"])
        if not name_el:
            continue
        name = (await name_el[0].inner_text()).strip()
        if not name:
            continue

        # description
        desc_els = await query_all_matching(card, SELECTORS["description"])
        description = (await desc_els[0].inner_text()).strip() if desc_els else ""

        # url
        link_els = await query_all_matching(card, SELECTORS["link"])
        url = None
        if link_els:
            href = await link_els[0].get_attribute("href")
            if href:
                url = href if href.startswith("http") else "https://www.g2.com" + href

        products.append(Product(name=name, description=description, url=url))

    return products


# ── pagination ────────────────────────────────────────────────────────────────

async def get_next_page_url(page: Page) -> Optional[str]:
    """Return the href of the 'Next' button, or None if last page."""
    for sel in SELECTORS["next_page"]:
        el = await page.query_selector(sel)
        if el:
            # make sure it's not disabled
            disabled = await el.get_attribute("disabled")
            aria_disabled = await el.get_attribute("aria-disabled")
            if disabled is not None or aria_disabled == "true":
                return None
            href = await el.get_attribute("href")
            if href:
                return href if href.startswith("http") else "https://www.g2.com" + href
    return None


async def get_total_pages(page: Page) -> int:
    """Try to read total page count from pagination controls."""
    try:
        # look for explicit page-number links and take the max
        links = await page.query_selector_all(
            ".pagination a, [data-testid='pagination'] a, [aria-label*='Page']"
        )
        nums = []
        for el in links:
            t = (await el.inner_text()).strip()
            if t.isdigit():
                nums.append(int(t))
        if nums:
            return max(nums)
    except Exception:
        pass
    return 1


# ── main scrape loop ──────────────────────────────────────────────────────────

async def scrape(
    url: str,
    out_stem: str,
    headless: bool = True,
    max_pages: Optional[int] = None,
) -> list[Product]:

    all_products: list[Product] = []
    visited: set[str] = set()

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=headless)
        context: BrowserContext = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1440, "height": 900},
            locale="en-US",
            extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
        )

        # block images/fonts to speed up loading
        await context.route(
            "**/*.{png,jpg,jpeg,gif,webp,svg,ico,woff,woff2,ttf,otf,mp4,mp3}",
            lambda r: r.abort(),
        )

        page = await context.new_page()
        current_url = url
        page_num = 0

        while current_url and current_url not in visited:
            if max_pages and page_num >= max_pages:
                print(f"Reached max_pages limit ({max_pages}), stopping.")
                break

            page_num += 1
            visited.add(current_url)
            print(f"\n[Page {page_num}] {current_url}")

            try:
                await page.goto(current_url, wait_until="domcontentloaded", timeout=60_000)
            except Exception as e:
                print(f"  Navigation error: {e}")
                break

            # wait for product cards to render
            rendered = await wait_for_products(page)
            if not rendered:
                print("  Products did not render — page may require JS or show a captcha.")
                # save screenshot for debugging
                await page.screenshot(path=f"debug_page{page_num}.png")
                print(f"  Screenshot saved: debug_page{page_num}.png")
                break

            await scroll_page(page)

            products = await extract_from_page(page)
            print(f"  Extracted {len(products)} products")
            all_products.extend(products)

            # auto-save after every page so data isn't lost on errors
            save_results(all_products, out_stem, silent=True)

            next_url = await get_next_page_url(page)
            if next_url:
                await human_delay(1500, 3000)  # polite delay between pages
            current_url = next_url

        await browser.close()

    return all_products


# ── output ────────────────────────────────────────────────────────────────────

def save_results(products: list[Product], stem: str, silent: bool = False) -> None:
    csv_path = f"{stem}.csv"
    json_path = f"{stem}.json"

    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["name", "description", "url"])
        writer.writeheader()
        writer.writerows(asdict(p) for p in products)

    with open(json_path, "w", encoding="utf-8") as f:
        json.dump([asdict(p) for p in products], f, ensure_ascii=False, indent=2)

    if not silent:
        print(f"\nSaved {len(products)} products → {csv_path}, {json_path}")


# ── CLI ───────────────────────────────────────────────────────────────────────

async def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape G2 category page")
    parser.add_argument("--url",     default=DEFAULT_URL, help="G2 category URL")
    parser.add_argument("--out",     default=DEFAULT_OUT, help="Output file stem (no extension)")
    parser.add_argument("--pages",   type=int, default=None, help="Max pages to scrape (default: all)")
    parser.add_argument("--visible", action="store_true", help="Show browser window")
    args = parser.parse_args()

    print(f"Scraping: {args.url}")
    products = await scrape(
        url=args.url,
        out_stem=args.out,
        headless=not args.visible,
        max_pages=args.pages,
    )

    if not products:
        print(
            "\nNo products found. Possible reasons:\n"
            "  1. G2 showed a captcha — run with --visible to check\n"
            "  2. HTML structure changed — inspect debug_page1.png\n"
            "  3. Network/firewall issue"
        )
        sys.exit(1)

    save_results(products, args.out)

    print(f"\nSample (first 5):")
    for p in products[:5]:
        desc = p.description[:80] + "..." if len(p.description) > 80 else p.description
        print(f"  [{p.name}] {desc}")


if __name__ == "__main__":
    asyncio.run(main())
