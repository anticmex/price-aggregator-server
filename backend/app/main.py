import asyncio
import sys

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from app.api import search, cities, product, address, health
from app.core.database import engine, Base, async_session
from app.core.product_normalizer import normalizer
from app.services.scheduler import start_scheduler, stop_scheduler


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Жизненный цикл приложения."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    # Инициализация нормализатора из БД
    await normalizer.initialize(async_session)
    # Запуск фонового scheduler'а API-парсера
    await start_scheduler()
    yield
    await stop_scheduler()
    await engine.dispose()


app = FastAPI(
    title="Price Aggregator",
    version="0.1.0",
    lifespan=lifespan,
)

static_dir = Path(__file__).parent / "static"
static_dir.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

app.include_router(search.router)
app.include_router(cities.router)
app.include_router(product.router)
app.include_router(address.router)
app.include_router(health.router)


@app.get("/")
async def root():
    index_path = static_dir / "index.html"
    return FileResponse(str(index_path))