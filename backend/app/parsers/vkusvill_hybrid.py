"""
Гибридный парсер ВкусВилла v2: Оптимизированный.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import AsyncGenerator
from uuid import uuid4

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.core.database import async_session
from app.core.product_normalizer import normalizer
from app.models.retail import ProductPrice, RetailerProduct
from app.parsers.base import BaseParser, ParsedPrice
from app.parsers.browser_manager import BrowserManager
from app.parsers.vkusvill_chrome import VkusvillChromeParser

logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)

MCP_URL = "https://mcp001.vkusvill.ru/mcp"
_CACHE_TTL_SECONDS = 86400

_BAD_IMAGE_PATTERNS = [
    re.compile(r"no[-_]?image", re.IGNORECASE),
    re.compile(r"placeholder", re.IGNORECASE),
    re.compile(r"stub\.", re.IGNORECASE),
]


def _is_valid_image_url(url: str | None) -> bool:
    if not url or not url.strip():
        return False
    url = url.strip()
    if url.startswith("/") and not url.startswith("//"):
        return True
    for pattern in _BAD_IMAGE_PATTERNS:
        if pattern.search(url):
            return False
    return True


def _normalize_image_url(url: str | None) -> str:
    if not url:
        return ""
    url = url.strip()
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("/"):
        return "https://vkusvill.ru" + url
    return url


class VkusvillHybridParser(VkusvillChromeParser):
    chain_name: str = "ВкусВилл"
    requests_per_second: float = 2.0
    _batch_size: int = 50
    _max_items: int = 50
    _api_concurrency: int = 8
    _api_timeout: float = 15.0

    def __init__(self, db_session, chain_id: int | None = None):
        BaseParser.__init__(self, db_session, chain_id)

        self._profile_dir = str(
            Path(__file__).resolve().parent.parent.parent / "chrome_profiles" / "vkusvill"
        )
        Path(self._profile_dir).mkdir(parents=True, exist_ok=True)

        self._browser_mgr = BrowserManager(
            port=None,
            profile_dir=self._profile_dir,
            incognito=False,
            proxy="http://172.18.0.1:18082",
            base_url=self.base_url,
            blocked_resources=["image", "media", "font"],
        )
        self._http: httpx.AsyncClient | None = None

    def _address_cache_path(self) -> Path:
        return Path(self._profile_dir) / "address_cache.json"

    def _load_address_cache(self) -> dict | None:
        cache_path = self._address_cache_path()
        if not cache_path.exists():
            return None
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    def _save_address_cache(self, city: str, address: str) -> None:
        cache_path = self._address_cache_path()
        try:
            cache_path.write_text(
                json.dumps(
                    {
                        "city": city,
                        "address": address,
                        "timestamp": datetime.utcnow().isoformat(),
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning("VkusvillHybrid: не удалось сохранить кеш адреса: %s", exc)

    async def prepare(self, city: str, address: str | None = None) -> None:
        if not address:
            return
        cache = self._load_address_cache()
        if cache:
            cached_city = cache.get("city", "")
            cached_address = cache.get("address", "")
            cached_time_str = cache.get("timestamp", "")
            if cached_city == city and cached_address == address:
                try:
                    cached_time = datetime.fromisoformat(cached_time_str)
                    age = (datetime.utcnow() - cached_time).total_seconds()
                    if age < _CACHE_TTL_SECONDS:
                        logger.info(
                            "VkusvillHybrid: адрес совпадает с кешем (age=%.0fh), skip prepare",
                            age / 3600,
                        )
                        return
                except Exception:
                    pass

        logger.info("VkusvillHybrid: адрес изменился, сбрасываем профиль Chrome")
        await self._browser_mgr.stop()

        if Path(self._profile_dir).exists():
            shutil.rmtree(self._profile_dir, ignore_errors=True)
        Path(self._profile_dir).mkdir(parents=True, exist_ok=True)

        await super().prepare_delivery(city, address)
        self._save_address_cache(city, address)

    async def _get_http(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                timeout=self._api_timeout,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Origin": "https://vkusvill.ru",
                    "Referer": "https://vkusvill.ru/",
                },
            )
        return self._http

    async def _extract_products_from_dom(self, page, search_query: str) -> list[dict]:
        from urllib.parse import quote

        encoded_query = quote(search_query)
        search_url = f"{self.base_url}/search/?isComplete=0&type=products&q={encoded_query}"
        logger.info("ВкусВилл-гибрид: переход на %s", search_url)

        await page.goto(search_url, wait_until="domcontentloaded", timeout=15000)
        await asyncio.sleep(2)

        no_results_selectors = [
            'text="Ничего не найдено"',
            'text="По вашему запросу ничего не найдено"',
            '.VV_EmptySearch',
        ]
        for selector in no_results_selectors:
            if await page.locator(selector).count() > 0:
                if await page.locator(selector).first.is_visible():
                    logger.info("ВкусВилл-гибрид: товаров не найдено по '%s'", search_query)
                    return []

        try:
            await page.wait_for_selector('.ProductCard', timeout=8000)
        except Exception:
            logger.warning("ВкусВилл-гибрид: карточки не появились")
            return []

        seen_skus: set[str] = set()
        products: list[dict] = []

        while len(products) < self._max_items:
            batch = await page.evaluate(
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
                                const text = priceEl.innerText.replace(/\\s/g,'').replace(/\\xa0/g,'');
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
                        let image = '';
                        if (imgEl) {
                            image = imgEl.src || imgEl.getAttribute('data-src') || '';
                        }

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

            new_count = 0
            for prod in batch:
                if prod["sku"] in seen_skus:
                    continue
                seen_skus.add(prod["sku"])
                products.append(prod)
                new_count += 1

            logger.info(
                "ВкусВилл-гибрид: батч %d новых, всего %d/%d",
                new_count,
                len(products),
                self._max_items,
            )

            if len(products) >= self._max_items:
                break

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
                    await page.wait_for_timeout(500)
                    curr_count = await page.evaluate(
                        "document.querySelectorAll('.ProductCard').length"
                    )
                    if curr_count > prev_count:
                        loaded = True
                        break
                if not loaded:
                    logger.warning("ВкусВилл-гибрид: новые карточки не загрузились")
                    break
            else:
                prev_height = await page.evaluate("document.body.scrollHeight")
                await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                await asyncio.sleep(1)
                new_height = await page.evaluate("document.body.scrollHeight")
                if new_height <= prev_height:
                    break

        logger.info("ВкусВилл-гибрид: извлечено %d товаров из DOM", len(products))
        return products[: self._max_items]

    async def _mcp_product_details(self, xml_id: int | str) -> dict | None:
        payload = {
            "jsonrpc": "2.0",
            "id": "1",
            "method": "tools/call",
            "params": {
                "name": "vkusvill_product_details",
                "arguments": {"id": int(xml_id)}
            }
        }

        http = await self._get_http()
        try:
            resp = await http.post(MCP_URL, json=payload)
            resp.raise_for_status()
            data = resp.json()

            if "error" in data:
                logger.warning("Vkusvill MCP error for id=%s: %s", xml_id, data["error"])
                return None

            content = data.get("result", {}).get("content", [])
            if not content:
                return None

            text = content[0].get("text", "{}")
            return json.loads(text)
        except Exception as exc:
            logger.warning("Vkusvill MCP request failed for id=%s: %s", xml_id, exc)
            return None

    async def _enrich_with_api(self, dom_products: list[dict], semaphore: asyncio.Semaphore) -> list[ParsedPrice]:
        async def enrich_one(dom_prod: dict) -> ParsedPrice:
            xml_id = dom_prod["sku"]
            dom_image = _normalize_image_url(dom_prod.get("image", ""))
            dom_url = dom_prod.get("url", "")
            dom_price = dom_prod["price"]
            dom_name = dom_prod["name"]
            dom_rating = dom_prod.get("rating", "")

            api_image = ""
            api_rating = {}
            api_old_price = None
            api_discount = None

            async with semaphore:
                detail = await self._mcp_product_details(xml_id)
                if detail:
                    data = detail.get("data", {})
                    if data:
                        images = data.get("images", [])
                        if images:
                            first = images[0]
                            if isinstance(first, dict):
                                api_image = (
                                    first.get("medium", "")
                                    or first.get("small", "")
                                    or first.get("large", "")
                                )
                            elif isinstance(first, str):
                                api_image = first

                        api_image = _normalize_image_url(api_image)

                        rating = data.get("rating", {}) or {}
                        if rating:
                            api_rating = rating

                        price_data = data.get("price", {}) or {}
                        api_old_price = price_data.get("old")
                        api_discount = price_data.get("discount_percent")

            final_image = ""
            if _is_valid_image_url(api_image):
                final_image = api_image
            elif _is_valid_image_url(dom_image):
                final_image = dom_image

            is_promo = api_old_price is not None and float(api_old_price) > dom_price

            return ParsedPrice(
                external_sku=str(xml_id),
                raw_name=dom_name,
                store_id=None,
                price=dom_price,
                search_query="",
                city="",
                currency="RUB",
                is_promo=is_promo,
                source_url=dom_url,
                raw_attributes={
                    "image_url": final_image,
                    "rating_average": api_rating.get("average") if api_rating else None,
                    "rating_count": api_rating.get("count") if api_rating else None,
                    "old_price": api_old_price,
                    "discount_percent": api_discount,
                    "dom_image": dom_image,
                    "source": "vkusvill_hybrid",
                },
            )

        tasks = [enrich_one(p) for p in dom_products]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        parsed = []
        for r in results:
            if isinstance(r, ParsedPrice):
                parsed.append(r)
            elif isinstance(r, Exception):
                logger.warning("Enrich exception: %s", r)

        with_photo = sum(1 for p in parsed if p.raw_attributes and p.raw_attributes.get("image_url"))
        logger.info(
            "ВкусВилл-гибрид: обогащено %d/%d, с фото %d",
            len(parsed),
            len(dom_products),
            with_photo,
        )
        return parsed

    async def _bulk_upsert(self, chain_id: int, batch: list[ParsedPrice], search_query: str, city: str) -> int:
        if not batch:
            return 0

        if not normalizer._loaded:
            await normalizer.initialize(async_session)

        for item in batch:
            item.search_query = search_query
            item.city = city

        saved = 0
        async with async_session() as db:
            try:
                now = datetime.utcnow()

                product_values = []
                for parsed in batch:
                    product_key, norm_fields = normalizer.compute_product_key(parsed.raw_name)
                    image_url = parsed.raw_attributes.get("image_url", "") if parsed.raw_attributes else ""

                    product_values.append({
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
                    })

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

                # --- Защита от дублей: проверяем последние цены перед вставкой ---
                rp_ids = list(sku_to_id.values())
                last_prices_result = await db.execute(
                    select(
                        ProductPrice.retailer_product_id,
                        ProductPrice.price,
                        ProductPrice.is_promo,
                        ProductPrice.in_stock,
                    )
                    .distinct(ProductPrice.retailer_product_id)
                    .where(ProductPrice.retailer_product_id.in_(rp_ids))
                    .order_by(
                        ProductPrice.retailer_product_id,
                        ProductPrice.scanned_at.desc(),
                    )
                )
                last_prices = {
                    row.retailer_product_id: row
                    for row in last_prices_result.all()
                }

                price_values = []
                for parsed in batch:
                    rp_id = sku_to_id.get(parsed.external_sku)
                    if not rp_id:
                        continue

                    last = last_prices.get(rp_id)
                    if (
                        last is not None
                        and last.price == parsed.price
                        and last.is_promo == parsed.is_promo
                        and last.in_stock is True
                    ):
                        # Цена не изменилась — пропускаем, не плодим дубли
                        continue

                    price_values.append({
                        "id": uuid4(),
                        "retailer_product_id": rp_id,
                        "store_id": None,
                        "price": parsed.price,
                        "currency": parsed.currency,
                        "is_promo": parsed.is_promo,
                        "in_stock": True,
                        "source_url": parsed.source_url,
                        "scanned_at": now,
                    })

                if price_values:
                    await db.execute(insert(ProductPrice).values(price_values))
                    await db.commit()
                    saved = len(price_values)
                    logger.debug("VkusvillHybrid: committed %d new price records", saved)
                else:
                    logger.debug("VkusvillHybrid: all prices unchanged, no new records")

            except Exception as exc:
                logger.exception("VkusvillHybrid bulk upsert failed: %s", exc)
                await db.rollback()

        return saved

    async def search_products(self, query: str, city: str = "", address: str = "") -> int:
        chain_id = await self._resolve_chain_id()
        await self._throttle()

        page = await self._browser_mgr.start()
        if page.url in ("about:blank", "chrome://newtab/"):
            await page.goto(self.base_url, wait_until="domcontentloaded", timeout=10000)
            await asyncio.sleep(1)

        dom_products = await self._extract_products_from_dom(page, query)
        if not dom_products:
            await self._browser_mgr.stop()
            return 0

        semaphore = asyncio.Semaphore(self._api_concurrency)
        parsed_items = await self._enrich_with_api(dom_products, semaphore)
        await self._browser_mgr.stop()

        total_saved = await self._bulk_upsert(chain_id, parsed_items, query, city)
        logger.info("ВкусВилл-гибрид search %r: saved %d items", query, total_saved)
        return total_saved

    async def parse_catalog(self, search_query: str, city: str = "", address: str = "") -> AsyncGenerator[dict, None]:
        chain_id = await self._resolve_chain_id()
        await self._throttle()

        page = await self._browser_mgr.start()
        if page.url in ("about:blank", "chrome://newtab/"):
            await page.goto(self.base_url, wait_until="domcontentloaded", timeout=10000)
            await asyncio.sleep(1)

        dom_products = await self._extract_products_from_dom(page, search_query)

        if not dom_products:
            yield {"type": "no_results", "query": search_query}
            await self._browser_mgr.stop()
            return

        semaphore = asyncio.Semaphore(self._api_concurrency)
        parsed_items = await self._enrich_with_api(dom_products, semaphore)
        await self._browser_mgr.stop()

        for item in parsed_items:
            item.search_query = search_query
            item.city = city
            yield {"type": "product", "data": item}

        yield {"type": "search_complete", "saved": len(parsed_items), "query": search_query}

    async def close(self) -> None:
        if self._http:
            await self._http.aclose()
            self._http = None
        await self._browser_mgr.stop()
        logger.info("ВкусВилл-гибрид: ресурсы освобождены")