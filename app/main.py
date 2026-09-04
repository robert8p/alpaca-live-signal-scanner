from __future__ import annotations

import csv
import io
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import __version__
from app.config import settings
from app.signals import MIDDAY_THRESHOLD_PCT, PREOPEN_THRESHOLD
from app.store import SupabaseStore

BASE_DIR = Path(__file__).resolve().parent
app = FastAPI(title="Alpaca Net +3% Probability Scanner", version=__version__)

LEGACY_RETIRED = os.getenv("LEGACY_RETIRED", "false").strip().lower() in {"1", "true", "yes", "on"}

if LEGACY_RETIRED:
    @app.middleware("http")
    async def retired_database_gate(request: Request, call_next):
        payload = {
            "status": "retired",
            "database": "not_initialised",
            "replacement": "canonical market-data-leading-indicators project",
        }
        if request.url.path == "/health":
            return JSONResponse(payload, status_code=200)
        return JSONResponse(payload, status_code=410)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")
security = HTTPBasic()


def authenticate(credentials: Annotated[HTTPBasicCredentials, Depends(security)]) -> str:
    username_ok = secrets.compare_digest(credentials.username, settings.app_username)
    password_ok = secrets.compare_digest(credentials.password, settings.app_password)
    if not (username_ok and password_ok):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


def get_store() -> SupabaseStore:
    settings.validate_web()
    return SupabaseStore(settings)


@app.get("/health")
def health() -> dict[str, object]:
    return {
        "status": "ok",
        "version": __version__,
        "app": "alpaca-net3-probability-scanner",
        "objective": "probability_of_net_3pct_after_trigger",
        "target_net_return_pct": settings.target_net_return_pct,
        "cost_buffer_pct": settings.total_cost_buffer_pct,
        "gross_target_pct": settings.gross_target_pct,
        "daily_stock_limit": None,
        "trading_enabled": False,
        "performance_review_enabled": settings.performance_review_enabled,
        "data_mode": settings.scanner_data_mode,
        "websocket_in_use": False,
        "feed": settings.scanner_feed,
    }


@app.get("/", response_class=HTMLResponse)
def index(request: Request, _: str = Depends(authenticate)) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "version": __version__,
            "feed": settings.scanner_feed.upper(),
            "preopen_threshold": PREOPEN_THRESHOLD,
            "midday_threshold": MIDDAY_THRESHOLD_PCT,
            "target_net_pct": settings.target_net_return_pct,
            "cost_buffer_pct": settings.total_cost_buffer_pct,
            "gross_target_pct": settings.gross_target_pct,
            "position_size_gbp": settings.position_size_gbp,
            "minimum_probability_pct": settings.model_min_probability * 100.0,
        },
    )


@app.get("/api/status")
def api_status(_: str = Depends(authenticate)) -> JSONResponse:
    store = get_store()
    try:
        runtime = store.select("live_scanner_runtime", limit=1)
        jobs = store.select("live_scan_jobs", order="created_at.desc", limit=30)
        alerts = store.select(
            "live_signal_alerts",
            order="trade_date.desc,decision.asc,rank.asc",
            limit=10000,
        )
        calibration = store.calibration_requests(limit=10)
        return JSONResponse(
            {
                "runtime": runtime[0] if runtime else {},
                "jobs": jobs,
                "alerts": alerts,
                "calibration_requests": calibration,
                "configuration": {
                    "feed": settings.scanner_feed,
                    "data_mode": settings.scanner_data_mode,
                    "websocket_in_use": False,
                    "alpaca_plan": settings.alpaca_plan,
                    "market_data_rpm": settings.alpaca_market_data_rpm,
                    "trading_api_rpm": settings.alpaca_trading_api_rpm,
                    "effective_detail_concurrency": settings.effective_detail_concurrency,
                    "effective_batch_concurrency": settings.effective_batch_concurrency,
                    "rest_symbol_batch_size": settings.rest_symbol_batch_size,
                    "preopen_time": f"{settings.preopen_decision_hour:02d}:{settings.preopen_decision_minute:02d}",
                    "midday_time": f"{settings.midday_decision_hour:02d}:{settings.midday_decision_minute:02d}",
                    "timezone": settings.signal_timezone,
                    "preopen_trigger_threshold": PREOPEN_THRESHOLD,
                    "midday_trigger_threshold_pct": MIDDAY_THRESHOLD_PCT,
                    "target_net_return_pct": settings.target_net_return_pct,
                    "cost_buffer_pct": settings.total_cost_buffer_pct,
                    "gross_target_pct": settings.gross_target_pct,
                    "position_size_gbp": settings.position_size_gbp,
                    "minimum_probability": settings.model_min_probability,
                    "minimum_probability_lower_bound": settings.model_min_probability_lower_bound,
                    "minimum_expected_net_return_pct": settings.model_min_expected_net_return_pct,
                    "maximum_probability_loss_5pct": settings.model_max_probability_loss_5pct,
                    "minimum_effective_samples": settings.model_min_effective_samples,
                    "minimum_distinct_dates": settings.model_min_distinct_dates,
                    "model_version": settings.model_version,
                    "daily_stock_limit": None,
                    "performance_review_enabled": settings.performance_review_enabled,
                    "trading_enabled": False,
                },
            }
        )
    finally:
        store.close()


