"""
Парсер для сети «Ашан» (auchan.ru).
Использует BrowserManager с динамическим портом и постоянным профилем.
"""
from __future__ import annotations

import asyncio
import json
import logging
from urllib.parse import quote
from typing import AsyncGenerator, Optional

from app.parsers.exceptions import DeliveryNotAvailableError
from app.parsers.base import BaseParser, ParsedPrice
from app.parsers.captcha_detector import CaptchaDetector
from app.parsers.browser_manager import BrowserManager
from app.core.config import settings

logger = logging.getLogger(__name__)


class AuchanChromeParser(BaseParser):
    chain_name: str = "Ашан"
    requests_per_second: float = 2.0

    base_url: str = "https://www.auchan.ru"
    search_url: str = "https://www.auchan.ru/search/"

    scroll_delay: float = 1.0
    max_scroll_attempts: int = 50

    def __init__(self, db_session, chain_id: int | None = None):
        super().__init__(db_session, chain_id)
        self.enable_store_parsing = settings.enable_store_parsing

        from pathlib import Path
        profile_dir = str(
            Path(__file__).resolve().parent.parent.parent
            / "chrome_profiles"
            / "auchan"
        )

        self._browser_mgr = BrowserManager(
            port=None,
            profile_dir=profile_dir,
            base_url=self.base_url,
            blocked_resources=["image", "media", "font"],
            incognito=False,
        )

    # ── Запуск / остановка браузера ────────────────────────────

    async def prepare_browser(self) -> None:
        await self._browser_mgr.start()
        page = self._browser_mgr.page
        await page.goto(self.base_url, wait_until="domcontentloaded")
        await asyncio.sleep(2)
        logger.info("Ашан: браузер готов")

    async def close(self) -> None:
        await self._browser_mgr.stop()
        logger.info("Ашан: браузер остановлен")

    # ── Установка адреса доставки ─────────────────────────────

    async def set_delivery_address(self, address: str) -> None:
        page = self._browser_mgr.page
        if page is None:
            raise RuntimeError("Браузер не запущен")

        logger.info("Ашан: устанавливаю адрес доставки: %s", address)

        address_input = page.locator(
            'input[placeholder*="адрес"], input[name="address"], '
            '[data-test-id="address-input"], #gtm-deliveryPopup-search'
        ).first

        if not await address_input.is_visible():
            region_btn = None
            selectors = [
                'button[data-test-id="region-button"]',
                '[class*="RegionButton"]',
                'header button:has-text("Санкт-Петербург")',
                'header button:has-text("Москва")',
                'button:has-text("Выберите город")',
                'button:has-text("Регион")',
                '[data-test-id="header-region"]',
                '#currentRegionName',
            ]
            for sel in selectors:
                btn = page.locator(sel).first
                if await btn.count() > 0 and await btn.is_visible():
                    region_btn = btn
                    break

            if region_btn is None:
                location_icon = page.locator(
                    'svg[class*="location"], [class*="geo-icon"], button:has(svg)'
                ).first
                if await location_icon.count() > 0 and await location_icon.is_visible():
                    region_btn = location_icon

            if region_btn is None:
                raise DeliveryNotAvailableError("Кнопка выбора региона не найдена")

            await region_btn.click()

            try:
                await page.wait_for_selector(
                    '[role="dialog"], [class*="modal"], [class*="Modal"], '
                    '[data-test-id*="delivery"], [data-test-id*="region"]',
                    state="visible",
                    timeout=5000,
                )
            except Exception:
                pass

            delivery_tab = page.locator(
                'button:has-text("Доставка"), [role="tab"]:has-text("Доставка"), '
                '[data-test-id*="delivery-tab"], [data-test-id="tabs-tab-undefined-1"]'
            ).first
            if await delivery_tab.count() > 0 and await delivery_tab.is_visible():
                is_selected = await delivery_tab.get_attribute("aria-selected")
                if is_selected != "true":
                    await delivery_tab.click()
                    await asyncio.sleep(0.5)

            try:
                await address_input.wait_for(state="visible", timeout=10000)
            except Exception:
                raise DeliveryNotAvailableError("Поле ввода адреса не появилось")

        await address_input.click()
        await address_input.fill("")
        await address_input.type(address, delay=10)

        suggestion_selector = (
            '[role="option"], '
            ".react-autosuggest__suggestion, "
            ".suggestions-item, "
            '[data-testid="suggestion"], '
            '[class*="suggestion"]'
        )
        try:
            first_suggestion = page.locator(suggestion_selector).first
            await first_suggestion.wait_for(state="visible", timeout=3000)
            await first_suggestion.click()
        except Exception:
            await address_input.press("Enter")

        save_btn = page.locator(
            '#gtm-deliveryPopup-select-shop-button, '
            'button:has-text("Сохранить"), '
            'button:has-text("Подтвердить"), '
            '[data-test-id="save-address"]'
        ).first
        try:
            await save_btn.wait_for(state="visible", timeout=5000)
            await page.wait_for_function(
                """
                () => {
                    const btn = document.querySelector('#gtm-deliveryPopup-select-shop-button') ||
                               document.querySelector('[data-test-id="save-address"]');
                    return btn && !btn.disabled;
                }
                """,
                timeout=10000,
            )
        except Exception:
            raise DeliveryNotAvailableError(
                "Кнопка сохранения адреса не стала активной — доставка недоступна"
            )

        await save_btn.click()
        logger.info("Ашан: адрес сохранён")

    # ── Парсинг каталога ──────────────────────────────────────

    async def parse_catalog(
        self, search_query: str, city: str = "", progress_callback=None
    ) -> AsyncGenerator[dict, None]:
        page = self._browser_mgr.page
        if page is None:
            raise RuntimeError("Браузер не запущен")

        logger.info("Ашан: поиск '%s'", search_query)

        await page.goto(
            f"{self.search_url}?query={quote(search_query)}",
            wait_until="domcontentloaded",
        )

        try:
            await page.wait_for_selector(
                ".styles_productCard__xH9l_", timeout=10000
            )
        except Exception:
            logger.warning("Карточки товаров не появились")
            html = await page.content()
            detection = CaptchaDetector.detect(
                html=html,
                status_code=200,
                headers={},
                expected_content_indicator="productCard",
            )
            if detection.captcha_detected:
                yield {
                    "type": "captcha",
                    "captcha_type": detection.captcha_type,
                    "evidence": detection.evidence,
                }
                return
            return

        last_count = 0
        no_change_count = 0
        for _ in range(self.max_scroll_attempts):
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            await asyncio.sleep(self.scroll_delay)
            current_count = await page.evaluate(
                "document.querySelectorAll('.styles_productCard__xH9l_').length"
            )
            if current_count == last_count:
                no_change_count += 1
                if no_change_count >= 3:
                    break
            else:
                no_change_count = 0
                last_count = current_count

        products = await page.evaluate(
            r"""(() => {
                const cards = document.querySelectorAll('.styles_productCard__xH9l_');
                return JSON.stringify(Array.from(cards).map(card => {
                    const linkEl = card.querySelector('a.styles_productCardContentPanel_link__IxOHB');
                    const href = linkEl ? linkEl.getAttribute('href') : '';
                    const nameEl = card.querySelector('p.styles_productCardContentPanel_name__gtZfG');
                    const name = nameEl ? nameEl.textContent.trim() : '';
                    const priceEl = card.querySelector('div.styles_price__U1y_f');
                    let price = null;
                    if (priceEl) {
                        const text = priceEl.textContent.replace(/[^\d,.]/g, '').replace(',', '.');
                        price = parseFloat(text);
                    }
                    const imgEl = card.querySelector('img.styles_picture_img__pdxYA');
                    const imageSrc = imgEl ? (imgEl.getAttribute('src') || '') : '';
                    const parts = href.replace(/\/+$/, '').split('/');
                    const sku = parts[parts.length - 1] || '';
                    return {
                        url: 'https://www.auchan.ru' + href,
                        name: name,
                        price: price,
                        product_id: sku,
                        image_url: imageSrc.startsWith('/') ? 'https://www.auchan.ru' + imageSrc : imageSrc,
                    };
                }));
            })()"""
        )
        items = json.loads(products) if products else []
        logger.info("Ашан: извлечено %d товаров", len(items))

        for prod in items:
            yield {
                "type": "product",
                "data": ParsedPrice(
                    external_sku=prod["product_id"],
                    raw_name=prod["name"],
                    store_id="",
                    price=prod["price"],
                    search_query=search_query,
                    city=city,
                    currency="RUB",
                    is_promo=False,
                    source_url=prod["url"],
                    raw_attributes={"image_url": prod.get("image_url", "")},
                ),
                "_shop_address": "",
                "_shop_schedule": "",
            }