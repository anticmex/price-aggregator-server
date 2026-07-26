
"""
Гибридный парсер Ленты vFixed.
Адрес: полностью портировано из lenta_chrome.py (проверено, работает).
Парсинг: wait_for_selector (Playwright) + page.evaluate (1 RPC) для скорости.
"""
from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import AsyncGenerator

from playwright.async_api import Page
from app.parsers.base import BaseParser, ParsedPrice
from app.parsers.browser_manager import BrowserManager

logger = logging.getLogger(__name__)


class LentaHybridParser(BaseParser):
    chain_name: str = "Лента"
    requests_per_second: float = 1.5
    base_url: str = "https://lenta.com"

    def __init__(self, db_session, chain_id: int | None = None):
        super().__init__(db_session, chain_id)
        self._browser_mgr = BrowserManager(
            port=None,
            incognito=True,
            base_url=self.base_url,
            blocked_resources=[],
        )

    # ------------------------------------------------------------------
    # Предварительная проверка (используется orchestrator.py)
    # ------------------------------------------------------------------
    async def check_products_available(self, search_query: str) -> bool:
        page = await self._browser_mgr.start()
        from urllib.parse import quote
        encoded_query = quote(search_query)
        search_url = f"{self.base_url}/search/{encoded_query}"
        logger.info("Предварительный поиск: %s", search_url)
        await page.goto(search_url, wait_until="domcontentloaded")
        await asyncio.sleep(3)
        count = await page.locator('[automation-id="card-goods-in-grid"]').count()
        logger.info("Найдено %d карточек (проверка перед адресом)", count)
        return count > 0

    # ------------------------------------------------------------------
    # Адрес: полностью из lenta_chrome.py, без изменений
    # ------------------------------------------------------------------
    async def prepare(self, city: str, address: str | None = None) -> None:
        await self._prepare_delivery(city, address or "")

    async def _prepare_delivery(self, city: str, address: str) -> None:
        page = await self._browser_mgr.start()
        self._page = page

        if page.url in ("about:blank", "chrome://newtab/"):
            logger.info("Opening %s", self.base_url)
            await page.goto(self.base_url, wait_until="domcontentloaded")
            await asyncio.sleep(3)

        logger.info("Текущая страница: %s", page.url)

        max_attempts = 20
        delivery_opened = False

        def _active_modal():
            return page.locator('[role="dialog"]:visible, [class*="modal"]:visible, [class*="popup"]:visible').last

        for attempt in range(1, max_attempts + 1):
            modal = _active_modal()

            if await modal.locator('input[automation-id="input-flat"]').is_visible():
                logger.info("Окно доставки уже открыто")
                delivery_opened = True
                break

            switches = modal.locator('.switch-button') if await modal.count() > 0 else page.locator('.switch-button')
            count = await switches.count()
            logger.info("Попытка %d: найдено %d переключателей .switch-button", attempt, count)

            if count == 0:
                if attempt == max_attempts:
                    logger.error("Переключатели .switch-button не появились после %d попыток", max_attempts)
                await asyncio.sleep(1)
                continue

            delivery_btn = None
            for i in range(count):
                btn = switches.nth(i)
                if await btn.is_visible() and await btn.is_enabled():
                    text = await btn.inner_text()
                    logger.debug("Переключатель %d: '%s'", i, text)
                    if "Доставка" in text and "Самовывоз" not in text and "Магазины" not in text:
                        # Кликаем по родительской кнопке, а не по DIV .switch-button
                        parent_btn = btn.locator('xpath=ancestor::button[1]')
                        if await parent_btn.count() > 0:
                            delivery_btn = parent_btn
                        else:
                            delivery_btn = btn
                        break

            if delivery_btn is None:
                logger.warning("Попытка %d: кнопка «Доставка» не найдена", attempt)
                await asyncio.sleep(1)
                continue

            logger.info("Клик по кнопке «Доставка»")
            await delivery_btn.click(force=True, timeout=2000)

            try:
                modal = _active_modal()
                await modal.locator('input[automation-id="input-flat"]').wait_for(state='visible', timeout=3000)
                logger.info("Вкладка «Доставка» открыта")
                delivery_opened = True
                break
            except Exception:
                logger.warning("Попытка %d: поле квартиры не появилось", attempt)
                close_btn = page.locator(
                    '[class*="modal"] [class*="close"]:visible, button:has-text("Закрыть"):visible, [class*="popup"] [class*="close"]:visible'
                ).first
                if await close_btn.count() > 0:
                    await close_btn.click(force=True, timeout=1000)
                await asyncio.sleep(1)

        if not delivery_opened:
            await page.screenshot(path="lenta_startup_failed.png")
            raise RuntimeError("Кнопка «Доставка» не найдена")

        modal = _active_modal()

        city_selected = False
        for attempt in range(1, 4):
            modal = _active_modal()

            city_toggle = modal.locator(".list-toggle")
            if await city_toggle.count() == 0 or not await city_toggle.is_visible():
                city_toggle = modal.locator('text=Москва и МО').first
            if await city_toggle.count() == 0 or not await city_toggle.is_visible():
                logger.warning("Попытка %d: кнопка выбора города не найдена, ждём...", attempt)
                await asyncio.sleep(1)
                continue

            await city_toggle.click(force=True, timeout=2000)
            logger.info("Попытка %d: клик по кнопке выбора города", attempt)

            try:
                await modal.locator(".city-search__input").wait_for(timeout=3000)
            except Exception:
                logger.warning("Попытка %d: поле поиска города не появилось", attempt)
                await asyncio.sleep(1)
                continue

            try:
                await modal.locator(".city-search__input").fill(city)
                await modal.locator(".city-search__input").press("Enter")
                await page.wait_for_timeout(2000)

                city_option = modal.locator(
                    'lui-radio-button[automation-id="headerPopupElCity"] label.radio-label'
                ).first
                if await city_option.count() > 0:
                    await city_option.click(force=True, timeout=2000)
                    logger.info("Выбран город через label: %s", city)
                else:
                    city_option = modal.locator('lui-radio-button[automation-id="headerPopupElCity"]').first
                    await city_option.click(force=True, timeout=2000)
                    logger.info("Выбран город через radio-button: %s", city)

                try:
                    await modal.locator('button:has-text("Добавить адрес")').click(force=True, timeout=2000)
                    logger.info("Список городов закрыт")
                except Exception:
                    pass

                await page.wait_for_timeout(1000)

                modal = _active_modal()
                updated_toggle = modal.locator(".list-toggle")
                if await updated_toggle.count() == 0 or not await updated_toggle.is_visible():
                    updated_toggle = modal.locator('text=Москва и МО').first
                if await updated_toggle.count() > 0:
                    toggle_text = await updated_toggle.inner_text()
                    logger.info("Текст кнопки города после выбора: '%s'", toggle_text)
                    if city.lower() in toggle_text.lower():
                        logger.info("Город успешно изменён на %s", city)
                        city_selected = True
                        break
                    else:
                        logger.warning("Город не сменился: ожидался '%s', а кнопка показывает '%s'", city, toggle_text)
                else:
                    logger.warning("Не удалось найти кнопку города для проверки")
            except Exception as e:
                logger.warning("Ошибка при заполнении/выборе города: %s", e)

            await asyncio.sleep(1)

        if not city_selected:
            await page.screenshot(path="lenta_city_selection_failed.png")
            raise RuntimeError("Не удалось выбрать город после 3 попыток")

        modal = _active_modal()
        try:
            await modal.locator('input.autocomplete-input').wait_for(state='visible', timeout=5000)
            logger.info("Поле ввода адреса видимо")
        except Exception:
            raise RuntimeError("Поле ввода адреса не появилось после выбора города")

        import re as _re
        street_address = _re.sub(rf'\s*г\.?\s*{_re.escape(city)}\s*,?\s*', '', address, flags=_re.IGNORECASE).strip()
        if not street_address:
            street_address = address.strip()

        address_saved = False
        for attempt in range(1, 4):
            modal = _active_modal()
            addr_input = modal.locator('input.autocomplete-input')
            if not await addr_input.is_visible():
                try:
                    await addr_input.wait_for(state='visible', timeout=3000)
                except Exception:
                    logger.info("Поле ввода адреса не появилось, считаем, что адрес уже сохранён")
                    address_saved = True
                    break

            await addr_input.evaluate(
                """(el, value) => {
                    const nativeInputValueSetter = Object.getOwnPropertyDescriptor(
                        window.HTMLInputElement.prototype, 'value').set;
                    nativeInputValueSetter.call(el, value);
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                    el.dispatchEvent(new Event('blur'));
                }""",
                street_address
            )
            logger.info("Попытка %d: адрес вставлен через JavaScript", attempt)

            await page.wait_for_timeout(500)
            await addr_input.press('Tab')
            logger.info("Tab нажат на поле адреса")

            await page.wait_for_timeout(500)
            flat_input = modal.locator('input[automation-id="input-flat"]')
            if await flat_input.count() == 0:
                raise RuntimeError("Поле квартиры не найдено")
            await flat_input.fill("1")
            logger.info("Квартира заполнена")

            await page.wait_for_timeout(500)
            deliver_btn = modal.locator('button:has-text("Доставить сюда")')
            if await deliver_btn.count() == 0:
                raise RuntimeError("Кнопка 'Доставить сюда' не найдена")
            try:
                await deliver_btn.wait_for(state='visible', timeout=5000)
                await deliver_btn.click(force=True, timeout=3000)
                logger.info("Кнопка 'Доставить сюда' нажата")
            except Exception as e:
                raise RuntimeError(f"Не удалось нажать 'Доставить сюда': {e}") from e

            await page.wait_for_timeout(1000)
            continue_btn = modal.locator('button:has-text("Продолжить")')
            if await continue_btn.count() > 0:
                try:
                    await continue_btn.wait_for(state='visible', timeout=5000)
                    await continue_btn.click(force=True, timeout=3000)
                    logger.info("Кнопка 'Продолжить' нажата")
                except Exception as e:
                    logger.warning("Не удалось нажать 'Продолжить': %s", e)
            else:
                logger.info("Кнопка 'Продолжить' не требуется")

            try:
                await modal.locator('input.autocomplete-input').wait_for(state='hidden', timeout=5000)
                logger.info("Модальное окно доставки закрыто")
                address_saved = True
                break
            except Exception:
                if await modal.locator('input.autocomplete-input').count() == 0:
                    logger.info("Модальное окно доставки закрыто (поле удалено из DOM)")
                    address_saved = True
                    break
                logger.warning("Попытка %d: модальное окно не закрылось", attempt)
                await asyncio.sleep(1)

        if not address_saved:
            await page.screenshot(path="lenta_address_save_failed.png")
            raise RuntimeError("Не удалось сохранить адрес")

        logger.info("Все шаги доставки завершены")

    # ------------------------------------------------------------------
    # Парсинг: wait_for_selector + page.evaluate (гибрид)
    # ------------------------------------------------------------------
    async def parse_catalog(self, search_query: str, city: str = "", address: str = "") -> AsyncGenerator[dict, None]:
        page = await self._browser_mgr.start()
        self._page = page

        from urllib.parse import quote
        encoded_query = quote(search_query)
        search_url = f"https://lenta.com/search/{encoded_query}"
        logger.info("Переходим на поисковый URL: %s", search_url)
        await page.goto(search_url, wait_until="domcontentloaded")
        logger.info("Текущий URL после перехода в каталог: %s", page.url)

        all_products: list[dict] = []
        seen_skus: set[str] = set()
        parsed_count = 0

        while True:
            # 1. Ждём рендер карточек (как в lenta_chrome.py)
            try:
                await page.wait_for_selector('[automation-id="card-goods-in-grid"]', timeout=10000)
                await asyncio.sleep(5)
            except Exception:
                logger.warning("Карточки товаров не появились")
                break

            # 2. Забираем данные одним evaluate (оптимизация скорости)
            products_js = await page.evaluate("""() => {
                const cards = document.querySelectorAll('[automation-id="card-goods-in-grid"]');
                const results = [];
                cards.forEach(card => {
                    const nameEl = card.querySelector('[automation-id="product-names"]');
                    const fullText = card.innerText || '';
                    const priceMatch = fullText.match(/(\d{2,3}[\s\xa0]*[.,]\d{2})\s*₽/);
                    const priceText = priceMatch ? priceMatch[1] : '';
                    const imgEl = card.querySelector('img');
                    const linkEl = card.querySelector('a[automation-id="productCard"]');
                    results.push({
                        rawName: nameEl ? nameEl.innerText.trim() : '',
                        priceText: priceText,
                        imageUrl: imgEl ? imgEl.getAttribute('src') || '' : '',
                        productUrl: linkEl ? linkEl.getAttribute('href') || '' : '',
                    });
                });
                return results;
            }""")

            if not products_js:
                break

            # 3. Дедупликация по SKU (новые карточки могут дублировать старые после show_more)
            new_items = 0
            for item in products_js:
                product_url = item.get("productUrl", "")
                sku = product_url.rstrip("/").split("/")[-1] if product_url else f"lenta-{len(seen_skus)}"
                if sku in seen_skus:
                    continue
                seen_skus.add(sku)
                all_products.append(item)
                new_items += 1

            logger.info("Страница: %d новых карточек (всего уникальных: %d)", new_items, len(all_products))

            # 4. Показать ещё
            show_more = page.locator('button:has-text("Показать еще"), button[automation-id="showMore"]')
            if await show_more.count() > 0 and await show_more.is_visible():
                prev_count = len(seen_skus)
                await show_more.click()
                loaded = False
                for _ in range(10):
                    await page.wait_for_timeout(500)
                    # Проверяем, что evaluate вернёт больше уникальных SKU
                    check_js = await page.evaluate("""() => {
                        const cards = document.querySelectorAll('[automation-id="card-goods-in-grid"]');
                        const skus = [];
                        cards.forEach(card => {
                            const linkEl = card.querySelector('a[automation-id="productCard"]');
                            const href = linkEl ? linkEl.getAttribute('href') || '' : '';
                            const sku = href.replace(/\/$/, '').split('/').filter(Boolean).pop();
                            if (sku) skus.push(sku);
                        });
                        return skus;
                    }""")
                    unique_new = len(set(check_js) - seen_skus)
                    if unique_new > 0:
                        loaded = True
                        break
                if not loaded:
                    logger.warning("Лента: новые карточки не загрузились")
                    break
            else:
                break

        # 5. Yield результатов
        for item in all_products:
            if not item.get("rawName"):
                continue
            try:
                price_text = item["priceText"].split("\n")[0].replace("\xa0", " ").replace("₽", "").replace(",", ".")
                import re as _re
                m = _re.search(r'[\d\s]+[.,]?\d*', price_text)
                price = float(m.group().replace(" ", "").replace("\u202f", "")) if m else 0.0
            except (ValueError, AttributeError):
                continue

            if price <= 0:
                continue

            product_url = item.get("productUrl", "")
            sku = product_url.rstrip("/").split("/")[-1] if product_url else f"lenta-{parsed_count}"

            parsed = ParsedPrice(
                external_sku=sku,
                raw_name=item["rawName"].strip(),
                store_id=None,
                price=price,
                search_query=search_query,
                city=city,
                source_url=product_url,
                raw_attributes={"source": "dom_evaluate","image_url": item.get("imageUrl", "")} if item.get("imageUrl") else {},
            )
            parsed_count += 1
            yield {"type": "product", "data": parsed}

        yield {
            "type": "search_complete",
            "saved": parsed_count,
            "query": search_query,
        }

    async def close(self):
        await self._browser_mgr.stop()