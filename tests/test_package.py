from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app


def test_health_is_alert_only_and_rest_only():
    response = TestClient(app).get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["version"] == "1.2.0"
    assert data["trading_enabled"] is False
    assert data["performance_review_enabled"] is True
    assert data["data_mode"] == "sip_rest_only"
    assert data["websocket_in_use"] is False


def test_schema_is_standalone_resumable_and_blocks_future_jobs():
    schema = Path("supabase/schema.sql").read_text()
    assert "live_scan_jobs" in schema
    assert "live_signal_outcomes" in schema
    assert "live_scan_batches" in schema
    assert "claim_next_live_signal_outcome" in schema
    assert "cutoff_at <= now()" in schema
    assert "public.scans" not in schema


def test_render_has_web_worker_rest_mode_and_rate_budget():
    text = Path("render.yaml").read_text()
    assert "alpaca-live-signal-scanner-web" in text
    assert "alpaca-live-signal-scanner-worker" in text
    assert "ALPACA_MARKET_DATA_RPM" in text
    assert "SCANNER_DATA_MODE" in text
    assert "sip_rest_only" in text


def test_worker_has_no_websocket_dependency():
    worker = Path("app/worker.py").read_text()
    requirements = Path("requirements.txt").read_text()
    assert "websockets" not in worker
    assert "stream.data.alpaca.markets" not in worker
    assert "websockets==" not in requirements


def test_no_order_endpoint_in_source():
    source = "\n".join(path.read_text() for path in Path("app").glob("*.py"))
    assert "/v2/orders" not in source
    assert "place_order" not in source


def test_rest_cutoff_settlement_and_priority_are_configured():
    config = Path("app/config.py").read_text()
    worker = Path("app/worker.py").read_text()
    migration = Path("supabase/migration_v1_2_0.sql").read_text()
    assert "REST_CUTOFF_SETTLE_SECONDS" in config
    assert "_preempt_preopen_for_midday" in worker
    assert "order by cutoff_at desc" in migration
