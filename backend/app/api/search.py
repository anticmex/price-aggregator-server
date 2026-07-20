from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Query, HTTPException
from sqlalchemy import select, func

from app.core.database import get_db, async_session
from app.models.retail import (
    RetailerProduct,
    ProductPrice,
    RetailChain,
    SearchSession,
    ParsingAttempt,
    ParsingStatus,
    ApiSyncStatus,
    City,
)
from app.services.orchestrator import ParserOrchestrator

logger = logging.getLogger(__name__)
router = APIRouter()

STALENESS_HOURS = 6


STALENESS_HOURS = 6


# Семафор: максимум 2 Chrome-парсера одновременно (RAM-бюджет 4 GB).
# Ашан (retailer_id=2) — HTTP-only, семафор не нужен.
_CHROME_SEMAPHORE = asyncio.Semaphore(1)


async def _launch_with_semaphore(retailer_id: int, orchestrator: ParserOrchestrator, **kwargs) -> None:
    """Запускает парсер с семафором для Chrome-парсеров (RAM 4 GB, макс 2 Chrome)."""
    kwargs["retailer_id"] = retailer_id
    if retailer_id == 2:  # Ашан — HTTP-only, семафор не нужен
        await orchestrator.run_search(**kwargs)
        return
    # Chrome-парсеры: ограничиваем concurrency
    async with _CHROME_SEMAPHORE:
        await orchestrator.run_search(**kwargs)


def normalize(s: str) -> str:
    return s.strip().lower().replace("\u2011", "-").replace("\u00ad", "-")


# ---------------------------------------------------------------------------
# Разрешение merchant_id для Ашана
# ---------------------------------------------------------------------------

async def _resolve_auchan_merchant_id(db, norm_city: str) -> Optional[str]:
    """Ищет auchan_merchant_id. Robust: ilike fallback если точное совпадение не найдено."""
    result = await db.execute(
        select(City.auchan_merchant_id).where(
            func.lower(City.name) == norm_city,
            City.is_active == True,
        )
    )
    mid = result.scalar_one_or_none()
    if mid:
        return mid

    alt_city = norm_city.replace("-", " ")
    result = await db.execute(
        select(City.auchan_merchant_id).where(
            func.lower(City.name) == alt_city,
            City.is_active == True,
        )
    )
    mid = result.scalar_one_or_none()
    if mid:
        return mid

    result = await db.execute(
        select(City.auchan_merchant_id).where(
            City.name.ilike(f"%{norm_city}%"),
            City.is_active == True,
        )
    )
    mid = result.scalar_one_or_none()
    if mid:
        logger.info("City resolved via ilike: %r -> %s", norm_city, mid)
        return mid

    logger.warning("City NOT resolved: %r", norm_city)
    return None


# ---------------------------------------------------------------------------
# Проверка данных для API-магазинов (Ашан)
# ---------------------------------------------------------------------------

async def _auchan_data_exists(db, merchant_id: str) -> bool:
    """Есть ли вообще товары Ашана для этого merchant_id."""
    cnt = await db.scalar(
        select(func.count(RetailerProduct.id)).where(
            RetailerProduct.chain_id == 2,
            RetailerProduct.raw_attributes["merchant_id"].as_string() == merchant_id,
        )
    )
    return cnt > 0


async def _auchan_is_fresh(db, merchant_id: str) -> bool:
    """Свежие ли данные Ашана (любые товары) для этого merchant_id."""
    cutoff = datetime.utcnow() - timedelta(hours=STALENESS_HOURS)
    cnt = await db.scalar(
        select(func.count(ProductPrice.id))
        .join(RetailerProduct, ProductPrice.retailer_product_id == RetailerProduct.id)
        .where(
            RetailerProduct.chain_id == 2,
            RetailerProduct.raw_attributes["merchant_id"].as_string() == merchant_id,
            ProductPrice.scanned_at >= cutoff,
        )
    )
    return cnt > 0


