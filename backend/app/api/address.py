"""API: автодополнение адресов через DaData."""
import logging
from fastapi import APIRouter, Query, HTTPException
import httpx
from app.core.config import settings

logger = logging.getLogger(__name__)
router = APIRouter()

DADATA_URL = "https://suggestions.dadata.ru/suggestions/api/4_1/rs/suggest/address"


@router.get("/api/address/suggest")
async def suggest_address(
    city: str = Query(..., min_length=1),
    q: str = Query("", min_length=0),
    count: int = Query(10, le=20),
):
    if not settings.dadata_api_key:
        raise HTTPException(status_code=500, detail="DaData API key not configured")

    headers = {
        "Authorization": f"Token {settings.dadata_api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "query": q,
        "locations": [{"city": city}],
        "count": count,
    }

    async with httpx.AsyncClient() as client:
        try:
            resp = await client.post(DADATA_URL, json=payload, headers=headers, timeout=5.0)
            resp.raise_for_status()
            data = resp.json()
            suggestions = [
                {"value": s["value"], "unrestricted_value": s.get("unrestricted_value", s["value"])}
                for s in data.get("suggestions", [])
            ]
            return {"suggestions": suggestions}
        except httpx.HTTPError as e:
            logger.error("DaData API error: %s", e)
            raise HTTPException(status_code=502, detail="Ошибка сервиса подсказок")