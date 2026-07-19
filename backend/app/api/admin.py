"""
API для администрирования парсеров.
Просмотр paused-задач, ручной резолв капчи, статус очередей.
Добавлены эндпоинты для работы с SearchSession и ParsingAttempt.
"""
import json
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select

from app.core.redis_queue import get_redis_queue
from app.models.retail import ParsingAttempt, ParsingStatus, SearchSession
from app.api.search import run_single_parser

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin", tags=["admin"])

PAUSED_QUEUE = "parser:paused"
RESOLVED_KEY_PREFIX = "captcha:resolved:"


async def log_activity(action: str, details: str = "", client_ip: str = ""):
    """Записать действие в лог (Redis)."""
    try:
        queue = await get_redis_queue()
        entry = {
            "action": action,
            "details": details,
            "ip": client_ip,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        await queue._redis.lpush("admin:activity_log", json.dumps(entry, ensure_ascii=False))
        await queue._redis.ltrim("admin:activity_log", 0, 99)
    except Exception:
        pass


@router.get("/paused-tasks")
async def get_paused_tasks():
    """Список задач, ожидающих ручного прохода капчи (старая очередь)."""
    queue = await get_redis_queue()
    redis = queue._redis
    raw_tasks = await redis.lrange(PAUSED_QUEUE, 0, -1)
    tasks = []
    for raw in raw_tasks:
        try:
            task = json.loads(raw)
            tasks.append({
                "chain_id": task.get("chain_id"),
                "parser_type": task.get("parser_type"),
                "url": task.get("url"),
                "store_id": task.get("store_id"),
                "captcha_type": task.get("captcha_type"),
                "captcha_evidence": task.get("captcha_evidence"),
                "paused_at": task.get("paused_at"),
            })
        except json.JSONDecodeError:
            logger.warning("Битые данные в paused-очереди")
            continue
    return {"count": len(tasks), "tasks": tasks}


@router.post("/resolve-captcha/{parser_type}")
async def resolve_captcha_legacy(parser_type: str, request: Request):
    """Старый метод: сигнал, что админ прошёл капчу в браузере."""
    if not parser_type.strip():
        raise HTTPException(status_code=400, detail="parser_type обязателен")
    queue = await get_redis_queue()
    key = RESOLVED_KEY_PREFIX + parser_type.strip().lower()
    await queue._redis.setex(key, 60, "1")
    await log_activity("resolve_captcha", f"parser={parser_type}", client_ip=request.client.host if request.client else "")
    logger.info("Сигнал резолва капчи: %s", parser_type)
    return {
        "status": "ok",
        "message": f"Сигнал 'капча пройдена' отправлен для {parser_type}",
        "parser_type": parser_type,
    }


@router.get("/queue-status")
async def get_queue_status():
    """Статистика очередей: основная и paused."""
    queue = await get_redis_queue()
    redis = queue._redis
    main_length = await queue.queue_length()
    paused_length = await redis.llen(PAUSED_QUEUE)
    return {"parser_tasks": main_length, "parser_paused": paused_length}


@router.post("/add-task")
async def add_task(task: dict, request: Request):
    """Добавить задачу парсинга в очередь."""
    queue = await get_redis_queue()
    await queue.push_task({
        "chain_id": task.get("chain_id", 13),
        "store_id": task.get("store_id", 1),
        "parser_type": task.get("parser_type", "perekrestok"),
        "url": task.get("url", ""),
        "search_query": task.get("search_query", ""),
        "priority": task.get("priority", 1),
    })
    await log_activity("add_task", f"parser={task.get('parser_type')}, query={task.get('search_query')}", client_ip=request.client.host if request.client else "")
    return {"status": "ok", "message": "Задача добавлена"}


@router.get("/active-task")
async def get_active_task():
    """Текущая задача в обработке."""
    queue = await get_redis_queue()
    raw = await queue._redis.get("parser:active")
    if raw:
        return json.loads(raw)
    return {"active": False}


@router.post("/normalize")
async def normalize_products(request: Request):
    """Группирует retailer_products, создаёт canonical_products."""
    from sqlalchemy import text
    from app.core.database import get_db

    async for db_session in get_db():
        await db_session.execute(text("""
            INSERT INTO canonical_products (id, name, category_path, created_at)
            SELECT 
                gen_random_uuid(),
                normalized_name,
                ARRAY['Без категории'],
                NOW()
            FROM (
                SELECT DISTINCT
                    LOWER(REGEXP_REPLACE(raw_name, '\s+', ' ', 'g')) as normalized_name
                FROM retailer_products
                WHERE canonical_product_id IS NULL
            ) t
            WHERE NOT EXISTS (
                SELECT 1 FROM canonical_products cp 
                WHERE LOWER(cp.name) = t.normalized_name
            )
        """))
        await db_session.execute(text("""
            UPDATE retailer_products rp
            SET canonical_product_id = cp.id
            FROM canonical_products cp
            WHERE rp.canonical_product_id IS NULL
              AND LOWER(REGEXP_REPLACE(rp.raw_name, '\s+', ' ', 'g')) = LOWER(cp.name)
        """))
        await db_session.commit()

        result = await db_session.execute(text("SELECT COUNT(*) FROM canonical_products"))
        canonical_count = result.scalar()
        result = await db_session.execute(text("SELECT COUNT(*) FROM retailer_products WHERE canonical_product_id IS NOT NULL"))
        linked_count = result.scalar()

        await log_activity("normalize", f"canonical={canonical_count}, linked={linked_count}", client_ip=request.client.host if request.client else "")
        return {
            "status": "ok",
            "canonical_products_created": canonical_count,
            "products_linked": linked_count,
        }


@router.get("/activity-log")
async def get_activity_log():
    """Последние 100 действий в админке."""
    queue = await get_redis_queue()
    raw_logs = await queue._redis.lrange("admin:activity_log", 0, 99)
    return {"logs": [json.loads(log) for log in raw_logs]}


@router.post("/parse-shops")
async def parse_shops(request: Request):
    """Отправить задачу на парсинг магазинов."""
    queue = await get_redis_queue()
    await queue.push_task({
        "chain_id": 13,
        "parser_type": "perekrestok",
        "task_type": "parse_shops",
        "url": "https://www.perekrestok.ru/shops",
        "priority": 2,
    })
    await log_activity("parse_shops", "Задача отправлена в очередь", client_ip=request.client.host if request.client else "")
    return {"status": "ok", "message": "Задача на парсинг магазинов отправлена в очередь"}


@router.post("/stop-worker")
async def stop_worker(request: Request):
    """Остановить текущую задачу и очистить очереди."""
    queue = await get_redis_queue()
    redis = queue._redis
    await redis.delete("parser:queued", "parser:paused")
    await redis.set("parser:stop", "1")
    await log_activity("stop_worker", "Сигнал остановки отправлен, очереди очищены", client_ip=request.client.host if request.client else "")
    return {"status": "ok", "message": "Сигнал остановки отправлен"}


# ---------- НОВЫЕ ЭНДПОИНТЫ ДЛЯ РАБОТЫ С КАПЧАМИ И СЕССИЯМИ ----------

@router.get("/captcha-tasks")
async def get_captcha_tasks():
    """Список попыток парсинга со статусом CAPTCHA, сгруппированных по сессиям."""
    from app.core.database import async_session

    async with async_session() as db:
        stmt = (
            select(ParsingAttempt, SearchSession)
            .join(SearchSession, ParsingAttempt.session_id == SearchSession.id)
            .where(ParsingAttempt.status == ParsingStatus.CAPTCHA)
            .order_by(ParsingAttempt.created_at.desc())
        )
        results = await db.execute(stmt)
        tasks = []
        for attempt, session in results:
            tasks.append({
                "attempt_id": attempt.id,
                "session_id": session.id,
                "city": session.city,
                "address": session.address,
                "search_query": session.search_query,
                "retailer_id": attempt.retailer_id,
                "created_at": attempt.created_at.isoformat(),
                "updated_at": attempt.updated_at.isoformat(),
                "captcha_data": attempt.captcha_data,
                "retry_count": attempt.retry_count,
            })
        return {"count": len(tasks), "tasks": tasks}


@router.post("/resolve-captcha/{attempt_id}")
async def resolve_captcha_by_attempt(attempt_id: int, request: Request):
    """
    Решение капчи для конкретной попытки. Перезапускает парсинг.
    """
    from app.core.database import async_session

    async with async_session() as db:
        stmt = select(ParsingAttempt).where(ParsingAttempt.id == attempt_id)
        attempt = (await db.execute(stmt)).scalar_one_or_none()
        if not attempt:
            raise HTTPException(status_code=404, detail="Попытка не найдена")
        if attempt.status != ParsingStatus.CAPTCHA:
            raise HTTPException(status_code=400, detail=f"Статус попытки не CAPTCHA, а {attempt.status}")

        # Сбрасываем статус на PENDING
        attempt.status = ParsingStatus.PENDING
        attempt.captcha_data = None
        attempt.updated_at = datetime.now(timezone.utc)
        await db.commit()

        # Получаем данные сессии
        session_stmt = select(SearchSession).where(SearchSession.id == attempt.session_id)
        session_obj = (await db.execute(session_stmt)).scalar_one()
        city = session_obj.city
        address = session_obj.address
        query = session_obj.search_query
        retailer_id = attempt.retailer_id

        # Запускаем повторный парсинг в фоне
        import asyncio
        asyncio.create_task(run_single_parser(attempt.id, retailer_id, city, address, query))

        await log_activity("resolve_captcha", f"attempt_id={attempt_id}", client_ip=request.client.host if request.client else "")
        return {"status": "ok", "message": "Парсинг перезапущен"}


@router.get("/search-session/{session_id}/status")
async def get_session_status(session_id: int):
    from app.core.database import async_session
    from app.models.retail import SearchSession, ParsingAttempt
    from sqlalchemy import select

    async with async_session() as db:
        session_obj = await db.get(SearchSession, session_id)
        if not session_obj:
            raise HTTPException(status_code=404, detail="Сессия не найдена")
        stmt = select(ParsingAttempt).where(ParsingAttempt.session_id == session_id)
        attempts = (await db.execute(stmt)).scalars().all()
        statuses = []
        for att in attempts:
            statuses.append({
                "retailer_id": att.retailer_id,
                "status": att.status.value,
                "error_message": att.error_message,
                "retry_count": att.retry_count,
                "updated_at": att.updated_at.isoformat(),
            })
        return {
            "session_id": session_id,
            "city": session_obj.city,
            "address": session_obj.address,
            "search_query": session_obj.search_query,
            "created_at": session_obj.created_at.isoformat(),
            "attempts": statuses,
        }

# ---------- Эндпоинт для получения статуса сессии (для фронта) ----------
@router.get("/api/search/session/{session_id}/status")
async def get_search_session_status(session_id: int):
    """Возвращает статус попыток парсинга для сессии (без админских прав)."""
    from app.models.retail import SearchSession, ParsingAttempt
    from sqlalchemy import select

    async with async_session() as db:
        session_obj = await db.get(SearchSession, session_id)
        if not session_obj:
            raise HTTPException(status_code=404, detail="Сессия не найдена")
        stmt = select(ParsingAttempt).where(ParsingAttempt.session_id == session_id)
        attempts = (await db.execute(stmt)).scalars().all()
        statuses = []
        for att in attempts:
            statuses.append({
                "retailer_id": att.retailer_id,
                "status": att.status.value,
                "error_message": att.error_message,
                "retry_count": att.retry_count,
                "updated_at": att.updated_at.isoformat(),
            })
        return {
            "session_id": session_id,
            "city": session_obj.city,
            "address": session_obj.address,
            "search_query": session_obj.search_query,
            "created_at": session_obj.created_at.isoformat(),
            "attempts": statuses,
        }