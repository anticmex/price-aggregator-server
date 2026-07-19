from __future__ import annotations

import asyncio
import json
import logging
from uuid import uuid4
from app.models.retail import Store
from sqlalchemy import select
from typing import AsyncGenerator, Optional
from urllib.parse import quote

from app.parsers.base import BaseParser, ParsedPrice
from app.parsers.captcha_detector import CaptchaDetector
from app.parsers.browser_manager import BrowserManager
from app.core.config import settings

logger = logging.getLogger(__name__)


class PerekrestokChromeParser(BaseParser):
    """
    Парсер для сети «Перекрёсток» (perekrestok.ru).
    Использует BrowserManager с фиксированным портом и постоянным профилем.
    """

    chain_name: str = "Перекрёсток"
    requests_per_second: float = 2.0

    base_url: str = "https://www.perekrestok.ru"
    search_url: str = "https://www.perekrestok.ru/cat/search"

    product_retries: int = 3
    product_retry_delay: float = 2.0

    def __init__(self, db_session, chain_id: int | None = None):
        super().__init__(db_session, chain_id)
        self.enable_store_parsing = settings.enable_store_parsing
        self.scroll_delay = 1.0
        self.max_scroll_attempts = 50
        self._address_set = False

        from pathlib import Path
        profile_dir = str(
            Path(__file__).resolve().parent.parent.parent
            / "chrome_profiles"
            / "perekrestok"
        )

        self._browser_mgr = BrowserManager(
            port=None,
            profile_dir=profile_dir,
            base_url=self.base_url,
            blocked_resources=["image", "stylesheet", "font", "media"],
            incognito=False,
        )

    # ── Вспомогательные методы ───────────────────────────────

    async def _scroll_to_load_all(self) -> None:
        """Прокручивает страницу до загрузки всех карточек товаров."""
        page = self._browser_mgr.page
        last_count = 0
        no_change_count = 0
        for _ in range(self.max_scroll_attempts):
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            await asyncio.sleep(self.scroll_delay)
            current_count = await page.evaluate(
                "document.querySelectorAll('.product-card').length"
            )
            logger.debug("Перекрёсток: загружено карточек — %d", current_count)
            if current_count == last_count:
                no_change_count += 1
                if no_change_count >= 3:
                    break
            else:
                no_change_count = 0
                last_count = current_count

    # ── Запуск / остановка браузера ───────────────────────────

    async def prepare_browser(self) -> None:
        """Запускает Chrome через BrowserManager."""
        logger.info("Перекрёсток: запускаю Chrome через BrowserManager...")
        await self._browser_mgr.start()
        page = self._browser_mgr.page
        await page.goto(self.base_url)
        logger.info("Перекрёсток: браузер готов")

    async def close(self) -> None:
        """Останавливает BrowserManager."""
        await self._browser_mgr.stop()
        logger.info("Перекрёсток: браузер остановлен")

    # ── Установка адреса доставки ─────────────────────────────

    async def set_delivery_address(self, address: str) -> None:
        """Устанавливает адрес доставки на сайте Перекрёстка."""
        page = self._browser_mgr.page
        if page is None:
            raise RuntimeError("Браузер не запущен")

        logger.info("Перекрёсток: устанавливаю адрес доставки: %s", address)
        print(f"Перекрёсток: устанавливаю адрес доставки: {address}")

        delivery_btn = page.locator("button.delivery-button.active-tab")
        if await delivery_btn.count() == 0:
            logger.warning("Кнопка выбора адреса не найдена")
            return
        await delivery_btn.click()
        logger.info("Клик по кнопке выбора адреса")

        address_input = page.locator('input[aria-label="Адрес"]')
        try:
            await address_input.wait_for(state="visible", timeout=5000)
        except Exception:
            logger.warning("Поле ввода адреса не появилось")
            return

        await address_input.click()
        await asyncio.sleep(0.3)
        await address_input.fill("")
        await address_input.type(address, delay=10)

        suggestion_selector = (
            '[role="option"], '
            ".react-autosuggest__suggestion, "
            ".suggestions-item, "
            '[data-testid="suggestion"]'
        )
        try:
            first_suggestion = page.locator(suggestion_selector).first
            await first_suggestion.wait_for(state="visible", timeout=3000)
            await first_suggestion.click()
            logger.info("Выбрана первая подсказка адреса")
        except Exception:
            logger.info("Подсказки не появились, нажимаю Enter")
            await address_input.press("Enter")

        submit_button = page.locator("button.delivery-status__submit")
        try:
            await submit_button.wait_for(state="visible", timeout=5000)
            await submit_button.click()
            logger.info("Нажата кнопка «Подтвердить»")
        except Exception:
            logger.warning("Кнопка подтверждения не найдена")

        await asyncio.sleep(2)
        self._address_set = True

    # ── Парсинг каталога (поиск) ──────────────────────────────

    async def parse_catalog(
        self, search_query: str, city: str = "", progress_callback=None
    ) -> AsyncGenerator[dict, None]:
        """Парсит поисковую выдачу Перекрёстка."""
        page = self._browser_mgr.page
        if page is None:
            raise RuntimeError("Браузер не запущен")

        logger.info("Перекрёсток: поиск '%s'", search_query)

        if not self._address_set:
            await page.goto(
                f"{self.search_url}?search={quote(search_query)}",
                wait_until="domcontentloaded",
            )
            await asyncio.sleep(3)
        else:
            search_input = page.locator('input[type="text"][placeholder*="название"]')
            if await search_input.count() == 0:
                search_input = page.locator('input[name="q"]')
            if await search_input.count() > 0:
                await search_input.fill(search_query)
                await search_input.press("Enter")
                await asyncio.sleep(2)
            else:
                logger.warning("Поле поиска не найдено, переход по URL")
                await page.goto(
                    f"{self.search_url}?search={quote(search_query)}",
                    wait_until="domcontentloaded",
                )
                await asyncio.sleep(3)

        html = await page.content()
        detection = CaptchaDetector.detect(
            html=html,
            status_code=200,
            headers={},
            expected_content_indicator="product-card",
        )
        if detection.captcha_detected:
            yield {
                "type": "captcha",
                "captcha_type": detection.captcha_type,
                "evidence": detection.evidence,
            }
            return

        await self._scroll_to_load_all()

        products = await page.evaluate(
            r"""(() => {
                const cards = document.querySelectorAll('.product-card');
                return JSON.stringify(Array.from(cards).map(card => {
                    const link = card.querySelector('a.product-card__link');
                    const href = link ? link.getAttribute('href') : '';
                    const img = card.querySelector('img.product-card__image');
                    const name = img ? (img.getAttribute('alt') || '').trim() : '';
                    const priceEl = card.querySelector('.price-new');
                    let price = null;
                    if (priceEl) {
                        const text = priceEl.textContent.trim().replace(/Цена/gi, '').replace(/\s/g, '').replace(',', '.');
                        price = parseFloat(text.replace(/[^0-9.]/g, ''));
                    }
                    const parts = href.split('-');
                    const productId = parts[parts.length - 1] || '';
                    const image = img ? img.src : '';
                    return {
                        url: 'https://www.perekrestok.ru' + href,
                        name: name,
                        price: price,
                        product_id: productId,
                        image_url: image,
                    };
                }));
            })()"""
        )
        items = json.loads(products) if products else []
        logger.info("Перекрёсток: извлечено %d товаров", len(items))

        seen_skus = set()
        for prod in items:
            if prod["product_id"] in seen_skus:
                continue
            seen_skus.add(prod["product_id"])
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

    # ── Парсинг магазинов (со страницы /shops) ───────────────

    async def parse_shops(self) -> int:
        """Парсит список магазинов Перекрёстка."""
        page = self._browser_mgr.page
        if page is None:
            raise RuntimeError("Браузер не запущен")

        logger.info("Перекрёсток: загружаю /shops...")
        await page.goto("https://www.perekrestok.ru/shops", wait_until="domcontentloaded")
        await asyncio.sleep(5)

        clicks = 0
        while True:
            try:
                more_btn = page.locator('button:has-text("оказать ещё")')
                if await more_btn.count() > 0:
                    await more_btn.click()
                    clicks += 1
                    await asyncio.sleep(1)
                else:
                    break
            except Exception as e:
                logger.warning("Ошибка клика: %s", e)
                break
        logger.info("Кликов: %d, извлекаю магазины...", clicks)

        shops_json = await page.evaluate(
            r"""JSON.stringify((() => {
                const items = document.querySelectorAll('.shop-list-item');
                return Array.from(items).map(item => {
                    const address = item.querySelector('.shop-list-item__address');
                    const schedule = item.querySelector('.shop-list-item__schedule');
                    const link = item.closest('a') || item.querySelector('a');
                    const href = link ? link.getAttribute('href') : '';
                    const shopId = href.match(/\/shop\/(\d+)/)?.[1] || '';
                    return {
                        address: address ? address.textContent.trim() : '',
                        schedule: schedule ? schedule.textContent.trim() : '',
                        shop_id: shopId,
                    };
                });
            })())"""
        )
        shops = json.loads(shops_json) if shops_json else []
        logger.info("Извлечено %d элементов", len(shops))

        saved = 0
        seen_addresses = set()
        for shop in shops:
            full_address = shop.get("address", "")
            if not full_address or full_address in seen_addresses:
                continue
            if "Москва" not in full_address and "москва" not in full_address.lower():
                continue
            seen_addresses.add(full_address)
            parts = full_address.split(",", 1)
            city = parts[0].strip()
            street_address = parts[1].strip() if len(parts) > 1 else full_address

            result = await self._db.execute(
                select(Store).where(
                    Store.chain_id == self._chain_id,
                    Store.address == street_address,
                )
            )
            existing = result.scalar_one_or_none()
            if existing:
                existing.is_active = True
                existing.district = shop.get("schedule", "")
            else:
                new_store = Store(
                    id=uuid4(),
                    chain_id=self._chain_id,
                    address=street_address,
                    city=city,
                    district=shop.get("schedule", ""),
                    latitude=0,
                    longitude=0,
                    is_active=True,
                )
                self._db.add(new_store)
            saved += 1

        await self._db.commit()
        logger.info("Сохранено %d магазинов (уникальных: %d)", saved, len(seen_addresses))
        return saved

    # ── Вспомогательный метод для магазинов ──────────────────

    async def _get_store_map(self) -> dict[str, str]:
        """Возвращает {address: store_id} для сети."""
        result = await self._db.execute(
            select(Store.address, Store.id).where(
                Store.chain_id == self._chain_id,
                Store.is_active == True,
            )
        )
        return {row[0]: str(row[1]) for row in result.fetchall()}