async def _auchan_has_fresh_for_query(db, query: str, merchant_id: str) -> bool:
    """Есть ли свежие данные Ашана для конкретного запроса."""
    cutoff = datetime.utcnow() - timedelta(hours=STALENESS_HOURS)
    norm_q = normalize(query)
    pattern = f"%{norm_q}%"
    cnt = await db.scalar(
        select(func.count(ProductPrice.id))
        .join(RetailerProduct, ProductPrice.retailer_product_id == RetailerProduct.id)
        .where(
            RetailerProduct.chain_id == 2,
            RetailerProduct.raw_attributes["merchant_id"].as_string() == merchant_id,
            RetailerProduct.raw_name.ilike(pattern),
            ProductPrice.scanned_at >= cutoff,
        )
    )
    return cnt > 0


# ---------------------------------------------------------------------------
# Группировка строк цен
# ---------------------------------------------------------------------------

def _group_price_rows(
    rows: list[tuple],
    limit: Optional[int] = None,
) -> list[dict]:
    # FastAPI Query(None) может прийти как объект Query
    if limit is not None and not isinstance(limit, int):
        limit = None

    grouped: dict[str, dict] = {}
    for raw_name, chain_name, price, source_url, image_url, product_key in rows:
        key = product_key if product_key else raw_name
        if key not in grouped:
            grouped[key] = {
                "name": raw_name,
                "min_price": price,
                "shops": [],
                "image_url": image_url,
                "product_key": key,
            }

        existing = next(
            (s for s in grouped[key]["shops"] if s["chain_name"] == chain_name), None
        )
        if existing is None:
            grouped[key]["shops"].append(
                {
                    "chain_name": chain_name,
                    "price": float(price),
                    "source_url": source_url or "",
                }
            )
        elif price < existing["price"]:
            existing["price"] = float(price)
            existing["source_url"] = source_url or ""

        if price < grouped[key]["min_price"]:
            grouped[key]["min_price"] = price
        if image_url and not grouped[key]["image_url"]:
            grouped[key]["image_url"] = image_url

    results = list(grouped.values())
    results.sort(key=lambda x: x["min_price"])
    if limit:
        results = results[:limit]
    return results


# ---------------------------------------------------------------------------
# Сессии
# ---------------------------------------------------------------------------

async def has_attempt_for_session(db, session_id: int, retailer_id: int) -> bool:
    """Проверяет, есть ли уже попытка парсинга для этого ритейлера в сессии."""
    cnt = await db.scalar(
        select(func.count(ParsingAttempt.id)).where(
            ParsingAttempt.session_id == session_id,
            ParsingAttempt.retailer_id == retailer_id,
        )
    )
    return cnt > 0


async def get_or_create_search_session(city: str, address: str, query: str) -> int:
    async with async_session() as db:
        five_min_ago = datetime.utcnow() - timedelta(minutes=5)
        stmt = (
            select(SearchSession)
            .where(
                SearchSession.city == city,
                SearchSession.address == address,
                SearchSession.search_query == query,
                SearchSession.created_at >= five_min_ago,
            )
            .order_by(SearchSession.created_at.desc())
        )
        result = await db.execute(stmt)
        session = result.scalar_one_or_none()
        if session:
            return session.id
        new_session = SearchSession(city=city, address=address, search_query=query)
        db.add(new_session)
        await db.commit()
        await db.refresh(new_session)
        return new_session.id


# ---------------------------------------------------------------------------
# Проверка свежести для браузерных магазинов
# ---------------------------------------------------------------------------

async def check_freshness_for_retailer(
    db, query: str, city: str, chain_id: int
) -> bool:
    """Проверяет свежесть данных для браузерного ритейлера."""
    cutoff = datetime.utcnow() - timedelta(hours=STALENESS_HOURS)
    cnt = await db.scalar(
        select(func.count(ProductPrice.id))
        .join(RetailerProduct, ProductPrice.retailer_product_id == RetailerProduct.id)
        .where(
            RetailerProduct.search_query == query,
            RetailerProduct.city == city,
            RetailerProduct.chain_id == chain_id,
            ProductPrice.scanned_at >= cutoff,
        )
    )
    return cnt > 0


# ---------------------------------------------------------------------------
# Получение результатов: браузерные магазины (исключаем Ашан — он отдельно)
# ---------------------------------------------------------------------------

