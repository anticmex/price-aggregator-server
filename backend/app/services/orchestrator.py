"""
Оркестратор парсеров. Единственная точка управления жизненным циклом парсинга.
Семафор ограничивает параллельные Chrome-инстансы до 2 (RAM-бюджет 4 GB).
"""

from __future__ import annotations

import asyncio
import base64
import logging
from datetime import datetime
from typing import ClassVar, Optional

from sqlalchemy import select

from app.core.database import async_session
from app.core.product_normalizer import normalizer
from app.models.retail import ParsingAttempt, ParsingStatus
from app.parsers.base import BaseParser
from app.parsers.exceptions import ParserError
from app.parsers.perekrestok_hybrid import PerekrestokHybridParser
from app.parsers.auchan_api import AuchanApiParser
from app.parsers.okey_hybrid import OkeyHybridParser
from app.parsers.lenta_hybrid import LentaHybridParser
from app.parsers.vkusvill_hybrid import VkusvillHybridParser

logger = logging.getLogger(__name__)

PARSER_REGISTRY: dict[int, type[BaseParser]] = {
    1: PerekrestokHybridParser,
    2: AuchanApiParser,
    3: OkeyHybridParser,
    4: LentaHybridParser,
    5: VkusvillHybridParser,
}

_normalizer_initialized = False

# Семафор: максимум 2 Chrome-инстанса одновременно.
# Ашан (retailer_id=2) — HTTP-only, не использует Chrome, семафор не нужен.
# На 4 GB RAM: 2 Chrome × ~400 MB + ОС + PostgreSQL + Redis + FastAPI = ~3.2 GB.
# Буфер ~800 MB на пики и второго пользователя.
_CHROME_SEMAPHORE = asyncio.Semaphore(2)


async def _ensure_normalizer() -> None:
    global _normalizer_initialized
    if _normalizer_initialized:
        return
    await normalizer.initialize(async_session)
    _normalizer_initialized = True
    logger.info("ProductNormalizer initialized")


