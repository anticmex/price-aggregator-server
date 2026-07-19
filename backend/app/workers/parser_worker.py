"""
Фоновый воркер парсинга.
Берёт задачу из очереди → удаляет старые записи → запускает парсинг в подпроцессе → сохраняет в БД.
"""
import asyncio
import json
import logging
import os
import pathlib
import sys
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import delete, select

from app.core.database import async_session
from app.core.redis_queue import RedisQueue
from app.core.session_manager import SessionManager
from app.models.retail import ProductPrice, RetailerProduct, Store
from app.parsers.base import ParsedPrice
from app.parsers.perekrestok_chrome import PerekrestokChromeParser, StopSignal
from app.core.config import settings   # <-- добавлен импорт настроек

logger = logging.getLogger(__name__)


class ParserWorker:
    PAUSED_QUEUE = "parser:paused"

    def __init__(self, queue: RedisQueue, session_manager: SessionManager) -> None:
        self._queue = queue
        self._sessions = session_manager
        self._running = False
        self._current_parser = None

    async def run(self) -> None:
        self._running = True
        logger.info("ParserWorker запущен")
        while self._running:
            try:
                task = await self._queue.pop_task(timeout=30)
                if task is None:
                    continue
                await self._process_task(task)
            except asyncio.CancelledError:
                logger.info("ParserWorker остановлен")
                break
            except Exception:
                logger.exception("Ошибка в цикле воркера")
                await self._close_current_parser()
                await asyncio.sleep(5)

    async def stop(self) -> None:
        self._running = False
        await self._close_current_parser()
        logger.info("ParserWorker: получен сигнал остановки")

    async def _process_task(self, task: dict) -> None:
        chain_id = task.get("chain_id")
        parser_type = task.get("parser_type", "unknown")
        search_query = task.get("search_query", "молоко")
        task_type = task.get("task_type", "parse_catalog")
        city = task.get("city", "")
        task_id = task.get("task_id")

        logger.info(
            "Обработка задачи: chain_id=%s, parser=%s, type=%s, query=%s, city=%s, task_id=%s",
            chain_id, parser_type, task_type, search_query, city, task_id,
        )

        await self._queue._redis.setex(
            "parser:active",
            300,
            json.dumps({
                "active": True,
                "chain_id": chain_id,
                "parser_type": parser_type,
                "task_type": task_type,
                "search_query": search_query,
                "started_at": datetime.now(timezone.utc).isoformat(),
                "pages_parsed": 0,
                "products_found": 0,
            })
        )

        if parser_type == "perekrestok":
            if task_type == "parse_shops":
                async with async_session() as db_session:
                    parser = PerekrestokChromeParser(db_session=db_session, chain_id=chain_id)
                    self._current_parser = parser
                    try:
                        await parser.prepare_browser()
                        count = await parser.parse_shops()
                        await db_session.commit()
                        logger.info("Магазины сохранены: %d", count)
                    finally:
                        await parser.close()
                        self._current_parser = None
                        await self._queue._redis.delete("parser:active")
                return

            # Основной парсинг каталога через подпроцесс
            backend_dir = pathlib.Path(__file__).resolve().parent.parent  # backend/app
            project_root = backend_dir.parent.parent  # корень проекта
            task_runner_path = backend_dir / "parsers" / "task_runner.py"

            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            env["PYTHONPATH"] = str(project_root)

            logger.info("Запускаю task_runner: %s", task_runner_path)
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-u", str(task_runner_path),
                json.dumps(task, ensure_ascii=False),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )

            stdout_bytes, stderr_bytes = await proc.communicate()
            stdout_text = stdout_bytes.decode("utf-8", errors="replace")
            stderr_text = stderr_bytes.decode("utf-8", errors="replace")

            if stderr_text:
                logger.warning("task_runner stderr: %s", stderr_text)

            if proc.returncode != 0:
                logger.error("task_runner завершился с кодом %d: %s", proc.returncode, stderr_text or stdout_text)
                await self._queue._redis.delete("parser:active")
                return

            try:
                result = json.loads(stdout_text)
            except json.JSONDecodeError:
                logger.error("task_runner вернул не JSON: %s", stdout_text)
                await self._queue._redis.delete("parser:active")
                return

            if result.get("status") == "captcha":
                logger.warning("Капча обнаружена")
                await self._handle_captcha(task, result.get("captcha_type", ""), result.get("evidence", ""))
                await self._queue._redis.delete("parser:active")
                return

            if result.get("status") != "ok":
                logger.error("Ошибка парсинга: %s", result.get("message", "неизвестно"))
                await self._queue._redis.delete("parser:active")
                return

            products_data = result.get("products", [])
            logger.info("Получено %d записей о товарах/магазинах", len(products_data))

            async with async_session() as db_session:
                # Удаляем старые записи для этого search_query
                price_subq = select(RetailerProduct.id).where(
                    RetailerProduct.search_query == search_query,
                    RetailerProduct.chain_id == chain_id,
                )
                await db_session.execute(delete(ProductPrice).where(ProductPrice.retailer_product_id.in_(price_subq)))
                await db_session.execute(delete(RetailerProduct).where(
                    RetailerProduct.search_query == search_query,
                    RetailerProduct.chain_id == chain_id,
                ))
                await db_session.flush()

                for item in products_data:
                    shop_address = item.get("shop_address", "")
                    shop_schedule = item.get("shop_schedule", "")

                    data = ParsedPrice(
                        external_sku=item["external_sku"],
                        raw_name=item["raw_name"],
                        store_id=item.get("store_id", ""),
                        price=item["price"],
                        search_query=search_query,
                        currency="RUB",
                        is_promo=False,
                        source_url=item.get("source_url", ""),
                        raw_attributes={
                            "balance": item.get("balance", ""),
                            "schedule": shop_schedule,
                        },
                    )

                    # Если парсинг магазинов включён — ищем/создаём Store
                    if settings.enable_store_parsing:
                        if shop_address and not data.store_id:
                            result_store = await db_session.execute(
                                select(Store).where(
                                    Store.chain_id == chain_id,
                                    Store.address == shop_address,
                                )
                            )
                            existing = result_store.scalar_one_or_none()
                            if existing:
                                data.store_id = str(existing.id)
                            else:
                                new_store = Store(
                                    id=uuid4(),
                                    chain_id=chain_id,
                                    address=shop_address,
                                    city=city or "",
                                    district=shop_schedule,
                                    latitude=0,
                                    longitude=0,
                                    is_active=True,
                                )
                                db_session.add(new_store)
                                await db_session.flush()
                                data.store_id = str(new_store.id)
                    else:
                        # Парсинг магазинов отключён — сохраняем без привязки
                        data.store_id = None

                    parser_util = PerekrestokChromeParser(db_session=db_session, chain_id=chain_id)
                    await parser_util._upsert_price(chain_id, data)

                await db_session.commit()
                logger.info("Сохранение завершено")

                # Обновляем статус задачи для поиска
                if task_id:
                    await self._queue._redis.setex(
                        f"search:task:{task_id}",
                        3600,
                        json.dumps({"status": "done"})
                    )

            await self._queue._redis.delete("parser:active")

        else:
            await self._queue._redis.delete("parser:active")
            logger.error("Нет парсера для типа: %s", parser_type)

    async def _handle_captcha(self, task: dict, captcha_type: str, captcha_evidence: str) -> None:
        parser_type = task.get("parser_type", "unknown")
        await self._close_current_parser()
        await self._sessions.mark_session_expired(parser_type)

        task["paused_at"] = datetime.now(timezone.utc).isoformat()
        task["captcha_type"] = captcha_type
        task["captcha_evidence"] = captcha_evidence
        task["needs_captcha_resolve"] = True

        payload = json.dumps(task, ensure_ascii=False)
        await self._queue._redis.rpush(self.PAUSED_QUEUE, payload)
        logger.info("Задача перемещена в paused: chain_id=%s, captcha=%s", task.get("chain_id"), captcha_type)

    async def _close_current_parser(self) -> None:
        if self._current_parser:
            try:
                await self._current_parser.close()
            except Exception:
                pass
            self._current_parser = None