@app.get("/api/history")
def api_history(_: str = Depends(authenticate)) -> JSONResponse:
    store = get_store()
    try:
        rows = store.historical_performance(limit=10000)
        completed = [row for row in rows if row.get("status") == "completed"]
        model_rows = [row for row in completed if row.get("eligible_for_model") is not False and row.get("success_net_target") is not None]
        trade_rows = [row for row in completed if row.get("decision") == "trade"]
        successes = [row for row in model_rows if row.get("success_net_target")]
        net_returns = [float(row["net_return_pct"]) for row in model_rows if row.get("net_return_pct") is not None]
        trade_net = [float(row["net_return_pct"]) for row in trade_rows if row.get("net_return_pct") is not None]
        summary = {
            "total": len(rows),
            "completed": len(completed),
            "pending": sum(1 for row in rows if row.get("status") in {"pending", "running"}),
            "failed": sum(1 for row in rows if row.get("status") == "failed"),
            "model_eligible": len(model_rows),
            "target_success_count": len(successes),
            "target_success_rate_pct": (len(successes) / len(model_rows) * 100.0) if model_rows else None,
            "average_net_return_pct": (sum(net_returns) / len(net_returns)) if net_returns else None,
            "trade_grade_completed": len(trade_rows),
            "trade_grade_average_net_return_pct": (sum(trade_net) / len(trade_net)) if trade_net else None,
            "trade_grade_positive_rate_pct": (
                sum(1 for value in trade_net if value > 0) / len(trade_net) * 100.0
                if trade_net else None
            ),
        }
        return JSONResponse({"summary": summary, "rows": rows})
    finally:
        store.close()


@app.get("/api/history.csv")
def api_history_csv(_: str = Depends(authenticate)) -> Response:
    store = get_store()
    try:
        rows = store.historical_performance(limit=100000)
    finally:
        store.close()
    fields = [
        "trade_date", "scan_type", "symbol", "rank", "trigger_name", "signal_value",
        "decision", "confidence_grade", "predicted_success_probability",
        "probability_lower_bound", "expected_net_return_pct", "probability_loss_5pct",
        "effective_sample_size", "training_observation_count", "training_distinct_dates",
        "position_size_gbp", "expected_profit_gbp", "price", "prior_close", "spread_bps",
        "displayed_ask_notional_usd", "status", "entry_at", "entry_price", "entry_source",
        "target_net_pct", "cost_buffer_pct", "gross_target_pct", "gross_target_price",
        "target_hit", "first_target_hit_at", "simulated_exit_at", "simulated_exit_price",
        "simulated_exit_reason", "gross_return_pct", "net_return_pct", "success_net_target",
        "loss_5pct", "return_to_close_pct", "max_gain_pct", "max_drawdown_pct", "close_price",
        "post_signal_volume", "eligible_for_model", "model_exclusion_reason",
        "decision_reasons", "quality_flags", "last_error",
    ]
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        serialised = dict(row)
        serialised["quality_flags"] = ",".join(serialised.get("quality_flags") or [])
        serialised["decision_reasons"] = ",".join(serialised.get("decision_reasons") or [])
        writer.writerow(serialised)
    return Response(
        buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=alpaca_net3_signal_history.csv"},
    )


