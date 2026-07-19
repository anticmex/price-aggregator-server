# backend/app/services/scheduler.py
"""
Фоновый scheduler.
Ашан больше не парсится по расписанию — переход на on-demand pull-модель.
Для других ритейлеров (Перекрёсток, Лента, О'КЕЙ, ВкусВилл)
используется ParserOrchestrator.
Этот модуль оставлен как NO-OP для обратной совместимости.
"""
import logging

logger = logging.getLogger(__name__)


class SchedulerService:
    """NO-OP: scheduled парсинг Ашана отключён."""

    async def start(self) -> None:
        logger.info("Auchan scheduled parser disabled — using on-demand search.")

    async def stop(self) -> None:
        pass


_scheduler_service: SchedulerService | None = None


async def start_scheduler() -> None:
    global _scheduler_service
    if _scheduler_service is None:
        _scheduler_service = SchedulerService()
    await _scheduler_service.start()


async def stop_scheduler() -> None:
    global _scheduler_service
    if _scheduler_service:
        await _scheduler_service.stop()
        _scheduler_service = None