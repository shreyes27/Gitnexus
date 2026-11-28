import asyncio

import httpx

from gitnexus.api.app import app


def test_health_endpoint_reports_service_status() -> None:
    async def get_health() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get("/health")

    response = asyncio.run(get_health())

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "gitnexus-api"}
