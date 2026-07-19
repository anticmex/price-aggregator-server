from __future__ import annotations

import asyncio
import logging
import re
from typing import AsyncGenerator
from urllib.parse import quote

from playwright.async_api import Page

from app.parsers.base import BaseParser, ParsedPrice
from app.parsers.browser_manager import BrowserManager
from app.parsers.exceptions import ParserError

logger = logging.getLogger(__name__)


class VkusvillChromeParser(BaseParser):
    """Парсер для сети «ВкусВилл» (vkusvill.ru)."""

    chain_name: str = "ВкусВилл"
    requests_per_second: float = 1.5
    base_url: str = "https://vkusvill.ru"

    def __init__(self, db_session, chain_id: int | None = None):
        super().__init__(db_session, chain_id)
        self._browser_mgr = BrowserManager(
            port=None,
            incognito=True,
            base_url=self.base_url,
            blocked_resources=["image", "media", "font"],
        )

    # -----------------------------------------------------------------
    # Хелперы
    # -----------------------------------------------------------------

    @staticmethod
    async def _active_modal(page: Page):
        candidates = [
            '.VV_RWayModal',
            '.VV23_RWayModal',
            '.VV_Modal.VV_RWayModal',
            '[class*="RWayModal"]',
        ]
        for selector in candidates:
            locators = await page.locator(selector).all()
            for loc in reversed(locators):
                try:
                    if await loc.is_visible(timeout=500):
                        return loc
                except Exception:
                    continue

        all_modals = await page.locator('.VV_Modal').all()
        for loc in reversed(all_modals):
            try:
                if await loc.is_visible(timeout=500):
                    has_address = await loc.locator(
                        '.js-my-addresses-add-new-button, .VV23_RWayModal_Main__AddAddressBtn'
                    ).count() > 0
                    if has_address:
                        return loc
            except Exception:
                continue
        return page.locator('body')

    async def _diagnose_button_state(self, page: Page) -> dict:
        """Диагностика: что вообще есть на странице с кнопками 'Выбрать'."""
        try:
            result = await page.evaluate("""() => {
                const allButtons = document.querySelectorAll('button');
                const chooseButtons = [];

                for (const btn of allButtons) {
                    const text = btn.innerText.trim();
                    if (text === 'Выбрать') {
                        const rect = btn.getBoundingClientRect();
                        chooseButtons.push({
                            className: btn.className,
                            disabled: btn.disabled,
                            hasDisabledClass: btn.classList.contains('_disabled'),
                            visible: rect.width > 0 && rect.height > 0,
                            display: window.getComputedStyle(btn).display,
                            visibility: window.getComputedStyle(btn).visibility,
                            opacity: window.getComputedStyle(btn).opacity,
                            pointerEvents: window.getComputedStyle(btn).pointerEvents,
                            parentModal: btn.closest('.VV_Modal, .VV_RWayModal, .VV23_RWayModal')?.className || 'no-parent',
                            x: rect.x,
                            y: rect.y,
                            width: rect.width,
                            height: rect.height
                        });
                    }
                }

                // Также ищем по селектору .VV_Button._block
                const blockButtons = document.querySelectorAll('button.VV_Button._block');

                return {
                    totalChooseButtons: chooseButtons.length,
                    chooseButtons: chooseButtons,
                    totalBlockButtons: blockButtons.length,
                    blockButtonClasses: Array.from(blockButtons).map(b => b.className)
                };
            }""")
            return result
        except Exception as exc:
            logger.error("ВкусВилл: диагностика кнопки упала: %s", exc)
            return {"error": str(exc)}

    async def _is_button_enabled(self, page: Page) -> tuple[bool, object]:
        """Ищем видимую кнопку 'Выбрать' на всей странице по тексту."""
        # Playwright locator: все кнопки с текстом "Выбрать"
        candidates = page.locator('button:has-text("Выбрать")')
        count = await candidates.count()

        for i in range(min(count, 5)):  # проверяем первые 5 совпадений
            btn = candidates.nth(i)
            try:
                visible = await btn.is_visible(timeout=200)
                if not visible:
                    continue

                has_disabled = await btn.evaluate(
                    "el => el.classList.contains('_disabled')",
                    timeout=200
                )
                logger.info(
                    "ВкусВилл: кнопка 'Выбрать' #%d/%d: visible=%s, _disabled=%s",
                    i, count, visible, has_disabled
                )
                return not has_disabled, btn
            except Exception as exc:
                logger.debug("ВкусВилл: кнопка #%d не подошла: %s", i, exc)
                continue

        # Fallback: JS-поиск видимой кнопки с текстом "Выбрать"
        try:
            btn_handle = await page.evaluate_handle("""() => {
                const buttons = document.querySelectorAll('button');
                for (const b of buttons) {
                    if (b.innerText.trim() === 'Выбрать') {
                        const rect = b.getBoundingClientRect();
                        const style = window.getComputedStyle(b);
                        if (rect.width > 0 && rect.height > 0
                            && style.display !== 'none'
                            && style.visibility !== 'hidden') {
                            return b;
                        }
                    }
                }
                return null;
            }""")

            is_null = await btn_handle.evaluate("el => el === null")
            if not is_null:
                has_disabled = await btn_handle.evaluate(
                    "el => el.classList.contains('_disabled')"
                )
                logger.info(
                    "ВкусВилл: кнопка 'Выбрать' найдена через JS, _disabled=%s",
                    has_disabled
                )
                return not has_disabled, btn_handle
        except Exception as exc:
            logger.debug("ВкусВилл: JS-поиск не сработал: %s", exc)

        logger.warning(
            "ВкусВилл: ни одна видимая кнопка 'Выбрать' не найдена (всего %d)",
            count
        )
        return False, None

    async def _is_modal_closed(self, page: Page) -> bool:
        try:
            modals = await page.locator('.VV_RWayModal, .VV23_RWayModal, [class*="RWayModal"]').all()
            for m in modals:
                if await m.is_visible(timeout=200):
                    return False
            return True
        except Exception:
            return True

    # -----------------------------------------------------------------
    # Polling: клик по кнопке «Выбрать» с post-condition verification
    # -----------------------------------------------------------------

    async def _click_choose_with_verification(self, page: Page, max_wait_cycles: int = 50) -> bool:
        """Polling: ждём активации кнопки 'Выбрать' → кликаем с верификацией → polling слота времени → ждём загрузки."""
        logger.info("ВкусВилл: начинаем polling кнопки 'Выбрать'...")

        for cycle in range(max_wait_cycles):
            is_enabled, btn = await self._is_button_enabled(page)

            if is_enabled and btn:
                logger.info("ВкусВилл: кнопка активна на цикле %d", cycle)

                # Кликаем и верифицируем: кнопка должна исчезнуть/стать disabled
                click_ok = await self._click_choose_with_retry(page, btn)
                if not click_ok:
                    logger.warning("ВкусВилл: кнопка 'Выбрать' не реагирует на клик")
                    return False

                # Polling: ждём появления слота времени доставки
                time_selected = await self._poll_and_select_delivery_time_slot(page)
                if not time_selected:
                    logger.warning("ВкусВилл: слот времени не появился за 2 сек — клик 'Выбрать' не сработал")
                    return False

                logger.info("ВкусВилл: слот времени доставки выбран")

                # Ждём завершения загрузки страницы
                loaded = await self._wait_for_page_load_after_time_selection(page)
                if loaded:
                    logger.info("ВкусВилл: страница загружена после выбора времени")
                    return True

                logger.warning("ВкусВилл: страница не стабилизировалась после выбора времени")
                return False

            await asyncio.sleep(0.15)

        logger.warning("ВкусВилл: кнопка не активировалась за %d циклов", max_wait_cycles)
        return False

    async def _click_choose_with_retry(self, page: Page, btn, max_duration: float = 4.0, interval: float = 2) -> bool:
        """Кликаем 'Выбрать' и проверяем, что кнопка реагирует (исчезает/становится disabled)."""
        deadline = asyncio.get_event_loop().time() + max_duration
        attempt = 0

        while asyncio.get_event_loop().time() < deadline:
            attempt += 1
            try:
                # Пробуем JS-клик — надёжнее force=True для disabled-like кнопок
                await btn.evaluate("el => el.click()")
                logger.info("ВкусВилл: клик 'Выбрать' #%d через JS", attempt)
            except Exception:
                try:
                    await btn.click(force=True, timeout=1000)
                    logger.info("ВкусВилл: клик 'Выбрать' #%d через Playwright force", attempt)
                except Exception as exc:
                    logger.warning("ВкусВилл: клик 'Выбрать' #%d не удался: %s", attempt, exc)
                    return False

            await asyncio.sleep(interval)

            # Проверяем: кнопка всё ещё видима и активна?
            is_enabled, _ = await self._is_button_enabled(page)
            if not is_enabled:
                logger.info("ВкусВилл: кнопка 'Выбрать' перестала быть активной после клика #%d", attempt)
                return True

            logger.info("ВкусВилл: кнопка 'Выбрать' всё ещё активна после клика #%d, повторяем...", attempt)

        logger.warning("ВкусВилл: кнопка 'Выбрать' осталась активной после %d кликов", attempt)
        return False

    async def _poll_and_select_delivery_time_slot(self, page: Page, poll_duration: float = 2.0, poll_interval: float = 0.2) -> bool:
        """Опрашиваем появление слота времени доставки и кликаем по нему.

        После клика 'Выбрать' сайт открывает модал выбора времени. Не ждём исчезновения
        кнопки — она может оставаться в DOM. Сразу ищем слот времени.
        """
        deadline = asyncio.get_event_loop().time() + poll_duration

        while asyncio.get_event_loop().time() < deadline:
            # Ищем слот времени доставки
            slot_selectors = [
                'text=/Ближайшие/',
                '.VV_Radio__Title:has-text("Ближайшие")',
                '.VV23_RWayModal_Services__SlotItem',
                '.VV_Radio._separ._circleRight',
            ]

            for selector in slot_selectors:
                slot = page.locator(selector).first
                try:
                    if await slot.is_visible(timeout=500):
                        await slot.click(force=True, timeout=2000)
                        logger.info("ВкусВилл: клик по слоту времени (selector=%s)", selector)
                        await asyncio.sleep(0.3)
                        return True
                except Exception:
                    continue

            await asyncio.sleep(poll_interval)

        logger.warning("ВкусВилл: слот времени доставки не появился за %.1f сек", poll_duration)
        return False

    async def _wait_for_page_load_after_time_selection(self, page: Page, timeout_ms: int = 15000) -> bool:
        """Ждём завершения загрузки после выбора времени: модал исчез + страница стабилизировалась."""
        deadline = asyncio.get_event_loop().time() + timeout_ms / 1000

        while asyncio.get_event_loop().time() < deadline:
            # 1. Проверяем, что модал закрылся
            modal_closed = await self._is_modal_closed(page)

            # 2. Проверяем, что нет активного спиннера/загрузки
            has_spinner = await page.locator('.VV_Loading, .VV_Spinner, [class*="Loading"]').count() > 0
            try:
                spinner_visible = has_spinner and await page.locator('.VV_Loading, .VV_Spinner').first.is_visible(timeout=200)
            except Exception:
                spinner_visible = False

            # 3. Проверяем, что основной контент доступен (хедер с адресом или карточки)
            has_content = await page.locator('.HeaderATDToggler, .ProductCard').count() > 0
            try:
                content_visible = has_content and await page.locator('.HeaderATDToggler, .ProductCard').first.is_visible(timeout=200)
            except Exception:
                content_visible = False

            if modal_closed and not spinner_visible and content_visible:
                return True

            await asyncio.sleep(0.3)

        # Deadline — проверим финальное состояние
        return await self._is_modal_closed(page)

    # -----------------------------------------------------------------
    # Шаг выбора адреса: suggestion + кнопка «Выбрать» с retry шага
    # -----------------------------------------------------------------

    async def _select_address_and_click_choose(self, page: Page, max_step_retries: int = 3) -> bool:
        for attempt in range(1, max_step_retries + 1):
            logger.info("ВкусВилл: шаг выбора адреса, попытка %d/%d", attempt, max_step_retries)

            modal = await self._active_modal(page)

            # Диагностика перед выбором suggestion
            suggestion_count = await modal.locator('li.js-suggest').count()
            logger.info("ВкусВилл: найдено %d suggestion(s)", suggestion_count)

            suggestion = modal.locator('li.js-suggest').first
            try:
                await suggestion.wait_for(state='visible', timeout=3000)
                await suggestion.click(force=True, timeout=2000)
                logger.info("ВкусВилл: suggestion выбран (попытка %d)", attempt)
            except Exception:
                logger.warning("ВкусВилл: suggestion не найден на попытке %d", attempt)
                continue

            if await self._click_choose_with_verification(page):
                return True

            logger.warning("ВкусВилл: шаг не удался, retry через 1 сек...")
            await asyncio.sleep(1)

        return False

    # -----------------------------------------------------------------
    # Одна попытка ввода адреса
    # -----------------------------------------------------------------

    async def _prepare_delivery_attempt(self, page: Page, city: str, address: str) -> bool:
        full_address = f"{city}, {address}"
        logger.info("ВкусВилл: попытка ввода адреса: %s", full_address)

        header_btn = page.locator('button.js-delivery__shopselect--form-show').first
        try:
            await header_btn.wait_for(state='visible', timeout=5000)
            await header_btn.click(force=True, timeout=3000)
            logger.info("ВкусВилл: открыт диалог адреса")
        except Exception as exc:
            logger.warning("ВкусВилл: не удалось открыть диалог: %s", exc)
            return False

        await asyncio.sleep(1.5)
        modal = await self._active_modal(page)

        delivery_tab = modal.locator(
            'button.VV_SegmentedControl__Item:has(img[src*="delivery"])'
        ).first
        try:
            await delivery_tab.wait_for(state='visible', timeout=5000)
            await delivery_tab.click(force=True, timeout=3000)
            logger.info("ВкусВилл: выбрана вкладка Доставка")
            await asyncio.sleep(1)
            modal = await self._active_modal(page)
        except Exception:
            logger.info("ВкусВилл: вкладка Доставка уже активна или не найдена")

        await asyncio.sleep(0.5)
        modal = await self._active_modal(page)

        add_btn_selectors = [
            'button.js-my-addresses-add-new-button',
            '.VV23_RWayModal_Main__AddAddressBtn',
            'button:has-text("Добавить новый адрес")',
            'button:has-text("Новый адрес")',
        ]
        add_clicked = False
        for selector in add_btn_selectors:
            btn = page.locator(selector).first
            try:
                await btn.wait_for(state='visible', timeout=3000)
                await btn.click(force=True, timeout=3000)
                logger.info("ВкусВилл: клик 'Добавить новый адрес' через %s", selector)
                add_clicked = True
                break
            except Exception:
                continue

        if not add_clicked:
            logger.warning("ВкусВилл: кнопка 'Добавить новый адрес' не найдена")
            return False

        await asyncio.sleep(1.5)
        modal = await self._active_modal(page)

        address_input = modal.locator(
            'textarea#js-my-addresses-address-mobile-delivery'
        ).first
        try:
            await address_input.wait_for(state='visible', timeout=5000)
        except Exception:
            fallback_input = modal.locator(
                'textarea.VV_Input__Input:visible, '
                'input.VV_Input__Input:visible, '
                'textarea[id*="address"]:visible, '
                'input[id*="address"]:visible'
            ).first
            try:
                await fallback_input.wait_for(state='visible', timeout=3000)
                address_input = fallback_input
                logger.info("ВкусВилл: поле ввода найдено через fallback")
            except Exception:
                logger.warning("ВкусВилл: поле ввода адреса не найдено")
                return False

        await address_input.fill(full_address)
        await address_input.press("Tab")
        logger.info("ВкусВилл: адрес введён")

        await asyncio.sleep(1.5)

        if not await self._select_address_and_click_choose(page, max_step_retries=3):
            logger.warning("ВкусВилл: не удалось выбрать адрес и нажать 'Выбрать'")
            return False

        logger.info("ВкусВилл: адрес успешно установлен")
        return True

    # -----------------------------------------------------------------
    # Публичный метод: prepare_delivery с retry
    # -----------------------------------------------------------------

    async def prepare_delivery(self, city: str, address: str) -> None:
        page = await self._browser_mgr.start()
        logger.info("ВкусВилл: текущая страница %s", page.url)

        if page.url in ("about:blank", "chrome://newtab/"):
            await page.goto(self.base_url, wait_until="domcontentloaded", timeout=15000)
            await asyncio.sleep(2)

        try:
            await page.wait_for_selector('.HeaderATDToggler', timeout=10000)
            logger.info("ВкусВилл: хедер загружен")
        except Exception:
            logger.warning("ВкусВилл: хедер не появился, перезагружаем")
            await page.goto(self.base_url, wait_until="networkidle", timeout=30000)
            await asyncio.sleep(2)

        if await self._prepare_delivery_attempt(page, city, address):
            return

        logger.warning("ВкусВилл: попытка 1 неудачна, retry с перезагрузкой...")
        await page.goto(self.base_url, wait_until="domcontentloaded", timeout=15000)
        await asyncio.sleep(2)

        try:
            await page.wait_for_selector('.HeaderATDToggler', timeout=10000)
        except Exception:
            await page.screenshot(path="vkusvill_retry_header_missing.png")
            raise RuntimeError("ВкусВилл: страница не загрузилась при retry")

        if await self._prepare_delivery_attempt(page, city, address):
            return

        await page.screenshot(path="vkusvill_address_failed.png")
        raise RuntimeError("ВкусВилл: не удалось установить адрес после 2 попыток")

    async def _close_time_modal(self, page: Page) -> None:
        modal = await self._active_modal(page)
        close_btn = modal.locator('button.VV_ModalCloser._dark').first
        try:
            await close_btn.wait_for(state='visible', timeout=5000)
            await close_btn.click(force=True, timeout=3000)
            logger.info("ВкусВилл: закрыто окно выбора времени")
        except Exception:
            logger.warning("ВкусВилл: окно времени не появилось или не закрылось")
            await page.keyboard.press("Escape")

        for _ in range(5):
            modal = await self._active_modal(page)
            try:
                if not await modal.is_visible(timeout=1000):
                    break
            except Exception:
                break
            await asyncio.sleep(1)

        logger.info("ВкусВилл: подготовка адреса завершена")

    # -----------------------------------------------------------------
    # Разогрев и подготовка браузера
    # -----------------------------------------------------------------

    async def prepare_browser(self) -> None:
        logger.info("ВкусВилл: запуск Chrome...")
        page = await self._browser_mgr.start()

        await page.goto(self.base_url, wait_until="domcontentloaded", timeout=15000)
        logger.info("ВкусВилл: DOM готов, разогреваем...")

        await page.evaluate("window.scrollTo(0, Math.random() * 400 + 100)")
        await asyncio.sleep(0.5)

        warmup_selectors = [
            'a[href="/catalog/"]',
            'nav a',
            'header a[href*="/catalog"]',
        ]
        clicked = False
        for selector in warmup_selectors:
            link = page.locator(selector).first
            try:
                if await link.is_visible(timeout=2000):
                    await link.click(timeout=3000)
                    logger.info("ВкусВилл: разогрев — клик по %s", selector)
                    await asyncio.sleep(1)
                    clicked = True
                    break
            except Exception:
                continue

        if not clicked:
            logger.warning("ВкусВилл: не удалось кликнуть для разогрева")

        await page.goto(self.base_url, wait_until="domcontentloaded", timeout=10000)
        logger.info("ВкусВилл: браузер готов")

    # -----------------------------------------------------------------
    # Парсинг каталога (без изменений)
    # -----------------------------------------------------------------

    async def parse_catalog(
            self, search_query: str, city: str = ""
    ) -> AsyncGenerator[dict, None]:
        page = await self._browser_mgr.start()
        encoded_query = quote(search_query)
        search_url = f"{self.base_url}/search/?isComplete=0&type=products&q={encoded_query}"
        logger.info("ВкусВилл: переход на %s", search_url)

        await page.goto(search_url, wait_until="domcontentloaded", timeout=15000)
        await asyncio.sleep(3)

        no_results_selectors = [
            'text="Ничего не найдено"',
            'text="По вашему запросу ничего не найдено"',
            '.VV_EmptySearch',
        ]
        for selector in no_results_selectors:
            if await page.locator(selector).count() > 0:
                if await page.locator(selector).first.is_visible():
                    logger.info("ВкусВилл: товаров не найдено по '%s'", search_query)
                    yield {"type": "no_results"}
                    return

        seen_skus: set[str] = set()

        while True:
            try:
                await page.wait_for_selector('.ProductCard', timeout=10000)
            except Exception:
                logger.warning("ВкусВилл: карточки не появились")
                break

            products = await page.evaluate(
                """() => {
                    const results = [];
                    const cards = document.querySelectorAll('.ProductCard');
                    cards.forEach(card => {
                        const sku = card.getAttribute('data-id') ||
                            card.getAttribute('data-xmlid') || '';
                        if (!sku) return;

                        const titleEl = card.querySelector('.js-product-v-tizer__title-text');
                        let name = titleEl ? titleEl.innerText.trim() : '';

                        const weightEl = card.querySelector('.js-product-v-tizer__title-weight');
                        const weight = weightEl ? weightEl.innerText.trim() : '';
                        const fullName = weight ? name + ', ' + weight : name;

                        let price = 0;
                        const priceHidden = card.querySelector('.js-datalayer-catalog-list-price');
                        if (priceHidden) {
                            price = parseFloat(priceHidden.innerText) || 0;
                        }
                        if (!price) {
                            const priceEl = card.querySelector('.ProductCard__price .Price');
                            if (priceEl) {
                                const text = priceEl.innerText.replace(/\\s/g, '').replace(/\\xa0/g, '');
                                const m = text.match(/(\\d+)/);
                                if (m) price = parseFloat(m[1]);
                            }
                        }

                        const linkEl = card.querySelector('.ProductCard__imageLink, .ProductCard__link');
                        let url = '';
                        if (linkEl) {
                            url = linkEl.href || linkEl.getAttribute('href') || '';
                        }

                        const imgEl = card.querySelector('.ProductCard__imageImg');
                        const image = imgEl ? (imgEl.src || imgEl.getAttribute('data-src') || '') : '';

                        const ratingEl = card.querySelector('.ProductCard__ratingText');
                        const rating = ratingEl ? ratingEl.innerText.trim() : '';

                        if (name && price > 0) {
                            results.push({
                                sku: sku,
                                name: fullName,
                                price: price,
                                url: url,
                                image: image,
                                rating: rating
                            });
                        }
                    });
                    return results;
                }"""
            )

            logger.info("ВкусВилл: на странице %d карточек", len(products))

            for prod in products:
                if prod["sku"] in seen_skus:
                    continue
                seen_skus.add(prod["sku"])

                parsed = ParsedPrice(
                    external_sku=prod["sku"],
                    raw_name=prod["name"],
                    store_id=None,
                    price=prod["price"],
                    search_query=search_query,
                    city=city,
                    currency="RUB",
                    is_promo=False,
                    source_url=prod["url"],
                    raw_attributes={
                        "image_url": prod["image"],
                        "rating": prod["rating"],
                    } if prod["image"] else {"rating": prod["rating"]},
                )
                yield {"type": "product", "data": parsed}

            show_more = page.locator(
                'button:has-text("Показать ещё"), '
                'button:has-text("Загрузить ещё"), '
                '.VV_ShowMore'
            )
            if await show_more.count() > 0 and await show_more.is_visible():
                prev_count = len(seen_skus)
                await show_more.click()
                loaded = False
                for _ in range(10):
                    await page.wait_for_timeout(800)
                    new_count = await page.evaluate(
                        "document.querySelectorAll('.ProductCard').length"
                    )
                    if new_count > prev_count:
                        loaded = True
                        break
                if not loaded:
                    logger.warning("ВкусВилл: новые карточки не загрузились")
                    break
            else:
                prev_height = await page.evaluate("document.body.scrollHeight")
                await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                await asyncio.sleep(2)
                new_height = await page.evaluate("document.body.scrollHeight")
                if new_height <= prev_height:
                    break

    async def close(self) -> None:
        await self._browser_mgr.stop()
        logger.info("ВкусВилл: браузер остановлен")