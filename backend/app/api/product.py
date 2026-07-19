"""API: страница товара с ценами по ключу группировки или точному названию."""
from fastapi import APIRouter, Query, HTTPException
from sqlalchemy import select, func
from app.core.database import get_db
from app.models.retail import RetailerProduct, ProductPrice, RetailChain

router = APIRouter()


async def _get_prices_for_products(db, retailer_products):
    """Возвращает список цен для набора retailer_products."""
    prices = []
    for rp in retailer_products:
        chain_result = await db.execute(
            select(RetailChain.name).where(RetailChain.id == rp.chain_id)
        )
        chain_name = chain_result.scalar() or "Неизвестно"

        min_price_stmt = (
            select(
                func.min(ProductPrice.price).label("min_price"),
                ProductPrice.source_url,
                ProductPrice.scanned_at,
            )
            .where(ProductPrice.retailer_product_id == rp.id)
            .group_by(ProductPrice.source_url, ProductPrice.scanned_at)
            .order_by(func.min(ProductPrice.price).asc())
            .limit(1)
        )
        price_result = await db.execute(min_price_stmt)
        row = price_result.first()
        if row:
            prices.append({
                "chain_name": chain_name,
                "price": float(row.min_price) if row.min_price else None,
                "source_url": row.source_url or "",
                "scanned_at": row.scanned_at.isoformat() if row.scanned_at else None,
            })
    return prices


@router.get("/api/product/by-name")
async def get_product_by_name(
    name: str = Query(..., min_length=2),
):
    """Возвращает информацию о товаре и цены во всех магазинах по точному названию (raw_name)."""
    async for db in get_db():
        stmt = select(RetailerProduct).where(RetailerProduct.raw_name == name)
        result = await db.execute(stmt)
        retailer_products = result.scalars().all()
        if not retailer_products:
            raise HTTPException(status_code=404, detail="Товар не найден")

        product_name = retailer_products[0].raw_name
        image_url = retailer_products[0].image_url or ""

        prices = await _get_prices_for_products(db, retailer_products)

        return {
            "product": {
                "name": product_name,
                "image_url": image_url,
                "product_key": retailer_products[0].product_key,
            },
            "prices": sorted(prices, key=lambda x: x["price"] or float('inf')),
            "total_shops": len(prices),
        }


@router.get("/api/product/by-key")
async def get_product_by_key(
    product_key: str = Query(..., min_length=1),
):
    """Возвращает информацию о товаре и цены во всех магазинах по product_key (сгруппированные)."""
    async for db in get_db():
        stmt = select(RetailerProduct).where(RetailerProduct.product_key == product_key)
        result = await db.execute(stmt)
        retailer_products = result.scalars().all()
        if not retailer_products:
            raise HTTPException(status_code=404, detail="Товар не найден по ключу")

        # Берём лучшее название (самое длинное или просто первое)
        best_name = retailer_products[0].raw_name
        image_url = ""
        for rp in retailer_products:
            if rp.image_url:
                image_url = rp.image_url
                break

        prices = await _get_prices_for_products(db, retailer_products)

        return {
            "product": {
                "name": best_name,
                "image_url": image_url,
                "product_key": product_key,
            },
            "prices": sorted(prices, key=lambda x: x["price"] or float('inf')),
            "total_shops": len(prices),
        }