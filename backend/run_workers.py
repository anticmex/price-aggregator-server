import sys
import os
sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')
os.environ['PYTHONUTF8'] = '1'

import asyncio
import logging

from app.core.redis_queue import RedisQueue
from app.core.session_manager import SessionManager
from app.workers.parser_worker import ParserWorker
from app.workers.captcha_resolver import CaptchaResolver

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("run_workers")


async def main():
    logger.info("Инициализация...")
    queue = await RedisQueue.get_instance()
    session_manager = SessionManager()
    await session_manager.connect()

    parser_worker = ParserWorker(queue, session_manager)
    captcha_resolver = CaptchaResolver(queue, session_manager)

    logger.info("Воркеры запущены. Ctrl+C для остановки.")
    try:
        await asyncio.gather(
            parser_worker.run(),
            captcha_resolver.run(),
        )
    except KeyboardInterrupt:
        logger.info("Получен сигнал остановки...")
        await parser_worker.stop()
        await captcha_resolver.stop()
        await asyncio.sleep(2)
    finally:
        await session_manager.disconnect()
        await queue.disconnect()
        logger.info("Воркеры остановлены")


if __name__ == "__main__":
    asyncio.run(main())