from __future__ import annotations

import asyncio
import json
import logging
from typing import AsyncGenerator, Optional
from urllib.parse import quote

from app.parsers.base import BaseParser, ParsedPrice
from app.parsers.captcha_detector import CaptchaDetector
from app.parsers.browser_manager import BrowserManager
from app.core.config import settings

logger = logging.getLogger(__name__)


class OkeyChromeParser(BaseParser):
    """Парсер для сети «О'КЕЙ» (okeydostavka.ru)."""

    chain_name: str = "О'КЕЙ"
    requests_per_second: float = 2.0

    base_url: str = "https://www.okeydostavka.ru/spb?storeId=10653&catalogId=10551"
    search_url: str = "https://www.okeydostavka.ru/spb/catalog/search"

    scroll_delay: float = 1.0
    max_scroll_attempts: int = 50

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
        self.enable_store_parsing = settings.enable_store_parsing

        from pathlib import Path
        profile_dir = str(
            Path(__file__).resolve().parent.parent.parent
            / "chrome_profiles"
            / "okey"
        )

        self._browser_mgr = BrowserManager(
            port=None,
            profile_dir=profile_dir,
            base_url=self.base_url,
            blocked_resources=["image", "media", "font"],
            incognito=False,
        )

    # ── Запуск / остановка браузера ───────────────────────────

    async def prepare_browser(self) -> None:
        logger.info("О'КЕЙ: запускаю Chrome через BrowserManager...")
        await self._browser_mgr.start()
        page = self._browser_mgr.page

        # --- Разогрев сессии: быстрый переход без ожидания полной загрузки ---
        await page.goto(self.base_url, wait_until="domcontentloaded", timeout=15000)
        logger.info("О'КЕЙ: DOM готов, разогреваем сессию...")

        # Симулируем человеческое поведение: скролл + клик по первой интерактивной зоне
        await page.evaluate("window.scrollTo(0, Math.random() * 300 + 100)")
        await asyncio.sleep(0.5)

        # Ищем любую кликабельную ссылку (меню, баннер, категория) — не search
        warmup_selectors = [
            'nav a',  # главное меню
            '[class*="banner"] a',  # баннеры
            '[class*="category"] a',  # категории
            'header a',  # хедер
            'a[href*="/catalog"]',  # ссылки в каталог
        ]

        clicked = False
        for selector in warmup_selectors:
            link = page.locator(selector).first
            try:
                if await link.is_visible(timeout=2000):
                    await link.click(timeout=3000)
                    logger.info("О'КЕЙ: разогрев — клик по %s", selector)
                    await asyncio.sleep(1)  # даём сайту «поверить»
                    clicked = True
                    break
            except Exception:
                continue

        if not clicked:
            logger.warning("О'КЕЙ: не удалось кликнуть для разогрева, продолжаем...")

        # Теперь основной переход — сайт должен быть «теплым»
        await page.goto(self.base_url, wait_until="domcontentloaded", timeout=10000)
        logger.info("О'КЕЙ: браузер готов")

    async def close(self) -> None:
        await self._browser_mgr.stop()
        logger.info("О'КЕЙ: браузер остановлен")

    # ── Подготовка города ─────────────────────────────────────

    async def prepare_for_city(self, address: str) -> None:
        city_raw = address.strip()
        if city_raw.lower().startswith("г "):
            city_raw = city_raw[2:]
        city = city_raw.split(",")[0].strip()

        base_url = self.CITY_URL_MAP.get(city)
        if base_url is None:
            logger.warning(
                "Город '%s' не найден в маппинге О'КЕЙ, берём Санкт-Петербург по умолчанию",
                city,
            )
            base_url = self.CITY_URL_MAP["Санкт-Петербург"]
        else:
            logger.info("О'КЕЙ: выбран город '%s', URL: %s", city, base_url)

        self.base_url = base_url

        # === ФИКС: проверяем, что процесс ЖИВ, а не просто существует ===
        process_alive = (
                self._browser_mgr.process is not None
                and self._browser_mgr.process.poll() is None
        )
        page_alive = (
                self._browser_mgr.page is not None
                and not self._browser_mgr.page.is_closed()
        )

        if not process_alive or not page_alive:
            if self._browser_mgr.process is not None:
                logger.info("О'КЕЙ: обнаружен мёртвый процесс Chrome, пересоздаём...")
                await self._browser_mgr.stop()
            await self.prepare_browser()
        else:
            # Браузер уже «теплый» — быстрый переход
            await self._browser_mgr.page.goto(base_url, wait_until="domcontentloaded", timeout=10000)

    async def set_delivery_address(self, address: str) -> None:
        pass

    # ── Парсинг каталога ──────────────────────────────────────

    async def parse_catalog(
            self, search_query: str, city: str = ""
    ) -> AsyncGenerator[dict, None]:
        page = self._browser_mgr.page
        if page is None:
            raise RuntimeError("Браузер не запущен")

        logger.info("О'КЕЙ: поиск '%s'", search_query)

        search_input = page.locator("#SimpleSearchForm_SearchTerm")
        await search_input.wait_for(state="visible", timeout=15000)
        await search_input.click()
        await search_input.fill("")
        await search_input.type(search_query, delay=50)
        await page.keyboard.press("Enter")
        await asyncio.sleep(2)

        # --- Проверка: товаров не найдено ---
        no_results_selectors = [
            'text="По вашему запросу ничего не найдено"',
            '.no-results',
            '[class*="noResults"]',
            '[class*="empty-result"]',
        ]
        for selector in no_results_selectors:
            if await page.locator(selector).count() > 0:
                if await page.locator(selector).first.is_visible():
                    logger.info("О'КЕЙ: товаров не найдено по запросу '%s'", search_query)
                    yield {"type": "no_results"}
                    return

        html = await page.content()
        detection = CaptchaDetector.detect(
            html=html,
            status_code=200,
            headers={},
            expected_content_indicator="product",
        )
        if detection.captcha_detected:
            yield {
                "type": "captcha",
                "captcha_type": detection.captcha_type,
                "evidence": detection.evidence,
            }
            return

        try:
            page_size_select = page.locator("table.pageSize")
            if await page_size_select.count() > 0:
                await page_size_select.click()
                option_72 = page.locator("td.dijitMenuItemLabel:has-text('72')")
                await option_72.wait_for(state="visible", timeout=5000)
                await option_72.click()
                await page.wait_for_load_state("networkidle", timeout=10000)
                logger.info("Количество товаров изменено на 72")
        except Exception as e:
            logger.warning("Не удалось изменить количество товаров: %s", e)

        seen_skus = set()

        is_single_product = await page.evaluate(
            "document.querySelector('h1.main_header') !== null"
        )
        if is_single_product:
            logger.info("Обнаружена страница одиночного товара")
            single = await page.evaluate(
                """() => {
                    const name = document.querySelector('h1.main_header').textContent.trim();
                    const skuMeta = document.querySelector('meta[itemprop="sku"]');
                    let sku = skuMeta ? skuMeta.getAttribute('content') : '';
                    if (!sku) {
                        const partInput = document.querySelector('[data-partnumber]');
                        if (partInput) sku = partInput.getAttribute('data-partnumber').replace('_parent', '');
                    }
                    const priceMeta = document.querySelector('meta[itemprop="price"]');
                    let price = 0;
                    if (priceMeta) {
                        price = parseFloat(priceMeta.getAttribute('content')) || 0;
                    } else {
                        const priceSpan = document.querySelector('span.price');
                        if (priceSpan) {
                            price = parseFloat(priceSpan.textContent.replace(',', '.').replace(/[^0-9.]/g, '')) || 0;
                        }
                    }
                    const img = document.querySelector('img.product_main_image');
                    const image = img ? img.src : '';
                    let weight = '';
                    document.querySelectorAll('ul.attributes li.attributes__item').forEach(item => {
                        if (item.querySelector('.attributes__name').textContent.includes('Вес (в кг)')) {
                            weight = item.querySelector('.attributes__value').textContent.trim() + ' кг';
                        }
                    });
                    const fullName = weight ? name + ' ' + weight : name;
                    return {sku, name: fullName, price, image, url: window.location.href};
                }"""
            )
            if single and single["sku"] and single["price"] > 0:
                yield {
                    "type": "product",
                    "data": ParsedPrice(
                        external_sku=single["sku"],
                        raw_name=single["name"],
                        store_id="",
                        price=single["price"],
                        search_query=search_query,
                        city=city,
                        currency="RUB",
                        is_promo=False,
                        source_url=single["url"],
                        raw_attributes={"image_url": single["image"]},
                    ),
                }
            return

        cards_count = await page.evaluate(
            """() => {
                const cards = document.querySelectorAll('div.product[data-catentry-id]');
                let count = 0;
                cards.forEach(card => {
                    const parentRegion = card.closest('[role="region"]');
                    if (!parentRegion || (parentRegion.getAttribute('aria-label') !== 'Похожие товары' &&
                        parentRegion.getAttribute('aria-label') !== 'С этим товаром покупают')) {
                        count++;
                    }
                });
                return count;
            }"""
        )

        if cards_count == 0:
            logger.warning("Товары не найдены")
            return

        page_num = 1
        while True:
            logger.info("Обрабатываю страницу %d", page_num)
            products = await page.evaluate(
                """() => {
                    const cards = document.querySelectorAll('div.product[data-catentry-id]');
                    const result = [];
                    cards.forEach(card => {
                        const parentRegion = card.closest('[role="region"]');
                        if (parentRegion && (parentRegion.getAttribute('aria-label') === 'Похожие товары' ||
                            parentRegion.getAttribute('aria-label') === 'С этим товаром покупают')) {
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
                            } catch (e) {
                            }
                        }
                        if (!name) name = card.querySelector('div.product-name a')?.textContent?.trim() || '';
                        if (!price) {
                            const priceEl = card.querySelector('span.price');
                            if (priceEl) price = parseFloat(priceEl.textContent.replace(',', '.').replace(/[^0-9.]/g, '')) || 0;
                        }
                        if (!url) url = card.querySelector('div.product-name a, div.image a')?.getAttribute('href') || '';
                        const imgEl = card.querySelector('div.image img');
                        if (imgEl) image = imgEl.getAttribute('src') || imgEl.getAttribute('data-src') || '';
                        const weightEl = card.querySelector('.product-weight');
                        const weight = weightEl ? weightEl.textContent.replace(/\\s+/g, ' ').trim() : '';
                        const fullName = weight ? name + ' ' + weight : name;
                        if (name && sku && price > 0) {
                            result.push({
                                sku: sku,
                                name: fullName,
                                price: price,
                                url: url ? 'https://www.okeydostavka.ru' + url : '',
                                image: image.startsWith('http') ? image : 'https://www.okeydostavka.ru' + image
                            });
                        }
                    });
                    return result;
                }"""
            )

            for prod in products:
                if prod["sku"] in seen_skus:
                    continue
                seen_skus.add(prod["sku"])
                yield {
                    "type": "product",
                    "data": ParsedPrice(
                        external_sku=prod["sku"],
                        raw_name=prod["name"],
                        store_id="",
                        price=prod["price"],
                        search_query=search_query,
                        city=city,
                        currency="RUB",
                        is_promo=False,
                        source_url=prod["url"],
                        raw_attributes={"image_url": prod["image"]},
                    ),
                }

            next_page_info = await page.evaluate(
                """() => {
                    const allLinks = document.querySelectorAll('a[aria-label^="Перейти к странице"]');
                    let maxPage = 1;
                    let currentNum = 1;
                    const activeLink = document.querySelector('a[aria-label].current, a[aria-label].active');
                    if (activeLink) {
                        const m = activeLink.getAttribute('aria-label').match(/\\d+/);
                        if (m) currentNum = parseInt(m[0]);
                    }
                    allLinks.forEach(link => {
                        const parentRegion = link.closest('[role="region"]');
                        if (parentRegion && (parentRegion.getAttribute('aria-label') === 'Похожие товары' ||
                            parentRegion.getAttribute('aria-label') === 'С этим товаром покупают')) {
                            return;
                        }
                        const m = link.getAttribute('aria-label').match(/\\d+/);
                        if (m) {
                            const num = parseInt(m[0]);
                            if (num > maxPage) maxPage = num;
                        }
                    });
                    return {nextExists: maxPage > currentNum, nextPageNum: currentNum + 1};
                }"""
            )

            if not next_page_info["nextExists"]:
                break

            await page.evaluate(
                f"""
                () => {{
                    const links = document.querySelectorAll('a[aria-label="Перейти к странице {next_page_info["nextPageNum"]}"]');
                    for (const link of links) {{
                        const parentRegion = link.closest('[role="region"]');
                        if (!parentRegion || (parentRegion.getAttribute('aria-label') !== 'Похожие товары' &&
                                              parentRegion.getAttribute('aria-label') !== 'С этим товаром покупают')) {{
                            link.click();
                            return;
                        }}
                    }}
                }}
            """
            )
            await page.wait_for_function(
                "document.querySelectorAll('div.product[data-catentry-id]').length > 0",
                timeout=10000,
            )
            page_num += 1
            await asyncio.sleep(2)