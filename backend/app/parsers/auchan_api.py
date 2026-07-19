# backend/app/parsers/auchan_api.py
"""
API-first парсер для Ашана (auchan.ru).
Чистый HTTP через httpx. RAM ~20 МБ vs ~200 МБ Chrome.
"""
from __future__ import annotations

import asyncio
import logging
import random
from typing import Any

import httpx

from app.parsers.base import BaseParser, ParsedPrice
from app.core.config import settings

logger = logging.getLogger(__name__)


class RetryAfter(Exception):
    def __init__(self, seconds: float):
        self.seconds = seconds
        super().__init__(f"Retry after {seconds}s")


class AuchanApiClient:
    def __init__(self, proxy_url: str | None = None):
        self.base_url = settings.auchan_api_base_url
        self._proxy = proxy_url
        self._client = self._build_client()

    def _build_client(self) -> httpx.AsyncClient:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": self._pick_user_agent(),
        }
        client_kwargs = {
            "base_url": self.base_url,
            "timeout": 30.0,
            "headers": headers,
        }
        if self._proxy:
            client_kwargs["proxy"] = self._proxy
        return httpx.AsyncClient(**client_kwargs)

    def _pick_user_agent(self) -> str:
        uas = settings.user_agent_list
        return random.choice(uas) if uas else (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/125.0.0.0 Safari/537.36"
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        for attempt in range(1, 4):
            try:
                resp = await self._client.request(method, path, **kwargs)
                if resp.status_code == 429:
                    retry_after = float(resp.headers.get("Retry-After", 60))
                    logger.warning("429 received, retry after %.1fs (attempt %d/3)", retry_after, attempt)
                    if attempt < 3:
                        await asyncio.sleep(retry_after)
                        await self._client.aclose()
                        self._client = self._build_client()
                        continue
                    raise RetryAfter(retry_after)
                resp.raise_for_status()
                return resp
            except (httpx.ConnectError, httpx.TimeoutException) as exc:
                logger.warning("Network error on attempt %d: %s", attempt, exc)
                if attempt < 3:
                    await asyncio.sleep(2**attempt)
                    continue
                raise
        raise RuntimeError("All retry attempts exhausted")

    async def search(self, query: str, merchant_id: str) -> dict[str, Any]:
        payload = {"query": query, "merchantId": merchant_id}
        resp = await self._request("POST", "/v1/search", json=payload)
        return resp.json()


class ProxyRotator:
    def __init__(self):
        self._proxies = settings.proxy_list
        self._strategy = settings.proxy_rotation_strategy
        self._index = 0

    def get_next(self) -> str | None:
        if not self._proxies:
            return None
        if self._strategy == "random":
            return random.choice(self._proxies)
        proxy = self._proxies[self._index % len(self._proxies)]
        self._index += 1
        return proxy


class AuchanApiParser(BaseParser):
    chain_name: str = "Ашан"
    requests_per_second: float = 3.0

    def __init__(self, db_session, chain_id: int | None = None):
        super().__init__(db_session, chain_id)
        self._proxy_rotator = ProxyRotator()
        self._api = self._create_client()
        self._merchant_id: str | None = None

    def _create_client(self) -> AuchanApiClient:
        proxy = self._proxy_rotator.get_next()
        return AuchanApiClient(proxy_url=proxy)

    async def close(self) -> None:
        await self._api.close()

    async def prepare(self, city: str, address: str | None = None) -> None:
        self._merchant_id = await self._resolve_merchant_id(city)
        logger.info("Ашан: merchant_id=%s для города %r", self._merchant_id, city)

    async def parse_catalog(self, search_query: str, city: str = "", address: str = ""):
        merchant_id = self._merchant_id or await self._resolve_merchant_id(city)
        await self._throttle()

        try:
            data = await self._with_retries(
                lambda: self._api.search(search_query, merchant_id),
                operation_name=f"search query={search_query}",
            )
        except Exception as exc:
            logger.error("Search failed for query=%r: %s", search_query, exc)
            yield {"type": "no_results", "query": search_query}
            return

        items = data.get("items", []) if isinstance(data, dict) else []
        if not items:
            yield {"type": "no_results", "query": search_query}
            return

        unique_products = {}
        for item in items:
            products = item.get("products", [])
            if isinstance(products, list):
                for p in products:
                    raw_id = p.get("id")
                    # Защита: пропускаем товары без валидного id.
                    # str(None) == "None" (truthy) — без этой проверки все товары
                    # без id получали SKU "None" и конфликтовали в БД.
                    if raw_id is None:
                        continue
                    sku = str(raw_id)
                    if sku:
                        unique_products[sku] = p

        all_products = list(unique_products.values())
        logger.info("Search %r: %d groups, %d unique products", search_query, len(items), len(all_products))

        if not all_products:
            yield {"type": "no_results", "query": search_query}
            return

        parsed_count = 0
        for product in all_products:
            try:
                raw_id = product.get("id")
                if raw_id is None:
                    continue
                sku = str(raw_id)
                slug = product.get("code", "")
                if not sku or not slug:
                    continue
                raw_name = product.get("name", "")
                if not raw_name:
                    continue

                price_raw = product.get("price", {}) or {}
                price = price_raw.get("value") if isinstance(price_raw, dict) else price_raw
                if price is None:
                    continue

                badges = product.get("badges", [])
                is_promo = any(
                    b.get("type") == "promo" or b.get("code") in ("promo", "sale", "discount")
                    for b in badges if isinstance(b, dict)
                )

                category_codes = product.get("categoryCodes", [])
                if isinstance(category_codes, list) and category_codes and isinstance(category_codes[0], dict):
                    category_codes = [c.get("code", "") for c in category_codes]

                image_url = product.get("imageUrl", "")
                brand_name = product.get("brandName", "")

                parsed = ParsedPrice(
                    external_sku=sku,
                    raw_name=raw_name,
                    store_id="",
                    price=float(price),
                    search_query=search_query,
                    city=city,
                    currency="RUB",
                    is_promo=is_promo,
                    source_url=f"{self._api.base_url}/product/{slug}/" if slug else "",
                    raw_attributes={
                        "image_url": image_url,
                        "merchant_id": merchant_id,
                        "brand_name": brand_name,
                        "category_codes": category_codes,
                        "search_endpoint": "v1/search",
                        "source": "text_search",
                        "slug": slug,
                    },
                )
                parsed_count += 1
                yield {"type": "product", "data": parsed}

            except Exception as exc:
                logger.warning("Error processing search result: %s", exc)
                continue

        yield {"type": "search_complete", "saved": parsed_count, "query": search_query}

    async def _resolve_merchant_id(self, city: str) -> str:
        from sqlalchemy import select
        from app.models.retail import City

        if not city:
            return "1"

        result = await self._db.execute(
            select(City.auchan_merchant_id).where(
                City.name.ilike(city),
                City.is_active == True,
            )
        )
        merchant_id = result.scalar_one_or_none()
        if merchant_id is None:
            raise ValueError(f"Ашан не работает в городе {city!r}")
        return merchant_id