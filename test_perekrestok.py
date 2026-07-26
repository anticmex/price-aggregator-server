import asyncio, logging, sys
sys.path.insert(0, "/app")
logging.basicConfig(level=logging.INFO)

from app.parsers.perekrestok_hybrid import PerekrestokHybridParser
from app.core.database import async_session

async def main():
    async with async_session() as db:
        parser = PerekrestokHybridParser(db_session=db, chain_id=1)
        try:
            await parser.prepare("Москва", "Москва")
            count = 0
            async for event in parser.parse_catalog("молоко", city="Москва", address="Москва"):
                if event["type"] == "product":
                    count += 1
                    if count <= 3:
                        print(f"  [{count}] {event['data'].raw_name} = {event['data'].price}₽")
                elif event["type"] == "search_complete":
                    print(f"[OK] Всего товаров: {event['saved']}")
                elif event["type"] == "no_results":
                    print("[WARN] Товары не найдены")
            print(f"[DONE] Найдено товаров: {count}")
        except Exception as e:
            print(f"[FAIL] {type(e).__name__}: {e}")
            import traceback
            traceback.print_exc()
        finally:
            await parser.close()

asyncio.run(main())
