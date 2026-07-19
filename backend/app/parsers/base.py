from __future__ import annotations

import asyncio
import logging
import time
import zlib
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, AsyncGenerator
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.retail import ProductPrice, RetailChain, RetailerProduct
from app.core.product_normalizer import normalizer

logger = logging.getLogger(__name__)


@dataclass
class ParsedPrice:
    external_sku: str
    raw_name: str
    store_id: str
    price: float
    search_query: str = ""
    city: str = ""
    currency: str = "RUB"
    is_promo: bool = False
    promo_start: datetime | None = None
    promo_end: datetime | None = None
    in_stock: bool = True
    source_url: str = ""
    raw_attributes: dict[str, Any] = field(default_factory=dict)


class BaseParser(ABC):
    chain_name: str = "__abstract__"
    requests_per_second: float = 2.0
    max_retries: int = 3
    retry_base_delay: float = 1.0

    def __init__(self, db_session: AsyncSession, chain_id: int | None = None):
        self._db = db_session
        self._chain_id = chain_id
        self._last_request_time: float = 0.0
        self.enable_store_parsing: bool = True

    async def prepare(self, city: str, address: str | None = None) -> None:
        """Подготовка парсера. Переопределяется в конкретных реализациях."""
        pass

    async def flush(self) -> None:
        """Сброс внутренних буферов перед закрытием."""
        pass

    @abstractmethod
    async def parse_catalog(
        self, search_query: str, city: str = "", address: str = ""
    ) -> AsyncGenerator[dict, None]:
        """Yield'ит {"type": "product", "data": ParsedPrice} или {"type": "no_results"}."""
        ...

    async def _throttle(self) -> None:
        now = time.monotonic()
        min_interval = 1.0 / self.requests_per_second
        elapsed = now - self._last_request_time
        if elapsed < min_interval:
            await asyncio.sleep(min_interval - elapsed)
        self._last_request_time = time.monotonic()

    async def _with_retries(self, coro_factory, operation_name: str = "operation") -> Any:
        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                return await coro_factory()
            except asyncio.TimeoutError:
                last_exc = TimeoutError(f"{operation_name} timed out")
            except Exception as exc:
                last_exc = exc
            if attempt < self.max_retries:
                delay = self.retry_base_delay * (2 ** (attempt - 1))
                logger.warning("%s: попытка %d/%d провалена, повтор через %.1fs: %s",
                               self.chain_name, attempt, self.max_retries, delay, last_exc)
                await asyncio.sleep(delay)
        logger.error("%s: все %d попыток исчерпаны для %s", self.chain_name, self.max_retries, operation_name)
        raise last_exc

    async def _resolve_chain_id(self) -> int:
        if self._chain_id is not None:
            return self._chain_id
        result = await self._db.execute(select(RetailChain.id).where(RetailChain.name == self.chain_name))
        row = result.fetchone()
        if row is None:
            raise ValueError(f"Сеть '{self.chain_name}' не найдена в retail_chains.")
        self._chain_id = row[0]
        return self._chain_id

    async def _upsert_price(self, chain_id: int, parsed: ParsedPrice) -> None:
        try:
            if not parsed.external_sku or not parsed.raw_name:
                logger.warning("Пропуск записи: пустой SKU или название (raw_name=%r)", parsed.raw_name)
                return
            if parsed.price is None:
                logger.warning("Пропуск записи: нет цены для %s", parsed.raw_name)
                return

            store_id = parsed.store_id if parsed.store_id else None
            now = datetime.utcnow()
            image_url = parsed.raw_attributes.get("image_url", "") if parsed.raw_attributes else ""

            if image_url and image_url.startswith("/"):
                if self.chain_name == "Перекрёсток":
                    image_url = f"https://www.perekrestok.ru{image_url}"

            # Advisory lock по (chain_id, external_sku) для предотвращения
            # race condition между workers/processes FastAPI.
            # pg_advisory_xact_lock автоматически освобождается при commit/rollback.
            lock_key = zlib.crc32(f"{chain_id}:{parsed.external_sku}".encode()) & 0x7FFFFFFF
            await self._db.execute(
                text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": lock_key},
            )

            product_key, norm_fields = normalizer.compute_product_key(parsed.raw_name)

            product_values = {
                "id": uuid4(),
                "chain_id": chain_id,
                "external_sku": parsed.external_sku,
                "raw_name": parsed.raw_name,
                "raw_attributes": parsed.raw_attributes,
                "search_query": parsed.search_query,
                "created_at": now,
                "image_url": image_url,
                "city": parsed.city,
                "product_key": product_key,
                "normalized_name": norm_fields["normalized_name"],
                "normalized_brand": norm_fields["normalized_brand"],
                "normalized_quantity_value": norm_fields["normalized_quantity_value"],
                "normalized_quantity_unit": norm_fields["normalized_quantity_unit"],
            }
            stmt_product = insert(RetailerProduct).values(**product_values)
            stmt_product = stmt_product.on_conflict_do_update(
                constraint="uq_retailer_product_chain_sku",
                set_={
                    "raw_name": stmt_product.excluded.raw_name,
                    "raw_attributes": stmt_product.excluded.raw_attributes,
                    "search_query": stmt_product.excluded.search_query,
                    "image_url": stmt_product.excluded.image_url,
                    "city": stmt_product.excluded.city,
                    "product_key": stmt_product.excluded.product_key,
                    "normalized_name": stmt_product.excluded.normalized_name,
                    "normalized_brand": stmt_product.excluded.normalized_brand,
                    "normalized_quantity_value": stmt_product.excluded.normalized_quantity_value,
                    "normalized_quantity_unit": stmt_product.excluded.normalized_quantity_unit,
                },
            )
            await self._db.execute(stmt_product)

            result = await self._db.execute(
                select(RetailerProduct.id).where(
                    RetailerProduct.chain_id == chain_id,
                    RetailerProduct.external_sku == parsed.external_sku,
                )
            )
            row = result.fetchone()
            if not row:
                logger.error("Не удалось получить retailer_product_id для SKU=%s", parsed.external_sku)
                return
            retailer_product_id = row[0]

            result = await self._db.execute(
                select(ProductPrice)
                .where(ProductPrice.retailer_product_id == retailer_product_id)
                .order_by(ProductPrice.scanned_at.desc())
                .limit(1)
            )
            last_price = result.scalar_one_or_none()

            if (
                last_price is not None
                and last_price.price == parsed.price
                and last_price.is_promo == parsed.is_promo
                and last_price.in_stock == parsed.in_stock
            ):
                last_price.scanned_at = now
                await self._db.commit()
                return

            price_record = ProductPrice(
                id=uuid4(),
                retailer_product_id=retailer_product_id,
                store_id=None,
                price=parsed.price,
                currency=parsed.currency,
                is_promo=parsed.is_promo,
                promo_start=parsed.promo_start,
                promo_end=parsed.promo_end,
                in_stock=parsed.in_stock,
                source_url=parsed.source_url,
                scanned_at=now,
            )
            self._db.add(price_record)
            await self._db.commit()
            logger.info("Сохранён товар: %s (SKU: %s)", parsed.raw_name, parsed.external_sku)

        except Exception as e:
            logger.exception("ОШИБКА _upsert_price для %s: %s", parsed.raw_name, e)
            await self._db.rollback()

    @abstractmethod
    async def close(self) -> None:
        ...