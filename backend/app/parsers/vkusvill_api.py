"""
API-first парсер ВкусВилла через MCP (Model Context Protocol).
Без Chrome, без DOM — прямые HTTP-запросы к vkusvill MCP API.

Latency: ~0.5s per page, 10 items/page.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import AsyncGenerator
from uuid import uuid4

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.core.database import async_session
from app.core.product_normalizer import normalizer
from app.models.retail import ProductPrice, RetailerProduct
from app.parsers.base import BaseParser, ParsedPrice

logger = logging.getLogger(__name__)

MCP_URL = "https://mcp001.vkusvill.ru/mcp"


class VkusvillApiParser(BaseParser):
    """Парсер ВкусВилла через MCP API."""

    chain_name: str = "ВкусВилл"
    requests_per_second: float = 2.0
    _batch_size: int = 50
    _max_pages: int = 10  # Limit to avoid too many requests

    def __init__(self, db_session, chain_id: int | None = None):
        super().__init__(db_session, chain_id)
        self._http: httpx.AsyncClient | None = None

    async def _get_http(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                timeout=15,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                },
            )
        return self._http

    # ------------------------------------------------------------------
    # No-op lifecycle methods (no browser needed)
    # ------------------------------------------------------------------

    async def prepare_browser(self) -> None:
        pass

    async def set_delivery_address(self, address: str) -> None:
        pass

    async def prepare_delivery(self, city: str, address: str) -> None:
        pass

    async def close(self) -> None:
        if self._http:
            await self._http.aclose()
            self._http = None

    # ------------------------------------------------------------------
    # MCP API call
    # ------------------------------------------------------------------

    async def _mcp_search(self, query: str, page: int = 1, sort: str = "popularity") -> dict | None:
        """Call Vkusvill MCP API for product search."""
        payload = {
            "jsonrpc": "2.0",
            "id": "1",
            "method": "tools/call",
            "params": {
                "name": "vkusvill_products_search",
                "arguments": {
                    "q": query,
                    "page": page,
                    "sort": sort,
                }
            }
        }

        http = await self._get_http()
        try:
            resp = await http.post(MCP_URL, json=payload)
            resp.raise_for_status()
            data = resp.json()

            if "error" in data:
                logger.warning("Vkusvill MCP error: %s", data["error"])
                return None

            content = data.get("result", {}).get("content", [])
            if not content:
                return None

            text = content[0].get("text", "{}")
            return json.loads(text)
        except Exception as exc:
            logger.warning("Vkusvill MCP request failed: %s", exc)
            return None

    # ------------------------------------------------------------------
    # Bulk upsert (same pattern as Perekrestok)
    # ------------------------------------------------------------------

    async def _bulk_upsert(self, chain_id: int, batch: list[ParsedPrice]) -> int:
        if not batch:
            return 0

        if not normalizer._loaded:
            await normalizer.initialize(async_session)

        saved = 0
        async with async_session() as db:
            try:
                now = datetime.utcnow()

                product_values = []
                for parsed in batch:
                    product_key, norm_fields = normalizer.compute_product_key(
                        parsed.raw_name
                    )
                    product_values.append(
                        {
                            "id": uuid4(),
                            "chain_id": chain_id,
                            "external_sku": parsed.external_sku,
                            "raw_name": parsed.raw_name,
                            "raw_attributes": parsed.raw_attributes,
                            "search_query": parsed.search_query,
                            "created_at": now,
                            "image_url": parsed.raw_attributes.get("image_url", "") if parsed.raw_attributes else "",
                            "city": parsed.city,
                            "product_key": product_key,
                            "normalized_name": norm_fields["normalized_name"],
                            "normalized_brand": norm_fields["normalized_brand"],
                            "normalized_quantity_value": norm_fields["normalized_quantity_value"],
                            "normalized_quantity_unit": norm_fields["normalized_quantity_unit"],
                        }
                    )

                stmt = insert(RetailerProduct).values(product_values)
                stmt = stmt.on_conflict_do_update(
                    constraint="uq_retailer_product_chain_sku",
                    set_={
                        "raw_name": stmt.excluded.raw_name,
                        "raw_attributes": stmt.excluded.raw_attributes,
                        "search_query": stmt.excluded.search_query,
                        "image_url": stmt.excluded.image_url,
                        "city": stmt.excluded.city,
                        "product_key": stmt.excluded.product_key,
                        "normalized_name": stmt.excluded.normalized_name,
                        "normalized_brand": stmt.excluded.normalized_brand,
                        "normalized_quantity_value": stmt.excluded.normalized_quantity_value,
                        "normalized_quantity_unit": stmt.excluded.normalized_quantity_unit,
                    },
                )
                await db.execute(stmt)
                await db.commit()

                skus = [p.external_sku for p in batch]
                result = await db.execute(
                    select(RetailerProduct.id, RetailerProduct.external_sku).where(
                        RetailerProduct.chain_id == chain_id,
                        RetailerProduct.external_sku.in_(skus),
                    )
                )
                sku_to_id = {row.external_sku: row.id for row in result.all()}

                price_values = []
                for parsed in batch:
                    rp_id = sku_to_id.get(parsed.external_sku)
                    if rp_id:
                        price_values.append(
                            {
                                "id": uuid4(),
                                "retailer_product_id": rp_id,
                                "store_id": None,
                                "price": parsed.price,
                                "currency": parsed.currency,
                                "is_promo": parsed.is_promo,
                                "in_stock": True,
                                "source_url": parsed.source_url,
                                "scanned_at": now,
                            }
                        )

                if price_values:
                    await db.execute(insert(ProductPrice).values(price_values))
                    await db.commit()

                saved = len(batch)
                logger.debug("VkusvillApi: committed batch of %d items", saved)

            except Exception as exc:
                logger.exception("VkusvillApi bulk upsert failed: %s", exc)
                await db.rollback()

        return saved

    # ------------------------------------------------------------------
    # Main search method
    # ------------------------------------------------------------------

    async def search_products(self, query: str, city: str = "") -> int:
        """Search products via MCP API."""
        chain_id = await self._resolve_chain_id()
        await self._throttle()

        total_saved = 0
        batch: list[ParsedPrice] = []

        for page_num in range(1, self._max_pages + 1):
            result = await self._mcp_search(query, page=page_num)
            if result is None:
                logger.warning("VkusvillApi: page %d returned None", page_num)
                break

            data = result.get("data", {})
            meta = data.get("meta", {})
            items = data.get("items", [])

            total = meta.get("total", 0)
            pages = meta.get("pages", 0)

            logger.info(
                "VkusvillApi: page %d/%d, %d items (total: %d)",
                page_num, pages, len(items), total,
            )

            if not items:
                break

            for item in items:
                try:
                    sku = str(item.get("xml_id") or item.get("id", ""))
                    if not sku:
                        continue

                    raw_name = item.get("name", "")
                    if not raw_name:
                        continue

                    # Clean HTML entities from name
                    raw_name = raw_name.replace("&nbsp;", " ")

                    price_data = item.get("price", {}) or {}
                    price = price_data.get("current")
                    if price is None:
                        continue
                    price = float(price)

                    currency = price_data.get("currency", "RUB")
                    old_price = price_data.get("old")
                    is_promo = old_price is not None and float(old_price) > price

                    url = item.get("url", "")
                    unit = item.get("unit", "")
                    rating = item.get("rating", {}) or {}

                    parsed = ParsedPrice(
                        external_sku=sku,
                        raw_name=raw_name,
                        store_id=None,
                        price=price,
                        search_query=query,
                        city=city,
                        currency=currency,
                        is_promo=is_promo,
                        source_url=url,
                        raw_attributes={
                            "unit": unit,
                            "rating_average": rating.get("average"),
                            "rating_count": rating.get("count"),
                            "old_price": old_price,
                            "discount_percent": price_data.get("discount_percent"),
                            "source": "vkusvill_mcp_api",
                        },
                    )
                    batch.append(parsed)

                    if len(batch) >= self._batch_size:
                        total_saved += await self._bulk_upsert(chain_id, batch)
                        batch.clear()

                except Exception as exc:
                    logger.warning("Error processing item: %s", exc)
                    continue

            # Stop if we've reached the last page
            if page_num >= pages:
                break

            await asyncio.sleep(0.5)  # Rate limiting between pages

        if batch:
            total_saved += await self._bulk_upsert(chain_id, batch)
            batch.clear()

        logger.info("VkusvillApi search %r: saved %d items", query, total_saved)
        return total_saved

    # ------------------------------------------------------------------
    # Entrypoint for orchestrator
    # ------------------------------------------------------------------

    async def parse_catalog(self, search_query: str, city: str = ""):
        """On-demand поиск для orchestrator."""
        saved = await self.search_products(search_query, city)
        if saved == 0:
            yield {"type": "no_results", "query": search_query}
        else:
            yield {"type": "search_complete", "saved": saved, "query": search_query}