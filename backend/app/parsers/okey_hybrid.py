"""
Гибридный парсер О'КЕЙ: WAF блокирует REST endpoint'ы (403),
поэтому используем оптимизированный DOM-парсинг.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import AsyncGenerator

from app.parsers.base import BaseParser, ParsedPrice
from app.parsers.browser_manager import BrowserManager

logger = logging.getLogger(__name__)


class OkeyHybridParser(BaseParser):
    chain_name: str = "О'КЕЙ"
    requests_per_second: float = 2.0
    _max_pages: int = 10

    BASE_URL = "https://www.okeydostavka.ru"

    CITY_URL_MAP = {
        "Москва": "https://www.okeydostavka.ru/msk?storeId=10151&catalogId=10551",
        "Санкт-Петербург": "https://www.okeydostavka.ru/spb?storeId=10653&catalogId=10551",
        "Астрахань": "https://www.okeydostavka.ru/ast?storeId=800002003&catalogId=10551",
        "Воронеж": "https://www.okeydostavka.ru/vrn?storeId=800003501&catalogId=10551",
        "Екатеринбург": "https://www.okeydostavka.ru/ekb?storeId=800002501&catalogId=10551",
        "Иваново": "https://www.okeydostavka.ru/iva?storeId=715842534&catalogId=10551",
        "Иркутск": "https://www.okeydostavka.ru/irk?storeId=800003502&catalogId=10551",
        "Краснодар": "https://www.okeydostavka.ru/krd?storeId=715841534&catalogId=10551",
        "Красноярск": "https://www.okeydostavka.ru/kry?storeId=800002503&catalogId=10551",
        "Липецк": "https://www.okeydostavka.ru/lip?storeId=800000001&catalogId=10551",
        "Мурманск": "https://www.okeydostavka.ru/mur?storeId=800000002&catalogId=10551",
        "Нижний Новгород": "https://www.okeydostavka.ru/nnv?storeId=715842034&catalogId=10551",
        "Новосибирск": "https://www.okeydostavka.ru/nsk?storeId=800002502&catalogId=10551",
        "Новочеркасск": "https://www.okeydostavka.ru/nck?storeId=800000503&catalogId=10551",
        "Омск": "https://www.okeydostavka.ru/oms?storeId=800003003&catalogId=10551",
        "Оренбург": "https://www.okeydostavka.ru/orb?storeId=800002002&catalogId=10551",
        "Ростов-на-Дону": "https://www.okeydostavka.ru/rnd?storeId=800000502&catalogId=10551",
        "Сочи": "https://www.okeydostavka.ru/sch?storeId=715841535&catalogId=10551",
        "Сургут": "https://www.okeydostavka.ru/sur?storeId=800003002&catalogId=10551",
        "Тольятти": "https://www.okeydostavka.ru/tol?storeId=800000501&catalogId=10551",
        "Тюмень": "https://www.okeydostavka.ru/tym?storeId=800003001&catalogId=10551",
        "Уфа": "https://www.okeydostavka.ru/ufa?storeId=800002001&catalogId=10551",
    }

    def __init__(self, db_session, chain_id: int | None = None):
        super().__init__(db_session, chain_id)
        self._browser_mgr: BrowserManager | None = None
        self._page = None
        self._current_city_url: str = self.CITY_URL_MAP["Санкт-Петербург"]

    @staticmethod
    def _resolve_city_url(city: str) -> str | None:
        city_clean = city.strip().lower()
        for k, v in OkeyHybridParser.CITY_URL_MAP.items():
            if k.lower() == city_clean:
                return v
        return None

    @staticmethod
    def _extract_store_id(url: str) -> str:
        import re
        m = re.search(r"[?&]storeId=(\d+)", url)
        return m.group(1) if m else "10653"

    async def _ensure_browser(self) -> None:
        if self._page is not None and not self._page.is_closed():
            return

        profile_dir = str(
            Path(__file__).resolve().parent.parent.parent
            / "chrome_profiles"
            / "okey"
        )

        self._browser_mgr = BrowserManager(
            port=None,
            profile_dir=profile_dir,
            base_url=self.BASE_URL,
            blocked_resources=["image", "font", "media"],
            incognito=False,
            proxy="http://172.18.0.1:18082",
        )

        logger.info("OkeyHybrid: starting Chrome...")
        await self._browser_mgr.start()
        self._page = self._browser_mgr.page

    async def close(self) -> None:
        if self._browser_mgr:
            await self._browser_mgr.stop()
            self._browser_mgr = None
            self._page = None

    async def prepare(self, city: str, address: str | None = None) -> None:
        city_raw = (city or "").strip()
        if city_raw.lower().startswith("г "):
            city_raw = city_raw[2:]
        city_name = city_raw.split(",")[0].strip()

        base_url = self._resolve_city_url(city_name)
        if base_url is None:
            logger.warning("Город '%s' не найден в маппинге О'КЕЙ, берём СПб", city_name)
            base_url = self.CITY_URL_MAP["Санкт-Петербург"]
        else:
            logger.info("О'КЕЙ: выбран город '%s', URL: %s", city_name, base_url)

        self._current_city_url = base_url

        process_alive = (
            self._browser_mgr is not None
            and self._browser_mgr.process is not None
            and self._browser_mgr.process.poll() is None
        )
        page_alive = self._page is not None and not self._page.is_closed()

        if not process_alive or not page_alive:
            if self._browser_mgr is not None:
                await self._browser_mgr.stop()
            await self._ensure_browser()

        # Single goto with navigation-interruption handling
        try:
            await self._page.goto(base_url, wait_until="domcontentloaded", timeout=15000)
        except Exception as exc:
            err_msg = str(exc).lower()
            if "interrupted" in err_msg or "navigation" in err_msg:
                logger.warning("OkeyHybrid: navigation interrupted during goto, waiting...")
                await asyncio.sleep(2)
            else:
                raise

        # Minimal warmup: scroll + wait (no fragile clicks)
        await self._page.evaluate("window.scrollTo(0, Math.random() * 300 + 100)")
        await asyncio.sleep(2.0)

        # Verify search input is present — if not, retry once
        try:
            await self._page.locator("#SimpleSearchForm_SearchTerm").wait_for(
                state="visible", timeout=5000
            )
            logger.info("OkeyHybrid: search input visible, page ready")
        except Exception:
            logger.warning("OkeyHybrid: search input not visible after warmup, retrying goto...")
            try:
                await self._page.goto(base_url, wait_until="domcontentloaded", timeout=15000)
            except Exception as exc2:
                err_msg2 = str(exc2).lower()
                if "interrupted" in err_msg2 or "navigation" in err_msg2:
                    await asyncio.sleep(2)
                else:
                    raise
            await asyncio.sleep(1)
            await self._page.locator("#SimpleSearchForm_SearchTerm").wait_for(
                state="visible", timeout=10000
            )

        logger.info("OkeyHybrid: prepare complete for %s", city_name)

    async def _search_products(self, query: str, city: str = "") -> list[ParsedPrice]:
        chain_id = await self._resolve_chain_id()
        await self._throttle()

        page = self._page
        if page is None:
            raise RuntimeError("Браузер не запущен")

        # Проверка: страница жива и на нужном домене
        if page.is_closed():
            raise RuntimeError("Страница закрыта перед поиском")
        if "okeydostavka.ru" not in page.url:
            logger.warning("URL сбился: %s, перезагружаем...", page.url)
            await page.goto(self._current_city_url, wait_until="domcontentloaded")
            await asyncio.sleep(1)

        # Разбудить страницу перед поиском (фоновый Chrome может "заснуть")
        await page.bring_to_front()
        await page.evaluate("window.focus()")
        await asyncio.sleep(0.5)

        logger.info("О'КЕЙ: поиск '%s'", query)

        search_input = page.locator("#SimpleSearchForm_SearchTerm")
        await search_input.wait_for(state="visible", timeout=15000)
        await search_input.click()
        await search_input.fill("")
        await search_input.type(query, delay=50)
        await page.keyboard.press("Enter")

        # Wait for DOM to show either products or no-results (not URL-based)
        try:
            await page.wait_for_function(
                """() => {
                    const hasProducts = document.querySelectorAll(
                        'div.product[data-catentry-id]'
                    ).length > 0;
                    const hasNoResults = document.body && (
                        document.body.innerText.includes('ничего не найдено') ||
                        document.querySelector(
                            '.no-results, [class*="noResults"], [class*="empty-result"], [class*="not-found"]'
                        ) !== null
                    );
                    return hasProducts || hasNoResults;
                }""",
                timeout=10000,
            )
        except Exception:
            logger.warning(
                "OkeyHybrid: timeout waiting for products/no-results after search"
            )
            await asyncio.sleep(2)

        async def _detect_no_results() -> bool:
            return await page.evaluate("""() => {
                if (!document.body) return false;
                const text = document.body.innerText;
                const hasText = text.includes('По вашему запросу ничего не найдено') ||
                                text.includes('ничего не найдено');
                const el = document.querySelector(
                    '.no-results, [class*="noResults"], [class*="empty-result"], [class*="not-found"]'
                );
                const hasEl = el && el.offsetParent !== null;
                return hasText || hasEl;
            }""")

        if await _detect_no_results():
            logger.info("О'КЕЙ: товаров не найдено по '%s'", query)
            return []

        # Verify products are actually present
        try:
            await page.wait_for_function(
                "() => document.querySelectorAll('div.product[data-catentry-id]').length > 0",
                timeout=5000,
            )
        except Exception:
            logger.warning("OkeyHybrid: no products loaded after search, treating as no_results")
            return []

        # pageSize=72 goto removed — it caused redirect issues that dropped search params.
        # Default page size is handled via pagination below.

        seen_skus = set()
        all_parsed: list[ParsedPrice] = []
        page_num = 1

        while page_num <= self._max_pages:
            logger.info("Обрабатываю страницу %d", page_num)

            try:
                await page.wait_for_function(
                    "() => document.querySelectorAll('div.product[data-catentry-id]').length > 0",
                    timeout=5000,
                )
            except Exception:
                if await _detect_no_results():
                    logger.info("О'КЕЙ: товаров не найдено по '%s' (после ожидания)", query)
                    return []
                logger.warning("Страница %d: товары не загрузились", page_num)
                break

            products = await page.evaluate(
                """() => {
                    const mainContainer = document.querySelector(
                        '#content .product_listing_container, [data-widget="skuLine"]'
                    );
                    let cards;
                    if (mainContainer) {
                        cards = mainContainer.querySelectorAll('div.product[data-catentry-id]');
                    } else {
                        cards = document.querySelectorAll('div.product[data-catentry-id]');
                    }
                    const result = [];
                    const skippedRegions = [];
                    cards.forEach(card => {
                        const parentRegion = card.closest('[role="region"]');
                        const regionLabel = parentRegion
                            ? parentRegion.getAttribute('aria-label')
                            : '';

                        const skipLabels = [
                            'Похожие товары', 'С этим товаром покупают', 'Вы смотрели',
                            'Популярные товары', 'Рекомендуем', 'Специально для вас',
                            'Похожие', 'С этим покупают', 'Вы искали',
                        ];
                        if (regionLabel && skipLabels.some(l => regionLabel.includes(l))) {
                            skippedRegions.push(regionLabel);
                            return;
                        }

                        const inSidebar = card.closest(
                            'aside, .sidebar, .recommendations, .similar-products, .bought-together'
                        );
                        if (inSidebar) {
                            skippedRegions.push('sidebar/recommendations');
                            return;
                        }

                        const sku = card.getAttribute('data-catentry-id');
                        if (!sku) return;

                        const script = document.getElementById('productData_' + sku);
                        let name = '', price = 0, url = '', image = '';
                        if (script) {
                            try {
                                const text = script.textContent;
                                const match = text.match(/var product = ({.*?});/s);
                                if (match) {
                                    const prod = JSON.parse(match[1]);
                                    name = prod.name || '';
                                    price = prod.price || 0;
                                    url = prod.url || '';
                                }
                            } catch (e) {}
                        }

                        if (!name) {
                            name = card.querySelector('div.product-name a')
                                ?.textContent?.trim() || '';
                        }
                        if (!price) {
                            const priceEl = card.querySelector('span.price');
                            if (priceEl) {
                                price = parseFloat(
                                    priceEl.textContent
                                        .replace(',', '.')
                                        .replace(/[^0-9.]/g, '')
                                ) || 0;
                            }
                        }
                        if (!url) {
                            url = card.querySelector('div.product-name a, div.image a')
                                ?.getAttribute('href') || '';
                        }
                        const imgEl = card.querySelector('div.image img');
                        if (imgEl) {
                            image = imgEl.getAttribute('src')
                                || imgEl.getAttribute('data-src') || '';
                        }

                        const weightEl = card.querySelector('.product-weight');
                        const weight = weightEl
                            ? weightEl.textContent.replace(/\\s+/g, ' ').trim()
                            : '';
                        const fullName = weight ? name + ' ' + weight : name;

                        if (name && sku && price > 0) {
                            result.push({
                                sku: sku,
                                name: fullName,
                                price: price,
                                url: url ? 'https://www.okeydostavka.ru' + url : '',
                                image: image.startsWith('http')
                                    ? image
                                    : 'https://www.okeydostavka.ru' + image,
                                region: regionLabel || 'main',
                            });
                        }
                    });
                    return { products: result, skippedRegions: skippedRegions };
                }"""
            )

            products_list = products.get('products', []) if isinstance(products, dict) else []
            skipped_regions = products.get('skippedRegions', []) if isinstance(products, dict) else []
            if skipped_regions:
                logger.info(
                    "Страница %d: пропущены регионы: %s",
                    page_num,
                    list(set(skipped_regions)),
                )

            new_count = 0
            for prod in products_list:
                if prod["sku"] in seen_skus:
                    continue
                seen_skus.add(prod["sku"])
                new_count += 1

                all_parsed.append(
                    ParsedPrice(
                        external_sku=prod["sku"],
                        raw_name=prod["name"],
                        store_id="",
                        price=prod["price"],
                        search_query=query,
                        city=city,
                        currency="RUB",
                        is_promo=False,
                        source_url=prod["url"],
                        raw_attributes={"image_url": prod["image"]},
                    )
                )

            logger.info(
                "Страница %d: найдено %d товаров, новых %d",
                page_num,
                len(products_list),
                new_count,
            )

            if page_num > 1 and new_count == 0:
                logger.info("Страница %d: нет новых товаров, прерываем", page_num)
                break

            if page_num >= self._max_pages:
                logger.info("Достигнут лимит страниц (%d), прерываем", self._max_pages)
                break

            next_exists = await page.evaluate(
                """(nextPageNum) => {
                    const links = document.querySelectorAll(
                        'a[aria-label="Перейти к странице ' + nextPageNum + '"]'
                    );
                    for (const link of links) {
                        const parentRegion = link.closest('[role="region"]');
                        if (!parentRegion || (
                            parentRegion.getAttribute('aria-label') !== 'Похожие товары' &&
                            parentRegion.getAttribute('aria-label') !== 'С этим товаром покупают'
                        )) {
                            return true;
                        }
                    }
                    return false;
                }""",
                page_num + 1,
            )

            if not next_exists:
                logger.info("Следующей страницы нет, завершаем")
                break

            await page.evaluate(
                f"""(nextPageNum) => {{
                    const links = document.querySelectorAll(
                        'a[aria-label="Перейти к странице ' + nextPageNum + '"]'
                    );
                    for (const link of links) {{
                        const parentRegion = link.closest('[role="region"]');
                        if (!parentRegion || (
                            parentRegion.getAttribute('aria-label') !== 'Похожие товары' &&
                            parentRegion.getAttribute('aria-label') !== 'С этим товаром покупают'
                        )) {{
                            link.click();
                            return;
                        }}
                    }}
                }}""",
                page_num + 1,
            )

            try:
                await page.wait_for_function(
                    f"""(expectedPage) => {{
                        const urlHasPage = window.location.href.includes('pageNumber=' + expectedPage) ||
                                          window.location.href.includes('page=' + expectedPage);
                        const activeLink = document.querySelector('a[aria-label].current, a[aria-label].active');
                        const activePage = activeLink
                            ? parseInt(activeLink.getAttribute('aria-label').match(/\\d+/)?.[0] || '0')
                            : 0;
                        return urlHasPage || activePage === expectedPage;
                    }}""",
                    timeout=10000,
                    arg=page_num + 1,
                )
            except Exception:
                logger.warning(
                    "Пагинация: страница %d не загрузилась за 10с, прерываем",
                    page_num + 1,
                )
                break

            page_num += 1
            await asyncio.sleep(0.5)

        logger.info("OkeyHybrid search %r: total parsed %d items", query, len(all_parsed))
        return all_parsed

    async def parse_catalog(
        self, search_query: str, city: str = "", address: str = ""
    ) -> AsyncGenerator[dict, None]:
        items = await self._search_products(search_query, city)
        if not items:
            yield {"type": "no_results", "query": search_query}
            return
        for item in items:
            yield {"type": "product", "data": item}
        yield {"type": "search_complete", "saved": len(items), "query": search_query}