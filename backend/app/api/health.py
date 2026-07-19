from fastapi import APIRouter
from sqlalchemy import text
from app.core.database import async_session

router = APIRouter()


@router.get("/health")
async def health_check():
    """Liveness + readiness probe for Docker."""
    try:
        async with async_session() as db:
            await db.execute(text("SELECT 1"))
        return {"status": "ok", "database": "connected"}
    except Exception as exc:
        return {"status": "error", "database": str(exc)}