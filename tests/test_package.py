from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app


def test_health_is_alert_only_rest_only_and_unlimited():
    response = TestClient(app).get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["version"] == "2.0.0"
    assert data["app"] == "alpaca-net3-probability-scanner"
    assert data["trading_enabled"] is False
    assert data["performance_review_enabled"] is True
    assert data["data_mode"] == "sip_rest_only"
    assert data["websocket_in_use"] is False
    assert data["target_net_return_pct"] == 3.0
    assert data["daily_stock_limit"] is None


def test_schema_is_standalone_resumable_and_probability_aware():
    schema = Path("supabase/schema.sql").read_text()
    for token in (
        "live_scan_jobs", "live_signal_outcomes", "live_scan_batches",
        "live_calibration_requests", "success_net_target", "predicted_success_probability",
        "claim_next_live_calibration_request", "cutoff_at <= now()",
    ):
        assert token in schema
    assert "public.scans" not in schema


def test_render_has_web_worker_rest_mode_and_probability_config():
    text = Path("render.yaml").read_text()
    assert "alpaca-net3-probability-scanner-web" in text
    assert "alpaca-net3-probability-scanner-worker" in text
    assert "ALPACA_MARKET_DATA_RPM" in text
    assert "sip_rest_only" in text
    assert "TARGET_NET_RETURN_PCT" in text
    assert "MODEL_MIN_PROBABILITY" in text
    assert "MAX_STOCKS_PER_DAY" not in text


def test_worker_has_no_websocket_or_order_dependency():
    worker = Path("app/worker.py").read_text()
    requirements = Path("requirements.txt").read_text()
    source = "\n".join(path.read_text() for path in Path("app").glob("*.py"))
    assert "websockets" not in worker
    assert "stream.data.alpaca.markets" not in worker
    assert "websockets==" not in requirements
    assert "/v2/orders" not in source
    assert "place_order" not in source


def test_probability_model_and_calibration_present():
    signals = Path("app/signals.py").read_text()
    worker = Path("app/worker.py").read_text()
    assert "class EmpiricalContinuationModel" in signals
    assert "wilson_lower_bound" in signals
    assert "_run_calibration_request" in worker
    assert "No daily stock-count cap" in worker