async def get_cached_results(
    db, query: str, city: str, limit: Optional[int]
) -> list[dict]:
    norm_q = normalize(query)
    norm_city = normalize(city)
    cutoff = datetime.utcnow() - timedelta(hours=STALENESS_HOURS)

    # Используем DISTINCT ON чтобы гарантировать один товар — одна строка
    # даже если у товара несколько записей в product_prices.
    # Берём самую свежую цену (ORDER BY scanned_at DESC).
    stmt = (
        select(
            RetailerProduct.raw_name,
            RetailChain.name.label("chain_name"),
            ProductPrice.price,
            ProductPrice.source_url,
            RetailerProduct.image_url,
            RetailerProduct.product_key,
        )
        .distinct(RetailerProduct.id)
        .join(ProductPrice, RetailerProduct.id == ProductPrice.retailer_product_id)
        .join(RetailChain, RetailerProduct.chain_id == RetailChain.id)
        .where(
            func.lower(RetailerProduct.search_query) == norm_q,
            func.lower(RetailerProduct.city) == norm_city,
            RetailerProduct.chain_id != 2,  # Ашан обрабатывается отдельно
            ProductPrice.scanned_at >= cutoff,
        )
        .order_by(RetailerProduct.id, ProductPrice.scanned_at.desc())
    )
    result = await db.execute(stmt)
    rows = result.all()
    return _group_price_rows(rows, limit)


# ---------------------------------------------------------------------------
# Получение результатов: Ашан (по подстроке, не по search_query)
# ---------------------------------------------------------------------------

async def get_auchan_results(
    db, query: str, merchant_id: str, limit: Optional[int]
) -> list[dict]:
    norm_q = normalize(query)
    cutoff = datetime.utcnow() - timedelta(hours=STALENESS_HOURS)
    pattern = f"%{norm_q}%"

    # DISTINCT ON: один товар — одна строка, берём последнюю по времени цену
    stmt = (
        select(
            RetailerProduct.raw_name,
            RetailChain.name.label("chain_name"),
            ProductPrice.price,
            ProductPrice.source_url,
            RetailerProduct.image_url,
            RetailerProduct.product_key,
        )
        .distinct(RetailerProduct.id)
        .join(ProductPrice, RetailerProduct.id == ProductPrice.retailer_product_id)
        .join(RetailChain, RetailerProduct.chain_id == RetailChain.id)
        .where(
            RetailerProduct.chain_id == 2,
            RetailerProduct.raw_attributes["merchant_id"].as_string() == merchant_id,
            RetailerProduct.raw_name.ilike(pattern),
            ProductPrice.scanned_at >= cutoff,
        )
        .order_by(RetailerProduct.id, ProductPrice.scanned_at.desc())
    )
    result = await db.execute(stmt)
    rows = result.all()
    return _group_price_rows(rows, limit)


# ---------------------------------------------------------------------------
# Роут: быстрый поиск (теперь с on-demand запуском всех парсеров)
# ---------------------------------------------------------------------------

