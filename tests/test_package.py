from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app


def test_health_is_alert_only():
    response = TestClient(app).get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["version"] == "1.1.0"
    assert data["trading_enabled"] is False
    assert data["performance_review_enabled"] is True


def test_schema_is_standalone_and_has_outcomes():
    schema = Path("supabase/schema.sql").read_text()
    assert "live_scan_jobs" in schema
    assert "live_signal_outcomes" in schema
    assert "claim_next_live_signal_outcome" in schema
    assert "public.scans" not in schema


def test_render_has_web_and_worker_and_rate_budget():
    text = Path("render.yaml").read_text()
    assert "alpaca-live-signal-scanner-web" in text
    assert "alpaca-live-signal-scanner-worker" in text
    assert "ALPACA_MARKET_DATA_RPM" in text


def test_no_order_endpoint_in_source():
    source = "\n".join(path.read_text() for path in Path("app").glob("*.py"))
    assert "/v2/orders" not in source
    assert "place_order" not in source
