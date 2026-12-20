"""
Test per gli endpoint di monitoraggio di sistema (/, /health, /diagnostics).
"""
from __future__ import annotations


async def test_health_endpoint_returns_ok(client):
    response = await client.get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "jarvis-backend"
    assert "uptime_seconds" in payload


async def test_diagnostics_endpoint_returns_hardware_and_database_info(client):
    response = await client.get("/diagnostics")
    assert response.status_code == 200
    payload = response.json()
    assert payload["database"]["status"] == "ok"
    assert "ram_percent" in payload["hardware"]
    assert "cpu_percent" in payload["hardware"]
    assert set(payload["services"].keys()) == {"qdrant", "searxng", "omniroute"}


async def test_root_endpoint_reports_service_name(client):
    response = await client.get("/")
    assert response.status_code == 200
    payload = response.json()
    assert payload["name"] == "JARVIS 2.2"
    assert payload["status"] == "running"


async def test_unknown_route_returns_normalized_404(client):
    response = await client.get("/rotta-inesistente")
    assert response.status_code == 404
    payload = response.json()
    assert payload["error"] is True
    assert payload["status_code"] == 404