@router.get("/api/search")
async def search(
    q: str = Query(..., min_length=2),
    city: str = Query(...),
    address: str = Query(""),
    limit: Optional[int] = Query(None),
    local_only: bool = Query(False),
    force: bool = Query(False),
):
    norm_q = normalize(q)
    norm_city = normalize(city)
    norm_address = address.strip()
    logger.info("Search: q=%r city=%r address=%r", q, city, norm_address)

    async with async_session() as db:
        retailers = await db.execute(
            select(RetailChain).where(RetailChain.is_active == True)
        )
        retailers = retailers.scalars().all()

        pending_retailers: list[str] = []
        orchestrator = ParserOrchestrator()
        session_id = None

        for retailer in retailers:
            if local_only:
                continue

            if retailer.id == 1:  # Перекрёсток — гибридный парсер (Chrome + API JSON)
                fresh = await check_freshness_for_retailer(db, norm_q, norm_city, retailer.id)
                if fresh and not force:
                    continue

                if not norm_address:
                    continue

                if session_id is None:
                    session_id = await get_or_create_search_session(norm_city, norm_address, norm_q)

                # Защита от дублирования: если уже есть попытка — пропускаем
                already_has_attempt = await has_attempt_for_session(db, session_id, 1)
                if already_has_attempt:
                    logger.info("Search: retailer=1 already has attempt in session=%d, skipping", session_id)
                    continue

                new_attempt = ParsingAttempt(
                    session_id=session_id,
                    retailer_id=1,
                    status=ParsingStatus.PENDING,
                    retry_count=0,
                )
                db.add(new_attempt)
                await db.commit()
                await db.refresh(new_attempt)
                asyncio.create_task(
                    _launch_with_semaphore(
                        1,
                        orchestrator,
                        attempt_id=new_attempt.id,
                        city=norm_city,
                        address=norm_address,
                        query=norm_q,
                    )
                )
                pending_retailers.append(retailer.parser_type)


            elif retailer.id == 2:  # Ашан
                merchant_id = await _resolve_auchan_merchant_id(db, norm_city)
                if not merchant_id:
                    continue

                fresh = await check_freshness_for_retailer(db, norm_q, norm_city, retailer.id)
                if fresh and not force:
                    continue

                if not norm_address:
                    continue

                if session_id is None:
                    session_id = await get_or_create_search_session(norm_city, norm_address, norm_q)

                # Защита от дублирования: если уже есть попытка — пропускаем
                already_has_attempt = await has_attempt_for_session(db, session_id, 2)
                if already_has_attempt:
                    logger.info("Search: retailer=2 already has attempt in session=%d, skipping", session_id)
                    continue

                new_attempt = ParsingAttempt(
                    session_id=session_id,
                    retailer_id=2,
                    status=ParsingStatus.PENDING,
                    retry_count=0,
                )
                db.add(new_attempt)
                await db.commit()
                await db.refresh(new_attempt)
                asyncio.create_task(
                    _launch_with_semaphore(
                        2,
                        orchestrator,
                        attempt_id=new_attempt.id,
                        city=norm_city,
                        address=norm_address,
                        query=norm_q,
                    )
                )
                pending_retailers.append(retailer.parser_type)

            elif retailer.id == 3:  # О'КЕЙ — гибридный Chrome+DOM
                fresh = await check_freshness_for_retailer(db, norm_q, norm_city, retailer.id)
                if fresh and not force:
                    continue

                if not norm_address:
                    continue

                if session_id is None:
                    session_id = await get_or_create_search_session(norm_city, norm_address, norm_q)

                already_has_attempt = await has_attempt_for_session(db, session_id, 3)
                if already_has_attempt:
                    logger.info("Search: retailer=3 already has attempt in session=%d, skipping", session_id)
                    continue

                new_attempt = ParsingAttempt(
                    session_id=session_id,
                    retailer_id=3,
                    status=ParsingStatus.PENDING,
                    retry_count=0,
                )
                db.add(new_attempt)
                await db.commit()
                await db.refresh(new_attempt)
                asyncio.create_task(
                    _launch_with_semaphore(
                        3,
                        orchestrator,
                        attempt_id=new_attempt.id,
                        city=norm_city,
                        address=norm_address,
                        query=norm_q,
                    )
                )
                pending_retailers.append(retailer.parser_type)

            elif retailer.id == 4:  # Лента — Chrome CDP
                fresh = await check_freshness_for_retailer(db, norm_q, norm_city, retailer.id)
                if fresh and not force:
                    continue

                if not norm_address:
                    continue

                if session_id is None:
                    session_id = await get_or_create_search_session(norm_city, norm_address, norm_q)

                already_has_attempt = await has_attempt_for_session(db, session_id, 4)
                if already_has_attempt:
                    logger.info("Search: retailer=4 already has attempt in session=%d, skipping", session_id)
                    continue

                new_attempt = ParsingAttempt(
                    session_id=session_id,
                    retailer_id=4,
                    status=ParsingStatus.PENDING,
                    retry_count=0,
                )
                db.add(new_attempt)
                await db.commit()
                await db.refresh(new_attempt)
                asyncio.create_task(
                    _launch_with_semaphore(
                        4,
                        orchestrator,
                        attempt_id=new_attempt.id,
                        city=norm_city,
                        address=norm_address,
                        query=norm_q,
                    )
                )
                pending_retailers.append(retailer.parser_type)

            elif retailer.id == 5:  # ВкусВилл — гибрид Chrome+MCP
                fresh = await check_freshness_for_retailer(db, norm_q, norm_city, retailer.id)
                if fresh and not force:
                    continue

                if not norm_address:
                    continue

                if session_id is None:
                    session_id = await get_or_create_search_session(norm_city, norm_address, norm_q)

                already_has_attempt = await has_attempt_for_session(db, session_id, 5)
                if already_has_attempt:
                    logger.info("Search: retailer=5 already has attempt in session=%d, skipping", session_id)
                    continue

                new_attempt = ParsingAttempt(
                    session_id=session_id,
                    retailer_id=5,
                    status=ParsingStatus.PENDING,
                    retry_count=0,
                )
                db.add(new_attempt)
                await db.commit()
                await db.refresh(new_attempt)
                asyncio.create_task(
                    _launch_with_semaphore(
                        5,
                        orchestrator,
                        attempt_id=new_attempt.id,
                        city=norm_city,
                        address=norm_address,
                        query=norm_q,
                    )
                )
                pending_retailers.append(retailer.parser_type)

        # --- Собираем результаты из БД ---
        auchan_results = []
        merchant_id = await _resolve_auchan_merchant_id(db, norm_city)
        if merchant_id:
            auchan_results = await get_auchan_results(db, norm_q, merchant_id, limit)

        browser_results = await get_cached_results(db, norm_q, norm_city, limit)
        all_results = auchan_results + browser_results
        all_results.sort(key=lambda x: x["min_price"])
        if limit is not None and isinstance(limit, int):
            all_results = all_results[:limit]

        if pending_retailers:
            return {
                "status": "no_data",
                "query": q,
                "city": city,
                "total": len(all_results),
                "results": all_results,
                "pending_retailers": pending_retailers,
                "search_session_id": session_id,
                "message": "Парсинг запущен для: " + ", ".join(pending_retailers) + ". Обновите страницу позже.",
            }

        return {
            "status": "done",
            "query": q,
            "city": city,
            "total": len(all_results),
            "results": all_results,
        }


