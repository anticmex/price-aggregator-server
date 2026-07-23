"""
Гибридный парсер Перекрёстка: Chrome для прогрева + перехват API JSON.
"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import AsyncGenerator

from app.parsers.base import BaseParser, ParsedPrice
from app.parsers.browser_manager import BrowserManager

logger = logging.getLogger(__name__)


class PerekrestokHybridParser(BaseParser):
    chain_name: str = "Перекрёсток"
    requests_per_second: float = 2.0
    BASE_URL = "https://www.perekrestok.ru"
    SEARCH_API_PATTERN = "/catalog/search/all"

    def __init__(self, db_session, chain_id: int | None = None):
        super().__init__(db_session, chain_id)
        self._browser_mgr: BrowserManager | None = None
        self._page = None
        self._search_results: list[dict] = []

    async def _ensure_browser(self) -> None:
        if self._page is not None:
            return

        profile_dir = str(
            Path(__file__).resolve().parent.parent.parent
            / "chrome_profiles"
            / "perekrestok"
        )

        self._browser_mgr = BrowserManager(
            port=None,
            profile_dir=profile_dir,
            base_url=self.BASE_URL,
            blocked_resources=["image", "stylesheet", "font", "media"],
            incognito=False,
            proxy="http://172.18.0.1:18082",
        )

        logger.info("PerekrestokHybrid: starting Chrome...")
        await self._browser_mgr.start()
        self._page = self._browser_mgr.page

        await self._page.goto(self.BASE_URL, wait_until="domcontentloaded")
        await asyncio.sleep(3)

        html = await self._page.content()
        if "captcha" in html.lower() or "xpvnsulc" in html:
            raise RuntimeError("PerekrestokHybrid: captcha detected on warmup")

        logger.info("PerekrestokHybrid: browser warmed up")

    async def close(self) -> None:
        if self._browser_mgr:
            await self._browser_mgr.stop()
            self._browser_mgr = None
            self._page = None

    async def prepare(self, city: str, address: str | None = None) -> None:
        await self._ensure_browser()
        search_term = address or city
        if search_term:
            await self._set_city_via_ui(search_term)

    async def _set_city_via_ui(self, city: str) -> None:
        import time
        page = self._page
        if page is None:
            return

        search_term = getattr(self, "_address", None) or city
        logger.info("PerekrestokHybrid: setting address to %r via UI", search_term)
        t_total = time.perf_counter()

        address_btn_selectors = [
            'button[data-testid="delivery-button"]',
            'button[class*="delivery-button"]',
            'button[class*="address"]',
            '[data-testid="header-address"]',
        ]

        clicked = False
        for sel in address_btn_selectors:
            btn = page.locator(sel).first
            try:
                if await btn.is_visible():
                    await btn.click()
                    clicked = True
                    logger.info("Clicked address button via: %s (elapsed=%.3fs)", sel, time.perf_counter() - t_total)
                    await asyncio.sleep(0.3)
                    break
            except Exception:
                continue

        if not clicked:
            logger.warning("Could not find address button")
            return

        input_selectors = [
            'input[placeholder*="город"]',
            'input[placeholder*="адрес"]',
            'input[aria-label="Адрес"]',
            'input[type="text"]',
        ]

        city_input = None
        for sel in input_selectors:
            inp = page.locator(sel).first
            try:
                if await inp.is_visible():
                    city_input = inp
                    logger.info("Found city input via: %s (elapsed=%.3fs)", sel, time.perf_counter() - t_total)
                    break
            except Exception:
                continue

        if city_input is None:
            logger.warning("Could not find city input")
            await page.keyboard.press("Escape")
            return

        await city_input.fill("")
        await asyncio.sleep(0.1)
        await city_input.type(search_term, delay=3)
        await asyncio.sleep(0.2)

        suggestion_selectors = [
            '[role="option"]',
            '[class*="suggestion"]',
            '[data-testid="suggestion"]',
            'li[class*="item"]',
        ]

        selected = False
        t_suggestion_start = time.perf_counter()
        for _ in range(30):
            for sel in suggestion_selectors:
                sug = page.locator(sel).first
                try:
                    if await sug.is_visible():
                        await sug.click()
                        selected = True
                        logger.info("Selected suggestion in %.3fs", time.perf_counter() - t_suggestion_start)
                        break
                except Exception:
                    continue
            if selected:
                break
            await asyncio.sleep(0.1)

        if not selected:
            logger.warning("No suggestion found, pressing Enter on input")
            await city_input.press("Enter")
        else:
            await asyncio.sleep(0.3)
            await city_input.press("Enter")
            logger.info("Pressed Enter after suggestion (elapsed=%.3fs)", time.perf_counter() - t_total)

        t_check_start = time.perf_counter()
        modal_closed = False
        for _ in range(20):
            try:
                inp_visible = await city_input.is_visible(timeout=500)
                if not inp_visible:
                    modal_closed = True
                    break
            except Exception:
                modal_closed = True
                break
            await asyncio.sleep(0.1)

        if modal_closed:
            logger.info("Modal closed in %.3fs, total=%.3fs", time.perf_counter() - t_check_start, time.perf_counter() - t_total)
        else:
            logger.warning("Modal not closed by Enter, falling back to submit button polling")
            submit_selectors = [
                'button[type="submit"]',
                'button[class*="submit"]',
                'button:has-text("Подтвердить")',
                'button:has-text("Сохранить")',
            ]
            for _ in range(40):
                for sel in submit_selectors:
                    sub = page.locator(sel).first
                    try:
                        if await sub.is_visible():
                            await sub.click()
                            logger.info("Clicked submit fallback in %.3fs", time.perf_counter() - t_check_start)
                            modal_closed = True
                            break
                    except Exception:
                        continue
                if modal_closed:
                    break
                await asyncio.sleep(0.1)

        logger.info("City change completed, total=%.3fs", time.perf_counter() - t_total)

    async def _handle_search_response(self, response) -> None:
        try:
            body = await response.body()
            text = body.decode("utf-8", errors="replace")
            data = json.loads(text)
            self._search_results.append(data)
            products = data.get("content", {}).get("products", [])
            logger.debug("Captured API response: %d products", len(products))
        except Exception as exc:
            logger.debug("Failed to handle response: %s", exc)

    async def _fallback_dom_parse(self, query: str, city: str) -> list[ParsedPrice]:
        logger.info("Falling back to DOM parsing for query=%r", query)
        from app.parsers.perekrestok_chrome import PerekrestokChromeParser

        old_parser = PerekrestokChromeParser(db_session=self._db, chain_id=self._chain_id)
        old_parser._browser_mgr = self._browser_mgr

        parsed_items: list[ParsedPrice] = []
        try:
            async for event in old_parser.parse_catalog(query, city=city):
                if event["type"] == "product":
                    parsed_items.append(event["data"])
        except Exception as exc:
            logger.error("DOM fallback failed: %s", exc)

        return parsed_items

    async def parse_catalog(self, search_query: str, city: str = "", address: str = "") -> AsyncGenerator[dict, None]:
        chain_id = await self._resolve_chain_id()
        await self._throttle()
        await self._ensure_browser()

        self._search_results.clear()

        def on_response(response):
            url = response.url
            if self.SEARCH_API_PATTERN in url and "textQuery=" in url:
                asyncio.create_task(self._handle_search_response(response))

        self._page.on("response", on_response)

        try:
            selectors = [
                'input[type="search"]',
                'input[placeholder*="Поиск"]',
                'input[placeholder*="поиск"]',
                '[data-testid="search-input"]',
                'input[name="q"]',
                'input[autocomplete="off"]',
            ]
            search_input = None
            for sel in selectors:
                inp = self._page.locator(sel)
                if await inp.count() > 0:
                    search_input = inp.first
                    logger.info("Found search input via: %s", sel)
                    break

            if search_input is None:
                logger.warning("Search input not found, falling back to DOM")
                items = await self._fallback_dom_parse(search_query, city)
                for item in items:
                    yield {"type": "product", "data": item}
                yield {"type": "search_complete", "saved": len(items), "query": search_query}
                return

            await search_input.click()
            await asyncio.sleep(0.3)
            await search_input.fill("")
            await asyncio.sleep(0.2)
            await search_input.type(search_query, delay=50)
            await asyncio.sleep(1.5)
            await search_input.press("Enter")
            await asyncio.sleep(3)

        except Exception as exc:
            logger.error("UI search failed: %s", exc)
            items = await self._fallback_dom_parse(search_query, city)
            for item in items:
                yield {"type": "product", "data": item}
            yield {"type": "search_complete", "saved": len(items), "query": search_query}
            return

        finally:
            try:
                self._page.remove_listener("response", on_response)
            except Exception:
                pass

        if not self._search_results:
            logger.warning("No API responses captured, falling back to DOM")
            items = await self._fallback_dom_parse(search_query, city)
            for item in items:
                yield {"type": "product", "data": item}
            yield {"type": "search_complete", "saved": len(items), "query": search_query}
            return

        data = None
        for result in self._search_results:
            products = result.get("content", {}).get("products", [])
            if products:
                data = result
                break

        if not data:
            logger.info("PerekrestokHybrid search %r: API returned empty results", search_query)
            yield {"type": "no_results", "query": search_query}
            return

        products = data.get("content", {}).get("products", [])
        logger.info("PerekrestokHybrid search %r: %d products from API", search_query, len(products))

        parsed_count = 0
        for item in products:
            try:
                product_id = str(item.get("id", ""))
                plu = item.get("masterData", {}).get("plu", "")
                sku = plu if plu else product_id
                if not sku:
                    continue

                raw_name = item.get("title", "")
                if not raw_name:
                    continue

                price_tag = item.get("priceTag", {}) or {}
                price = price_tag.get("price")
                if price is None:
                    continue
                price = float(price) / 100

                image_url = ""
                image_data = item.get("image")
                if isinstance(image_data, dict):
                    image_url = image_data.get("url") or image_data.get("src") or image_data.get("path") or ""
                    if not image_url and "images" in image_data and isinstance(image_data["images"], list) and image_data["images"]:
                        first_img = image_data["images"][0]
                        image_url = first_img.get("url") if isinstance(first_img, dict) else first_img
                elif isinstance(image_data, str):
                    image_url = image_data

                if not image_url:
                    def find_url_recursive(obj):
                        if isinstance(obj, str) and ("tsx.x5static.net" in obj or "img.perekrestok.ru" in obj):
                            return obj
                        if isinstance(obj, dict):
                            for v in obj.values():
                                res = find_url_recursive(v)
                                if res:
                                    return res
                        elif isinstance(obj, list):
                            for i in obj:
                                res = find_url_recursive(i)
                                if res:
                                    return res
                        return None

                    image_url = find_url_recursive(item) or ""

                if image_url and image_url.startswith("/"):
                    image_url = f"{self.BASE_URL}{image_url}"

                if image_url and "%s" in image_url:
                    image_url = image_url.replace("%s", "400x400-fit")

                brand = item.get("masterData", {}).get("brand", "")
                slug = item.get("masterData", {}).get("slug")
                product_id_str = str(item.get("id", ""))

                if slug and slug not in ("null", "undefined", ""):
                    source_url = f"{self.BASE_URL}/product/{slug}"
                elif product_id_str and product_id_str not in ("null", "undefined", ""):
                    source_url = f"{self.BASE_URL}/product/{product_id_str}"
                else:
                    source_url = self.BASE_URL

                is_promo = False
                labels = item.get("labels", [])
                if isinstance(labels, list):
                    for label in labels:
                        if isinstance(label, dict) and label.get("type") == "promo":
                            is_promo = True
                            break

                parsed = ParsedPrice(
                    external_sku=sku,
                    raw_name=raw_name,
                    store_id="",
                    price=price,
                    search_query=search_query,
                    city=city,
                    currency="RUB",
                    is_promo=is_promo,
                    source_url=source_url,
                    raw_attributes={
                        "image_url": image_url,
                        "brand_name": brand,
                        "product_id": product_id_str,
                        "plu": plu,
                        "category": item.get("category", {}).get("title", ""),
                        "search_endpoint": "catalog/search/all",
                        "source": "hybrid_api",
                    },
                )
                parsed_count += 1
                yield {"type": "product", "data": parsed}

            except Exception as exc:
                logger.warning("Error processing product: %s", exc)
                continue

        yield {"type": "search_complete", "saved": parsed_count, "query": search_query}