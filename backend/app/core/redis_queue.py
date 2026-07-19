"""
Redis Queue для фоновых задач парсинга + утилиты блокировок.
"""
import json
import logging
from typing import Optional

import redis.asyncio as redis

from app.core.config import settings

logger = logging.getLogger(__name__)


class RedisQueue:
    """
    Синглтон-очередь на Redis List (FIFO).
    Не плодит подключений — один экземпляр на всё приложение.
    """
    _instance: Optional["RedisQueue"] = None
    QUEUE_KEY = "parser:tasks"

    def __init__(self) -> None:
        self._redis: Optional[redis.Redis] = None

    @classmethod
    async def get_instance(cls) -> "RedisQueue":
        if cls._instance is None:
            instance = cls()
            await instance.connect()
            cls._instance = instance
        return cls._instance

    async def connect(self) -> None:
        redis_url = settings.redis_url  # redis://localhost:6379/0
        self._redis = redis.from_url(
            redis_url,
            encoding="utf-8",
            decode_responses=True,
        )
        await self._redis.ping()
        logger.info("Redis Queue подключён: %s", redis_url)

    async def disconnect(self) -> None:
        if self._redis:
            await self._redis.aclose()
            self._redis = None
            logger.info("Redis Queue отключён")

    async def push_task(self, task: dict) -> None:
        payload = json.dumps(task, ensure_ascii=False)
        await self._redis.rpush(self.QUEUE_KEY, payload)
        logger.debug("Задача в очереди: %s", task.get("parser_type"))

    async def pop_task(self, timeout: int = 30) -> Optional[dict]:
        result = await self._redis.blpop(
            self.QUEUE_KEY,
            timeout=timeout,
        )
        if result is None:
            return None
        _, payload = result
        return json.loads(payload)

    async def queue_length(self) -> int:
        return await self._redis.llen(self.QUEUE_KEY)

    async def clear_queue(self) -> None:
        await self._redis.delete(self.QUEUE_KEY)

    # ─── Методы блокировок (новые) ─────────────────────────

    async def acquire_lock(self, key: str, ttl: int = 60) -> bool:
        """
        Попытаться захватить блокировку (NX).
        Возвращает True, если блокировка установлена.
        """
        return bool(await self._redis.set(key, "1", nx=True, ex=ttl))

    async def release_lock(self, key: str) -> None:
        """Снять блокировку."""
        await self._redis.delete(key)

    async def get_key(self, key: str) -> Optional[str]:
        """Получить значение ключа (для проверки сигнала остановки и пр.)."""
        return await self._redis.get(key)

    async def set_key(self, key: str, value: str, ttl: Optional[int] = None) -> None:
        """Установить ключ с опциональным TTL."""
        if ttl:
            await self._redis.setex(key, ttl, value)
        else:
            await self._redis.set(key, value)


async def get_redis_queue() -> RedisQueue:
    """Зависимость для FastAPI."""
    return await RedisQueue.get_instance()