# ---------------------------------------------------------------------------
# Роут: blocking поиск (с парсингом) — оставлен для обратной совместимости
# ---------------------------------------------------------------------------

@router.get("/api/search/blocking")
async def search_blocking(
    q: str = Query(..., min_length=2),
    city: str = Query(...),
    address: str = Query(...),
    limit: Optional[int] = Query(None),
):
    norm_q = normalize(q)
    norm_city = normalize(city)
    norm_address = address.strip()
    session_id = await get_or_create_search_session(norm_city, norm_address, norm_q)

    async with async_session() as db:
        retailers = await db.execute(
            select(RetailChain).where(RetailChain.is_active == True)
        )
        retailers = retailers.scalars().all()

        pending_retailers: list[str] = []
        orchestrator = ParserOrchestrator()

        auchan_merchant_id = await _resolve_auchan_merchant_id(db, norm_city)

        for retailer in retailers:
            if retailer.id == 2 and auchan_merchant_id:
                fresh = await check_freshness_for_retailer(
                    db, norm_q, norm_city, retailer.id
                )
                if fresh:
                    continue

                last_attempt = (
                    await db.execute(
                        select(ParsingAttempt)
                        .where(
                            ParsingAttempt.session_id == session_id,
                            ParsingAttempt.retailer_id == retailer.id,
                        )
                        .order_by(ParsingAttempt.created_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()

                need_parse = False
                if last_attempt is None:
                    need_parse = True
                elif last_attempt.status in (ParsingStatus.FAILED, ParsingStatus.CAPTCHA):
                    need_parse = True
                elif last_attempt.status in (ParsingStatus.PENDING, ParsingStatus.RUNNING):
                    pending_retailers.append(retailer.parser_type)
                    continue

                if need_parse:
                    new_attempt = ParsingAttempt(
                        session_id=session_id,
                        retailer_id=retailer.id,
                        status=ParsingStatus.PENDING,
                        retry_count=(last_attempt.retry_count + 1) if last_attempt else 0,
                    )
                    db.add(new_attempt)
                    await db.commit()
                    await db.refresh(new_attempt)

                    await asyncio.sleep(ParserOrchestrator.INTER_PARSER_DELAY_SECONDS)

                    asyncio.create_task(
                        orchestrator.run_search(
                            attempt_id=new_attempt.id,
                            retailer_id=retailer.id,
                            city=norm_city,
                            address=norm_address,
                            query=norm_q,
                        )
                    )
                    pending_retailers.append(retailer.parser_type)

            fresh = await check_freshness_for_retailer(
                db, norm_q, norm_city, retailer.id
            )
            if fresh:
                continue

            last_attempt = (
                await db.execute(
                    select(ParsingAttempt)
                    .where(
                        ParsingAttempt.session_id == session_id,
                        ParsingAttempt.retailer_id == retailer.id,
                    )
                    .order_by(ParsingAttempt.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

            need_parse = False
            if last_attempt is None:
                need_parse = True
            elif last_attempt.status in (ParsingStatus.FAILED, ParsingStatus.CAPTCHA):
                need_parse = True
            elif last_attempt.status in (ParsingStatus.PENDING, ParsingStatus.RUNNING):
                pending_retailers.append(retailer.parser_type)
                continue

            if need_parse:
                new_attempt = ParsingAttempt(
                    session_id=session_id,
                    retailer_id=retailer.id,
                    status=ParsingStatus.PENDING,
                    retry_count=(last_attempt.retry_count + 1) if last_attempt else 0,
                )
                db.add(new_attempt)
                await db.commit()
                await db.refresh(new_attempt)

                await asyncio.sleep(ParserOrchestrator.INTER_PARSER_DELAY_SECONDS)

                asyncio.create_task(
                    orchestrator.run_search(
                        attempt_id=new_attempt.id,
                        retailer_id=retailer.id,
                        city=norm_city,
                        address=norm_address,
                        query=norm_q,
                    )
                )
                pending_retailers.append(retailer.parser_type)

    async for db in get_db():
        auchan_results = []
        if auchan_merchant_id:
            auchan_results = await get_auchan_results(db, norm_q, auchan_merchant_id, limit)

        browser_results = await get_cached_results(db, norm_q, norm_city, limit)

        all_results = auchan_results + browser_results
        all_results.sort(key=lambda x: x["min_price"])
        if limit is not None and isinstance(limit, int):
            all_results = all_results[:limit]

        if pending_retailers:
            msg = "Парсинг запущен для: " + ", ".join(pending_retailers) + ". Обновите страницу позже."
        else:
            msg = "Готово"

        return {
            "query": q,
            "city": city,
            "total": len(all_results),
            "results": all_results,
            "pending_retailers": pending_retailers,
            "search_session_id": session_id,
            "message": msg,
        }


@router.get("/api/search/session/{session_id}/status")
async def get_search_session_status(session_id: int):
    async with async_session() as db:
        session_obj = await db.get(SearchSession, session_id)
        if not session_obj:
            raise HTTPException(status_code=404, detail="Сессия не найдена")

        attempts = (
            await db.execute(
                select(ParsingAttempt).where(ParsingAttempt.session_id == session_id)
            )
        ).scalars().all()

        statuses = []
        all_done = True
        for att in attempts:
            statuses.append(
                {
                    "retailer_id": att.retailer_id,
                    "status": att.status.value,
                    "error_message": att.error_message,
                    "error_type": att.error_type,
                    "retry_count": att.retry_count,
                    "updated_at": att.updated_at.isoformat(),
                }
            )
            if att.status in (ParsingStatus.PENDING, ParsingStatus.RUNNING):
                all_done = False

        return {
            "session_id": session_id,
            "city": session_obj.city,
            "address": session_obj.address,
            "search_query": session_obj.search_query,
            "created_at": session_obj.created_at.isoformat(),
            "attempts": statuses,
            "all_done": all_done,
        }