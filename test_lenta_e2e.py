#!/usr/bin/env python3
import asyncio
import sys
import os

# Добавляем backend/app в путь
sys.path.insert(0, "/app")

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://postgres:change_me_in_env@postgres:5432/price_aggregator")
os.environ.setdefault("REDIS_URL", "redis://redis:6379/0")

from app.core.database import async_session
from app.parsers.lenta_hybrid import LentaHybridParser

async def main():
    query = sys.argv[1] if len(sys.argv) > 1 else "гречка"
    city = sys.argv[2] if len(sys.argv) > 2 else "Москва"
    address = sys.argv[3] if len(sys.argv) > 3 else city

    print(f"=" * 60)
    print(f"[LENTA E2E TEST] query={query}, city={city}, address={address}")
    print(f"=" * 60)

    async with async_session() as db:
        parser = LentaHybridParser(db)
        try:
            print("[1/4] prepare() — ввод адреса...")
            await parser.prepare(city, address)
            print("[1/4] ✅ prepare() OK")

            print("[2/4] parse_catalog() — поиск товаров...")
            products = []
            saved_count = 0

            async for event in parser.parse_catalog(query, city=city, address=address):
                if event["type"] == "product":
                    p = event["data"]
                    products.append(p)
                    if len(products) <= 5:
                        print(f"  🛒 {p.raw_name} | {p.price} ₽ | sku={p.external_sku}")
                elif event["type"] == "search_complete":
                    saved_count = event.get("saved", 0)
                    print(f"[3/4] ✅ search_complete: saved={saved_count}")
                elif event["type"] == "no_results":
                    print(f"[3/4] ⚠️ no_results")

            print(f"[4/4] Итого: найдено {len(products)} товаров, saved={saved_count}")
            if len(products) == 0:
                print("[4/4] ❌ ТОВАРЫ НЕ НАЙДЕНЫ — проблема в парсинге")
            else:
                print("[4/4] ✅ Товары парсятся корректно")

        except Exception as e:
            print(f"[ERROR] {e}")
            import traceback
            traceback.print_exc()
        finally:
            await parser.close()
            print("=" * 60)

if __name__ == "__main__":
    asyncio.run(main())
