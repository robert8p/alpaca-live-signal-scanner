from __future__ import annotations

import csv
import io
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
app = FastAPI(title="Alpaca Live Signal Scanner", version=__version__)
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
        "app": "alpaca-live-signal-scanner",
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
        },
    )


@app.get("/api/status")
def api_status(_: str = Depends(authenticate)) -> JSONResponse:
    store = get_store()
    try:
        runtime = store.select("live_scanner_runtime", limit=1)
        jobs = store.select("live_scan_jobs", order="created_at.desc", limit=20)
        alerts = store.select(
            "live_signal_alerts",
            order="trade_date.desc,scan_type.asc,rank.asc",
            limit=250,
        )
        return JSONResponse(
            {
                "runtime": runtime[0] if runtime else {},
                "jobs": jobs,
                "alerts": alerts,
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
                    "missed_scan_lookback_days": settings.missed_scan_lookback_days,
                    "preopen_time": f"{settings.preopen_decision_hour:02d}:{settings.preopen_decision_minute:02d}",
                    "midday_time": f"{settings.midday_decision_hour:02d}:{settings.midday_decision_minute:02d}",
                    "timezone": settings.signal_timezone,
                    "preopen_threshold": PREOPEN_THRESHOLD,
                    "midday_threshold_pct": MIDDAY_THRESHOLD_PCT,
                    "preopen_exact_candidate_limit": settings.preopen_exact_candidate_limit,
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
        rows = store.historical_performance(limit=2000)
        completed = [row for row in rows if row.get("status") == "completed"]
        hit_count = sum(1 for row in completed if row.get("hit_50pct_threshold"))
        close_returns = [float(row["return_to_close_pct"]) for row in completed if row.get("return_to_close_pct") is not None]
        max_gains = [float(row["max_gain_pct"]) for row in completed if row.get("max_gain_pct") is not None]
        summary = {
            "total": len(rows),
            "completed": len(completed),
            "pending": sum(1 for row in rows if row.get("status") in {"pending", "running"}),
            "failed": sum(1 for row in rows if row.get("status") == "failed"),
            "hit_50pct_count": hit_count,
            "hit_50pct_rate_pct": (hit_count / len(completed) * 100.0) if completed else None,
            "average_close_return_pct": (sum(close_returns) / len(close_returns)) if close_returns else None,
            "average_max_gain_pct": (sum(max_gains) / len(max_gains)) if max_gains else None,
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
        "trade_date", "scan_type", "symbol", "rank", "signal_value", "threshold_value",
        "price", "prior_close", "status", "signal_price_basis", "signal_price_basis_source",
        "return_5m_pct", "return_15m_pct", "return_30m_pct", "return_60m_pct",
        "return_to_close_pct", "max_gain_pct", "max_drawdown_pct", "close_price",
        "post_signal_high", "post_signal_low", "post_signal_volume", "hit_50pct_threshold",
        "first_50pct_hit_at", "bar_count", "quality_flags", "last_error",
    ]
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        serialised = dict(row)
        serialised["quality_flags"] = ",".join(serialised.get("quality_flags") or [])
        writer.writerow(serialised)
    return Response(
        buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=alpaca_live_signal_history.csv"},
    )


@app.get("/api/jobs/{job_id}/candidates")
def job_candidates(job_id: str, _: str = Depends(authenticate)) -> JSONResponse:
    store = get_store()
    try:
        rows = store.select_all(
            "live_scan_candidates",
            filters={"job_id": f"eq.{job_id}"},
            order="signal_match.desc,signal_value.desc,symbol.asc",
        )
        return JSONResponse(rows)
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


@app.post("/api/cancel-all")
def cancel_all(_: str = Depends(authenticate)) -> JSONResponse:
    store = get_store()
    try:
        result = store.cancel_all_work()
        return JSONResponse({"ok": True, **result, "cancelled": sum(result.values())})
    finally:
        store.close()


@app.post("/api/manual-scan")
def manual_scan(
    scan_type: Annotated[str, Form()],
    _: str = Depends(authenticate),
) -> JSONResponse:
    if scan_type not in {"preopen", "midday"}:
        raise HTTPException(400, "scan_type must be preopen or midday")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    london = ZoneInfo(settings.signal_timezone)
    et = ZoneInfo("America/New_York")
    trade_date = now.astimezone(et).date()
    if scan_type == "preopen":
        cutoff_local = datetime.combine(
            trade_date,
            datetime.min.time().replace(
                hour=settings.preopen_decision_hour,
                minute=settings.preopen_decision_minute,
            ),
            london,
        )
    else:
        cutoff_local = datetime.combine(
            trade_date,
            datetime.min.time().replace(
                hour=settings.midday_decision_hour,
                minute=settings.midday_decision_minute,
            ),
            london,
        )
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
                        "parameters": {
                            **(job.get("parameters") or {}),
                            "data_mode": settings.scanner_data_mode,
                            "manual_reconstruction": True,
                        },
                    },
                )
                job = store.select("live_scan_jobs", filters={"id": f"eq.{job['id']}"}, limit=1)[0]
        else:
            job = store.enqueue_job(
                trade_date=trade_date.isoformat(),
                scan_type=scan_type,
                cutoff_at=cutoff.isoformat(),
                source="manual_rest_reconstruction",
                parameters={
                    "data_mode": settings.scanner_data_mode,
                    "manual_reconstruction": True,
                    "reconstructed_after_cutoff": True,
                },
            )
        return JSONResponse({"ok": True, "job": job})
    finally:
        store.close()
