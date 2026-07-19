"""API: список городов из БД."""
from fastapi import APIRouter
from sqlalchemy import select

from app.core.database import async_session
from app.models.retail import City

router = APIRouter()


@router.get("/api/cities")
async def get_cities():
    async with async_session() as db:
        result = await db.execute(
            select(City.name)
            .where(City.is_active == True)
            .order_by(City.priority.asc())
        )
        rows = result.all()

    return {"cities": [row.name for row in rows]}