class ParserOrchestrator:
    INTER_PARSER_DELAY_SECONDS: float = 2.0

    _instance: ClassVar[Optional[ParserOrchestrator]] = None
    _active_retailers: ClassVar[set[int]] = set()
    _lock: ClassVar[asyncio.Lock] = asyncio.Lock()

    def __new__(cls) -> ParserOrchestrator:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self) -> None:
        pass

    async def run_search(
        self,
        attempt_id: int,
        retailer_id: int,
        city: str,
        address: str,
        query: str,
    ) -> None:
        await _ensure_normalizer()

        async with self._lock:
            if retailer_id in self._active_retailers:
                logger.warning(
                    "Парсер retailer=%d уже активен, пропускаем дубль attempt_id=%d",
                    retailer_id,
                    attempt_id,
                )
                await self._set_attempt_status(
                    attempt_id,
                    ParsingStatus.FAILED,
                    error_message="Парсер уже запущен для этого ритейлера",
                )
                return
            self._active_retailers.add(retailer_id)

        try:
            await self._run_search_inner(attempt_id, retailer_id, city, address, query)
        finally:
            async with self._lock:
                self._active_retailers.discard(retailer_id)

    async def _run_search_inner(
        self,
        attempt_id: int,
        retailer_id: int,
        city: str,
        address: str,
        query: str,
    ) -> None:
        max_attempts = 2
        parser: Optional[BaseParser] = None

        for attempt_num in range(1, max_attempts + 1):
            retry_on_captcha = attempt_num == 1

            try:
                await self._set_attempt_status(attempt_id, ParsingStatus.RUNNING)

                parser_cls = PARSER_REGISTRY.get(retailer_id)
                if parser_cls is None:
                    raise ValueError(f"Неизвестный retailer_id: {retailer_id}")

                async with async_session() as parser_db:
                    parser = parser_cls(db_session=parser_db, chain_id=retailer_id)

                    # Специальная ветка Ленты: предварительная проверка
                    if retailer_id == 4:
                        has_products = await parser.check_products_available(query)
                        if not has_products:
                            await self._set_attempt_status(
                                attempt_id,
                                ParsingStatus.SUCCESS,
                                error_message="Товары не найдены",
                            )
                            await parser.close()
                            return

                    # Единая подготовка через интерфейс BaseParser
                    await parser.prepare(city, address)

                    # Единый парсинг
                    products_saved = 0
                    captcha_event: Optional[dict] = None

                    async for event in parser.parse_catalog(query, city=city, address=address):
                        if event["type"] == "product":
                            await parser._upsert_price(retailer_id, event["data"])
                            products_saved += 1
                        elif event["type"] == "no_results":
                            logger.info(
                                "Парсинг завершён: retailer=%d query=%r — товаров не найдено",
                                retailer_id,
                                query,
                            )
                            await self._set_attempt_status(
                                attempt_id,
                                ParsingStatus.SUCCESS,
                                error_message="Товары не найдено",
                            )
                            await parser.close()
                            return
                        elif event["type"] == "captcha":
                            captcha_event = event
                            break
                        elif event["type"] == "search_complete":
                            products_saved = max(products_saved, event.get("saved", 0))

                    if captcha_event:
                        handled = await self._handle_captcha(
                            attempt_id=attempt_id,
                            retailer_id=retailer_id,
                            parser=parser,
                            captcha_event=captcha_event,
                            retry_on_captcha=retry_on_captcha,
                            products_saved=products_saved,
                        )
                        if handled:
                            await parser.close()
                            parser = None
                            continue
                        return

                    await self._set_attempt_status(
                        attempt_id, ParsingStatus.SUCCESS, error_message=None
                    )
                    logger.info(
                        "Парсинг завершён: retailer=%d query=%r saved=%d",
                        retailer_id,
                        query,
                        products_saved,
                    )
                    await parser.close()
                    return

            except ParserError as exc:
                logger.warning("Парсер %d ошибка: %s", retailer_id, exc)
                await self._set_attempt_status(
                    attempt_id,
                    ParsingStatus.FAILED,
                    error_message=str(exc),
                    error_type=exc.error_type,
                )
                if parser:
                    await parser.close()
                return

            except Exception as exc:
                logger.exception(
                    "Ошибка парсинга retailer %d (попытка %d): %s",
                    retailer_id,
                    attempt_num,
                    exc,
                )
                if attempt_num == max_attempts:
                    await self._set_attempt_status(
                        attempt_id,
                        ParsingStatus.FAILED,
                        error_message=str(exc),
                    )
                if parser:
                    await parser.close()
                    parser = None

        if parser:
            await parser.close()

    async def _handle_captcha(
        self,
        attempt_id: int,
        retailer_id: int,
        parser: BaseParser,
        captcha_event: dict,
        retry_on_captcha: bool,
        products_saved: int,
    ) -> bool:
        if retry_on_captcha and products_saved == 0:
            logger.warning("Ранняя капча у retailer %d, перезапускаем...", retailer_id)
            return True

        browser_mgr = getattr(parser, "_browser_mgr", None)
        page = browser_mgr.page if browser_mgr else None

        captcha_data = {
            "captcha_type": captcha_event.get("captcha_type", ""),
            "evidence": captcha_event.get("evidence", ""),
            "url": page.url if page else "",
        }
        try:
            if page:
                screenshot = await page.screenshot(type="png", full_page=False)
                captcha_data["screenshot_base64"] = base64.b64encode(screenshot).decode()
        except Exception:
            pass

        await self._set_attempt_status(
            attempt_id,
            ParsingStatus.CAPTCHA,
            captcha_data=captcha_data,
        )
        return False

    async def _set_attempt_status(
        self,
        attempt_id: int,
        status: ParsingStatus,
        error_message: Optional[str] = None,
        error_type: Optional[str] = None,
        captcha_data: Optional[dict] = None,
    ) -> None:
        async with async_session() as db:
            attempt = (
                await db.execute(
                    select(ParsingAttempt).where(ParsingAttempt.id == attempt_id)
                )
            ).scalar_one()
            attempt.status = status
            attempt.updated_at = datetime.utcnow()
            if error_message is not None:
                attempt.error_message = error_message
            if error_type is not None:
                attempt.error_type = error_type
            if captcha_data is not None:
                attempt.captcha_data = captcha_data
            await db.commit()