@app.get("/api/jobs/{job_id}/candidates")
def job_candidates(job_id: str, _: str = Depends(authenticate)) -> JSONResponse:
    store = get_store()
    try:
        return JSONResponse(
            store.select_all(
                "live_scan_candidates",
                filters={"job_id": f"eq.{job_id}"},
                order="signal_match.desc,signal_value.desc,symbol.asc",
            )
        )
    finally:
        store.close()


@app.post("/api/jobs/{job_id}/retry")
def retry_job(job_id: str, _: str = Depends(authenticate)) -> JSONResponse:
    store = get_store()
    try:
        rows = store.select("live_scan_jobs", filters={"id": f"eq.{job_id}"}, limit=1)
        if not rows:
            raise HTTPException(404, "Job not found")
        job = rows[0]
        if job.get("status") not in {"failed", "cancelled"}:
            raise HTTPException(409, "Only failed or cancelled jobs can be resumed")
        store.update(
            "live_scan_jobs",
            {"id": f"eq.{job_id}"},
            {
                "status": "queued",
                "stage": "retry_queued",
                "cancel_requested": False,
                "completed_at": None,
                "last_error": None,
            },
        )
        return JSONResponse({"ok": True, "job_id": job_id})
    finally:
        store.close()


@app.post("/api/calibration/queue")
def queue_calibration(
    lookback_days: Annotated[int, Form()] = settings.calibration_default_lookback_days,
    _: str = Depends(authenticate),
) -> JSONResponse:
    days = min(max(1, int(lookback_days)), settings.calibration_max_lookback_days)
    store = get_store()
    try:
        active = store.select(
            "live_calibration_requests",
            filters={"status": "in.(queued,running)"},
            limit=1,
        )
        if active:
            raise HTTPException(409, "A calibration request is already queued or running")
        row = store.queue_calibration(days)
        store.heartbeat_runtime(calibration_status="queued", calibration_requested_at=datetime.now(timezone.utc).isoformat())
        return JSONResponse({"ok": True, "request": row})
    finally:
        store.close()


@app.post("/api/cancel-all")
def cancel_all(_: str = Depends(authenticate)) -> JSONResponse:
    store = get_store()
    try:
        result = store.cancel_all_work()
        return JSONResponse({"ok": True, **result, "cancelled": sum(result.values())})
    finally:
        store.close()


@app.post("/api/manual-scan")
def manual_scan(scan_type: Annotated[str, Form()], _: str = Depends(authenticate)) -> JSONResponse:
    if scan_type not in {"preopen", "midday"}:
        raise HTTPException(400, "scan_type must be preopen or midday")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    london = ZoneInfo(settings.signal_timezone)
    et = ZoneInfo("America/New_York")
    trade_date = now.astimezone(et).date()
    hour = settings.preopen_decision_hour if scan_type == "preopen" else settings.midday_decision_hour
    minute = settings.preopen_decision_minute if scan_type == "preopen" else settings.midday_decision_minute
    cutoff_local = datetime.combine(trade_date, datetime.min.time().replace(hour=hour, minute=minute), london)
    cutoff = cutoff_local.astimezone(timezone.utc).replace(microsecond=0)
    if cutoff > now:
        raise HTTPException(409, f"The frozen {scan_type} cutoff has not occurred yet")
    store = get_store()
    try:
        existing = store.select(
            "live_scan_jobs",
            filters={
                "trade_date": f"eq.{trade_date.isoformat()}",
                "scan_type": f"eq.{scan_type}",
                "cutoff_at": f"eq.{cutoff.isoformat()}",
            },
            limit=1,
        )
        if existing:
            job = existing[0]
            if job.get("status") in {"failed", "cancelled"}:
                store.update(
                    "live_scan_jobs",
                    {"id": f"eq.{job['id']}"},
                    {
                        "status": "queued",
                        "stage": "manual_rest_reconstruction_queued",
                        "cancel_requested": False,
                        "retry_count": 0,
                        "completed_at": None,
                        "last_error": None,
                        "parameters": {**(job.get("parameters") or {}), "manual_reconstruction": True},
                    },
                )
        else:
            job = store.enqueue_job(
                trade_date=trade_date.isoformat(),
                scan_type=scan_type,
                cutoff_at=cutoff.isoformat(),
                source="manual_rest_reconstruction",
                parameters={"manual_reconstruction": True, "reconstructed_after_cutoff": True},
            )
        return JSONResponse({"ok": True, "job": job})
    finally:
        store.close()
