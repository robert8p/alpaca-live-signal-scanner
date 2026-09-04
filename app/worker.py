from __future__ import annotations

import asyncio
import logging
import os
import socket
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.alpaca import AlpacaClient, SubscriptionError
from app.config import settings
from app.notifier import Notifier, format_signal_digest
from app.signals import (
    CoarseSymbolState,
    DailyScannerState,
    FrozenPreopenAccumulator,
    MIDDAY_THRESHOLD_PCT,
    PREOPEN_THRESHOLD,
    EmpiricalContinuationModel,
    calculate_net_target_outcome,
    parse_ts,
    shortlist_preopen,
)
from app.store import JobCancelled, SupabaseStore

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("sip-rest-scanner-worker")

UTC = timezone.utc
ET = ZoneInfo("America/New_York")


def iso(value: datetime) -> str:
    return value.astimezone(UTC).replace(microsecond=0).isoformat()


def chunks(values: list[str], size: int):
    for i in range(0, len(values), size):
        yield values[i : i + size]


def calendar_date(row: dict[str, Any]) -> date:
    return date.fromisoformat(str(row.get("date")))


def calendar_time(row: dict[str, Any], key: str, fallback: str) -> time:
    raw = str(row.get(key) or fallback)
    parts = raw.split(":")
    return time(int(parts[0]), int(parts[1]))


class RestScannerWorker:
    def __init__(self) -> None:
        settings.validate_worker()
        self.store = SupabaseStore(settings)
        self.alpaca = AlpacaClient(settings)
        self.notifier = Notifier(settings)
        self.instance_id = f"{socket.gethostname()}-{uuid.uuid4()}"
        self.london = ZoneInfo(settings.signal_timezone)
        self.stopping = False
        self.current_job_task: asyncio.Task | None = None
        self.current_job_id: str | None = None
        self.current_job_scan_type: str | None = None
        self.current_job_trade_date: date | None = None
        self.current_outcome_task: asyncio.Task | None = None
        self.current_outcome_id: int | None = None
        self.current_calibration_task: asyncio.Task | None = None
        self.current_calibration_id: str | None = None
        self.last_calendar_rows: dict[date, dict[str, Any]] = {}
        self.job_asset_metadata: dict[str, dict[str, dict[str, Any]]] = {}

    async def close(self) -> None:
        self.stopping = True
        for task in (self.current_job_task, self.current_outcome_task, self.current_calibration_task):
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.store.release_lease(self.instance_id)
        self.store.close()
        await self.alpaca.close()
        await self.notifier.close()

    async def run(self) -> None:
        logger.info("Starting net +3%% SIP REST-only scanner worker %s", self.instance_id)
        self.store.ensure_bucket()
        stale = self.store.requeue_stale_jobs(settings.stale_job_minutes)
        stale_outcomes = self.store.requeue_stale_outcomes(settings.stale_job_minutes)
        if stale:
            logger.warning("Requeued %d stale scan job(s)", stale)
        if stale_outcomes:
            logger.warning("Requeued %d stale outcome review(s)", stale_outcomes)
        while not self.stopping:
            try:
                if not self.store.acquire_lease(self.instance_id, settings.lease_seconds):
                    self.store.heartbeat_runtime(
                        worker_status="standby",
                        worker_instance_id=self.instance_id,
                        version=settings.version,
                        feed=settings.scanner_feed,
                        data_mode=settings.scanner_data_mode,
                    )
                    await asyncio.sleep(settings.worker_poll_seconds)
                    continue
                await self._iteration()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Worker iteration failed")
                try:
                    self.store.heartbeat_runtime(
                        worker_status="error",
                        worker_instance_id=self.instance_id,
                        version=settings.version,
                        feed=settings.scanner_feed,
                        data_mode=settings.scanner_data_mode,
                        last_error=str(exc)[:3000],
                    )
                except Exception:
                    pass
                await asyncio.sleep(min(60, settings.worker_poll_seconds * 3))

    async def _iteration(self) -> None:
        now = datetime.now(UTC)
        await self._ensure_due_jobs(now)
        await self._preempt_preopen_for_midday(now)

        if self.current_job_task and self.current_job_task.done():
            await asyncio.gather(self.current_job_task, return_exceptions=True)
            self.current_job_task = None
            self.current_job_id = None
            self.current_job_scan_type = None
            self.current_job_trade_date = None
        if self.current_job_task and self.current_job_id:
            counts = self.store.scan_batch_counts(self.current_job_id)
            self.store.update_job(self.current_job_id)
            self.store.heartbeat_runtime(
                worker_status="running_scan",
                active_job_id=self.current_job_id,
                rest_batches_completed=counts.get("completed", 0),
                rest_batches_pending=counts.get("pending", 0) + counts.get("processing", 0),
            )
        if self.current_job_task is None:
            job = self.store.claim_next_job()
            if job:
                self.current_job_id = str(job["id"])
                self.current_job_scan_type = str(job.get("scan_type") or "")
                self.current_job_trade_date = date.fromisoformat(str(job["trade_date"]))
                self.current_job_task = asyncio.create_task(
                    self._run_job(job), name=f"sip-rest-job-{job['id']}"
                )

        if self.current_outcome_task and self.current_outcome_task.done():
            await asyncio.gather(self.current_outcome_task, return_exceptions=True)
            self.current_outcome_task = None
            self.current_outcome_id = None
        if (
            settings.performance_review_enabled
            and self.current_job_task is None
            and self.current_outcome_task is None
        ):
            outcome = self.store.claim_next_outcome()
            if outcome:
                self.current_outcome_id = int(outcome["id"])
                self.current_outcome_task = asyncio.create_task(
                    self._run_outcome_review(outcome),
                    name=f"live-outcome-{outcome['id']}",
                )

        if self.current_calibration_task and self.current_calibration_task.done():
            await asyncio.gather(self.current_calibration_task, return_exceptions=True)
            self.current_calibration_task = None
            self.current_calibration_id = None
        if (
            self.current_job_task is None
            and self.current_outcome_task is None
            and self.current_calibration_task is None
        ):
            request = self.store.claim_next_calibration()
            if request:
                self.current_calibration_id = str(request["id"])
                self.current_calibration_task = asyncio.create_task(
                    self._run_calibration_request(request),
                    name=f"calibration-{request['id']}",
                )

        counts = self.store.outcome_status_counts() if settings.performance_review_enabled else {}
        training = self.store.model_training_rows(limit=100000)
        eligible_training = [
            row for row in training
            if row.get("status") == "completed" and row.get("eligible_for_model") is not False
            and row.get("success_net_target") is not None
        ]
        training_dates = len({str(row.get("trade_date")) for row in eligible_training})
        today_et = now.astimezone(ET).date()
        today_alerts = self.store.select_all(
            "live_signal_alerts",
            select="decision",
            filters={"trade_date": f"eq.{today_et.isoformat()}"},
        )
        trade_today = sum(1 for row in today_alerts if row.get("decision") == "trade")
        watch_today = sum(1 for row in today_alerts if row.get("decision") in {"watch", "research"})
        self.store.heartbeat_runtime(
            worker_status=(
                "running_scan" if self.current_job_task
                else "reviewing_history" if self.current_outcome_task
                else "queuing_calibration" if self.current_calibration_task
                else "idle_rest_scheduler"
            ),
            worker_instance_id=self.instance_id,
            active_job_id=self.current_job_id,
            version=settings.version,
            feed=settings.scanner_feed,
            data_mode=settings.scanner_data_mode,
            trade_date=today_et.isoformat(),
            subscription_verified=None,
            websocket_in_use=False,
            scheduler_checked_at=iso(now),
            alert_channels=self.notifier.channels(),
            alpaca_rate_diagnostics=self.alpaca.diagnostics(),
            outcome_reviews_pending=int(counts.get("pending", 0)) + int(counts.get("running", 0)),
            outcome_reviews_completed=int(counts.get("completed", 0)),
            outcome_reviews_failed=int(counts.get("failed", 0)),
            model_version=settings.model_version,
            model_training_observations=len(eligible_training),
            model_training_dates=training_dates,
            trade_grade_alerts_today=trade_today,
            watch_candidates_today=watch_today,
            last_error=None,
        )
        await asyncio.sleep(settings.worker_poll_seconds)

    async def _run_calibration_request(self, request: dict[str, Any]) -> None:
        request_id = str(request["id"])
        try:
            lookback = min(
                max(1, int(request.get("lookback_days") or settings.calibration_default_lookback_days)),
                settings.calibration_max_lookback_days,
            )
            today_et = datetime.now(UTC).astimezone(ET).date()
            end = today_et - timedelta(days=1)
            start = end - timedelta(days=lookback - 1)
            rows = await self.alpaca.get_calendar(start, end)
            created = 0
            skipped = 0
            self.store.heartbeat_runtime(
                calibration_status="queuing",
                calibration_requested_at=request.get("created_at") or iso(datetime.now(UTC)),
            )
            for calendar_row in rows:
                d = calendar_date(calendar_row)
                for scan_type in ("preopen", "midday"):
                    cutoff = self._cutoff(d, scan_type)
                    existing = self.store.select(
                        "live_scan_jobs",
                        select="id,status",
                        filters={
                            "trade_date": f"eq.{d.isoformat()}",
                            "scan_type": f"eq.{scan_type}",
                            "cutoff_at": f"eq.{iso(cutoff)}",
                        },
                        limit=1,
                    )
                    if existing:
                        skipped += 1
                        continue
                    self.store.enqueue_job(
                        trade_date=d.isoformat(),
                        scan_type=scan_type,
                        cutoff_at=iso(cutoff),
                        source="probability_calibration_30d",
                        parameters={
                            "calibration_only": True,
                            "model_version": settings.model_version,
                            "target_net_pct": settings.target_net_return_pct,
                            "cost_buffer_pct": settings.total_cost_buffer_pct,
                        },
                    )
                    created += 1
            self.store.update_calibration(
                request_id,
                status="completed",
                stage="scan_jobs_queued",
                jobs_created=created,
                completed_at=iso(datetime.now(UTC)),
                last_error=None,
            )
            self.store.heartbeat_runtime(
                calibration_status=f"queued_{created}_jobs_skipped_{skipped}_existing",
                calibration_completed_at=iso(datetime.now(UTC)),
            )
            logger.info("Calibration request %s queued %d jobs (%d existing)", request_id, created, skipped)
        except asyncio.CancelledError:
            self.store.update_calibration(
                request_id,
                status="queued",
                stage="worker_shutdown_resume",
                last_error="Worker stopped; calibration request queued to resume",
            )
            raise
        except Exception as exc:
            logger.exception("Calibration request %s failed", request_id)
            retry_count = int(request.get("retry_count") or 0) + 1
            can_retry = retry_count <= settings.auto_retry_limit
            self.store.update_calibration(
                request_id,
                status="queued" if can_retry else "failed",
                stage="retry_queued" if can_retry else "failed",
                retry_count=retry_count,
                completed_at=None if can_retry else iso(datetime.now(UTC)),
                last_error=str(exc)[:3000],
            )
            self.store.heartbeat_runtime(calibration_status="failed", last_error=str(exc)[:3000])

    async def _preempt_preopen_for_midday(self, now: datetime) -> None:
        """Protect the 17:00 live decision point from a slow pre-open catch-up.

        Exact pre-open candidate work is individually checkpointed, so cancelling
        the task here requeues it and resumes after the time-critical midday job.
        """
        if (
            not self.current_job_task
            or self.current_job_task.done()
            or self.current_job_scan_type != "preopen"
            or not self.current_job_trade_date
        ):
            return
        midday_cutoff = self._cutoff(self.current_job_trade_date, "midday")
        if now < midday_cutoff:
            return
        queued = self.store.select(
            "live_scan_jobs",
            select="id",
            filters={
                "trade_date": f"eq.{self.current_job_trade_date.isoformat()}",
                "scan_type": "eq.midday",
                "status": "eq.queued",
                "cutoff_at": f"lte.{iso(now)}",
            },
            limit=1,
        )
        if not queued:
            return
        logger.warning(
            "Pausing pre-open job %s so the due 17:00 job can run; checkpoints are preserved",
            self.current_job_id,
        )
        self.current_job_task.cancel()
        await asyncio.gather(self.current_job_task, return_exceptions=True)
        self.current_job_task = None
        self.current_job_id = None
        self.current_job_scan_type = None
        self.current_job_trade_date = None

    def _cutoff(self, trade_date: date, scan_type: str) -> datetime:
        if scan_type == "preopen":
            local_time = time(settings.preopen_decision_hour, settings.preopen_decision_minute)
        else:
            local_time = time(settings.midday_decision_hour, settings.midday_decision_minute)
        return datetime.combine(trade_date, local_time, self.london).astimezone(UTC)

    def _market_times(self, row: dict[str, Any]) -> tuple[datetime, datetime]:
        d = calendar_date(row)
        return (
            datetime.combine(d, calendar_time(row, "open", "09:30"), ET).astimezone(UTC),
            datetime.combine(d, calendar_time(row, "close", "16:00"), ET).astimezone(UTC),
        )

    async def _ensure_due_jobs(self, now: datetime) -> None:
        today_et = now.astimezone(ET).date()
        start = today_et - timedelta(days=max(0, settings.missed_scan_lookback_days))
        rows = await self.alpaca.get_calendar(start, today_et)
        self.last_calendar_rows = {calendar_date(row): row for row in rows}
        queued = 0
        for row in rows:
            d = calendar_date(row)
            market_open, _ = self._market_times(row)
            for scan_type in ("preopen", "midday"):
                cutoff = self._cutoff(d, scan_type)
                # The worker never creates or claims a job before its frozen cutoff.
                if cutoff > now:
                    continue
                existing = self.store.select(
                    "live_scan_jobs",
                    select="id,status",
                    filters={
                        "trade_date": f"eq.{d.isoformat()}",
                        "scan_type": f"eq.{scan_type}",
                        "cutoff_at": f"eq.{iso(cutoff)}",
                    },
                    limit=1,
                )
                if existing:
                    continue
                if scan_type == "preopen" and cutoff >= market_open:
                    self.store.insert(
                        "live_scan_jobs",
                        {
                            "trade_date": d.isoformat(),
                            "scan_type": scan_type,
                            "cutoff_at": iso(cutoff),
                            "source": "scheduled_rest",
                            "status": "skipped",
                            "stage": "cutoff_not_preopen",
                            "completed_at": iso(now),
                            "last_error": "14:00 London was not before the official US open",
                            "parameters": {"data_mode": settings.scanner_data_mode},
                        },
                    )
                    continue
                source = "scheduled_rest" if d == today_et else "scheduled_catchup_rest"
                self.store.enqueue_job(
                    trade_date=d.isoformat(),
                    scan_type=scan_type,
                    cutoff_at=iso(cutoff),
                    source=source,
                    parameters={
                        "data_mode": settings.scanner_data_mode,
                        "reconstructed_after_cutoff": now > cutoff + timedelta(minutes=1),
                    },
                )
                queued += 1
        if queued:
            logger.info("Queued %d due REST scan job(s)", queued)

    async def _run_job(self, job: dict[str, Any]) -> None:
        job_id = str(job["id"])
        logger.info("Running REST %s job %s", job.get("scan_type"), job_id)
        try:
            cutoff = parse_ts(job["cutoff_at"])
            now = datetime.now(UTC)
            if cutoff > now:
                raise RuntimeError("Scheduler guard rejected a job before its cutoff")
            settle_until = cutoff + timedelta(seconds=settings.rest_cutoff_settle_seconds)
            if now < settle_until:
                await asyncio.sleep((settle_until - now).total_seconds())
            if job.get("scan_type") == "preopen":
                await self._run_preopen_job(job)
            elif job.get("scan_type") == "midday":
                await self._run_midday_job(job)
            else:
                raise RuntimeError(f"Unsupported scan type: {job.get('scan_type')}")
        except asyncio.CancelledError:
            self.store.update_job(
                job_id,
                status="queued",
                stage="worker_shutdown_resume",
                last_error="Worker stopped; job queued to resume from REST batch checkpoints",
            )
            raise
        except JobCancelled:
            self.store.update_job(
                job_id,
                status="cancelled",
                stage="cancelled_by_user",
                completed_at=iso(datetime.now(UTC)),
            )
        except Exception as exc:
            logger.exception("Job %s failed", job_id)
            current = self.store.select("live_scan_jobs", filters={"id": f"eq.{job_id}"}, limit=1)
            self.store.mark_job_failure(current[0] if current else job, exc)

    async def _universe_for_job(self, job: dict[str, Any]) -> tuple[list[str], int]:
        job_id = str(job["id"])
        phase = "universe"
        self.store.ensure_scan_batches(job_id, phase, [("000000", [])])
        batch = self.store.scan_batches(job_id, phase)[0]
        if batch.get("status") == "completed" and batch.get("storage_path"):
            payload = self.store.load_job_artifact(str(batch["storage_path"]))
            if payload:
                self.job_asset_metadata[job_id] = {
                    str(k): dict(v) for k, v in (payload.get("assets") or {}).items()
                }
                return list(payload.get("symbols") or []), int(payload.get("excluded_count") or 0)

        self.store.assert_job_active(job_id)
        self.store.update_scan_batch(job_id, phase, "000000", status="processing", last_error=None)
        verification = await self.alpaca.verify_feed(settings.scanner_feed)
        if not verification.get("ok"):
            raise SubscriptionError(verification.get("error") or "SIP REST entitlement validation failed")
        trade_date = date.fromisoformat(str(job["trade_date"]))
        assets = await self.alpaca.get_assets()
        excluded: set[str] = set()
        try:
            actions = await self.alpaca.get_corporate_actions(
                start=trade_date,
                end=trade_date,
                types="forward_split,reverse_split,unit_split",
            )
            for action in actions:
                for key in ("symbol", "old_symbol", "new_symbol"):
                    value = str(action.get(key) or "").upper().strip()
                    if value:
                        excluded.add(value)
        except Exception as exc:
            logger.warning("Corporate-action exclusion unavailable for %s: %s", trade_date, exc)
        symbols = sorted(
            str(row["symbol"]) for row in assets
            if str(row.get("symbol") or "") not in excluded
        )
        asset_map = {
            str(row.get("symbol")): {
                "symbol": row.get("symbol"),
                "name": row.get("name"),
                "exchange": row.get("exchange"),
                "tradable": bool(row.get("tradable")),
                "fractionable": bool(row.get("fractionable")),
                "status": row.get("status"),
                "class": row.get("class") or row.get("asset_class"),
                "attributes": row.get("attributes") or [],
            }
            for row in assets
            if str(row.get("symbol") or "") in symbols
        }
        self.job_asset_metadata[job_id] = asset_map
        payload = {
            "trade_date": trade_date.isoformat(),
            "symbols": symbols,
            "assets": asset_map,
            "excluded_count": len(excluded),
            "created_at": iso(datetime.now(UTC)),
        }
        path = self.store.save_job_artifact(job_id, phase, "000000", payload)
        self.store.update_scan_batch(
            job_id,
            phase,
            "000000",
            status="completed",
            storage_path=path,
            row_count=len(symbols),
            completed_at=iso(datetime.now(UTC)),
        )
        self.store.update_job(job_id, universe_count=len(symbols), stage="universe_ready")
        self.store.heartbeat_runtime(
            universe_count=len(symbols),
            corporate_action_excluded_count=len(excluded),
            feed=settings.scanner_feed,
            data_mode=settings.scanner_data_mode,
        )
        return symbols, len(excluded)

    async def _coarse_state(
        self,
        job: dict[str, Any],
        symbols: list[str],
        calendar_row: dict[str, Any],
    ) -> DailyScannerState:
        job_id = str(job["id"])
        scan_type = str(job["scan_type"])
        phase = f"coarse_{scan_type}"
        batches = [
            (f"{index:06d}", batch)
            for index, batch in enumerate(chunks(symbols, settings.rest_symbol_batch_size))
        ]
        self.store.ensure_scan_batches(job_id, phase, batches)
        rows = self.store.scan_batches(job_id, phase)
        pending = [row for row in rows if row.get("status") != "completed" or not row.get("storage_path")]
        cutoff = parse_ts(job["cutoff_at"])
        trade_date = date.fromisoformat(str(job["trade_date"]))
        market_open, _ = self._market_times(calendar_row)
        minute_start = (
            datetime.combine(trade_date, time(4, 0), ET).astimezone(UTC)
            if scan_type == "preopen" else market_open
        )
        daily_start = datetime.combine(
            trade_date - timedelta(days=settings.prior_close_lookback_days),
            time(0, 0), ET,
        ).astimezone(UTC)
        daily_end = datetime.combine(trade_date, time(0, 0), ET).astimezone(UTC)
        semaphore = asyncio.Semaphore(settings.effective_batch_concurrency)
        progress_lock = asyncio.Lock()
        completed_before = len(rows) - len(pending)
        processed_batches = completed_before

        async def one(batch_row: dict[str, Any]) -> None:
            nonlocal processed_batches
            key = str(batch_row["batch_key"])
            batch_symbols = [str(s) for s in (batch_row.get("symbols") or [])]
            async with semaphore:
                self.store.assert_job_active(job_id)
                self.store.update_scan_batch(job_id, phase, key, status="processing", last_error=None)
                try:
                    daily_task = self.alpaca.get_bars(
                        batch_symbols,
                        start=daily_start,
                        end=daily_end,
                        timeframe="1Day",
                        feed=settings.scanner_feed,
                        adjustment="raw",
                    )
                    minute_task = self.alpaca.get_bars(
                        batch_symbols,
                        start=minute_start,
                        end=cutoff,
                        timeframe="1Min",
                        feed=settings.scanner_feed,
                        adjustment="raw",
                    )
                    daily_bars, minute_bars = await asyncio.gather(daily_task, minute_task)
                    prior: dict[str, float] = {}
                    coarse: dict[str, Any] = {}
                    for symbol in batch_symbols:
                        candidates: list[tuple[datetime, float]] = []
                        for bar in daily_bars.get(symbol) or []:
                            ts = parse_ts(bar.get("t") or bar.get("timestamp")).astimezone(ET)
                            close = float(bar.get("c") if bar.get("c") is not None else bar.get("close") or 0)
                            if ts.date() < trade_date and close > 0:
                                candidates.append((ts, close))
                        if candidates:
                            candidates.sort(key=lambda item: item[0])
                            prior[symbol] = candidates[-1][1]
                        state = CoarseSymbolState()
                        for bar in minute_bars.get(symbol) or []:
                            ts = parse_ts(bar.get("t") or bar.get("timestamp"))
                            if ts < cutoff:
                                state.update_bar(bar)
                        if state.last_price and state.volume > 0:
                            coarse[symbol] = state.to_json()
                    payload = {
                        "trade_date": trade_date.isoformat(),
                        "scan_type": scan_type,
                        "cutoff_at": iso(cutoff),
                        "symbols_requested": len(batch_symbols),
                        "prior_closes": prior,
                        "coarse": coarse,
                    }
                    path = self.store.save_job_artifact(job_id, phase, key, payload)
                    self.store.update_scan_batch(
                        job_id,
                        phase,
                        key,
                        status="completed",
                        storage_path=path,
                        row_count=len(coarse),
                        completed_at=iso(datetime.now(UTC)),
                    )
                    async with progress_lock:
                        processed_batches += 1
                        self.store.update_job(
                            job_id,
                            stage="rest_coarse_screen",
                            processed_count=processed_batches,
                            candidate_count=len(rows),
                        )
                except Exception as exc:
                    self.store.update_scan_batch(
                        job_id,
                        phase,
                        key,
                        status="failed",
                        retry_count=int(batch_row.get("retry_count") or 0) + 1,
                        last_error=str(exc)[:3000],
                    )
                    raise

        if pending:
            results = await asyncio.gather(*(one(row) for row in pending), return_exceptions=True)
            errors = [result for result in results if isinstance(result, BaseException)]
            if errors:
                if any(isinstance(error, JobCancelled) for error in errors):
                    raise JobCancelled(f"Job {job_id} was cancelled")
                raise RuntimeError(
                    f"{len(errors)} REST coarse batch(es) failed; completed batches remain checkpointed. First: {errors[0]}"
                )

        state = DailyScannerState(trade_date=trade_date.isoformat())
        completed_rows = self.store.scan_batches(job_id, phase)
        for row in completed_rows:
            path = row.get("storage_path")
            if row.get("status") != "completed" or not path:
                continue
            payload = self.store.load_job_artifact(str(path))
            if not payload:
                raise RuntimeError(f"Completed batch artifact is missing: {path}")
            state.prior_closes.update(
                {str(k): float(v) for k, v in (payload.get("prior_closes") or {}).items()}
            )
            for symbol, value in (payload.get("coarse") or {}).items():
                state.coarse[str(symbol)] = CoarseSymbolState.from_json(value)
        state.bar_messages = sum(len(value.closes_by_minute) for value in state.coarse.values())
        self.store.update_job(
            job_id,
            stage="coarse_screen_complete",
            universe_count=len(symbols),
            processed_count=len(completed_rows),
            candidate_count=len(state.coarse),
        )
        self.store.heartbeat_runtime(
            symbols_observed=len(state.coarse),
            bars_seen=state.bar_messages,
            rest_batches_completed=len(completed_rows),
            rest_batches_pending=0,
        )
        return state

    def _model_for_job(self, job: dict[str, Any]) -> EmpiricalContinuationModel:
        trade_date = datetime.combine(
            date.fromisoformat(str(job["trade_date"])), time(0, 0), UTC
        )
        return EmpiricalContinuationModel(
            self.store.model_training_rows(limit=100000),
            model_version=settings.model_version,
            current_trade_date=trade_date,
            target_net_pct=settings.target_net_return_pct,
            cost_buffer_pct=settings.total_cost_buffer_pct,
            min_effective_samples=settings.model_min_effective_samples,
            min_distinct_dates=settings.model_min_distinct_dates,
            max_neighbours=settings.model_max_neighbours,
            min_probability=settings.model_min_probability,
            min_lower_bound=settings.model_min_probability_lower_bound,
            min_expected_net_return_pct=settings.model_min_expected_net_return_pct,
            max_probability_loss_5pct=settings.model_max_probability_loss_5pct,
            recency_half_life_days=settings.model_recency_half_life_days,
            exclude_same_symbol=settings.model_exclude_same_symbol,
        )

    def _quality_reasons(self, job_id: str, alert: dict[str, Any]) -> list[str]:
        reasons: list[str] = []
        symbol = str(alert.get("symbol") or "")
        metadata = self.job_asset_metadata.get(job_id, {}).get(symbol, {})
        name = str(metadata.get("name") or "").upper()
        blocked = ("WARRANT", "RIGHT", " UNIT", "PREFERRED", "DEPOSITARY")
        if any(token in name for token in blocked):
            reasons.append("non_ordinary_security")
        if metadata and not bool(metadata.get("tradable", True)):
            reasons.append("not_currently_tradable")
        price = float(alert.get("price") or 0)
        if metadata and not bool(metadata.get("fractionable")) and price > settings.position_notional_usd:
            reasons.append("position_too_small_for_non_fractionable_share")
        details = alert.get("details") or {}
        exact = details.get("exact_metrics") or {}
        spread = exact.get("spread_bps")
        if spread is None:
            spread = exact.get("median_spread_bps")
        ask_notional = exact.get("ask_notional")
        if ask_notional is None:
            ask_notional = exact.get("last_ask_notional")
        if spread is None:
            reasons.append("no_executable_spread_measure")
        elif float(spread) > settings.maximum_spread_bps:
            reasons.append("spread_above_gate")
        if ask_notional is None:
            reasons.append("no_displayed_ask_liquidity")
        elif float(ask_notional) < settings.minimum_displayed_notional_usd:
            reasons.append("displayed_ask_liquidity_below_gate")
        flags = set(alert.get("quality_flags") or [])
        if "pagination_cap_reached" in flags or "minute_bar_price_proxy" in flags:
            reasons.append("data_quality_not_trade_grade")
        return sorted(set(reasons))

    def _score_alert_rows(
        self,
        job: dict[str, Any],
        alerts: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        job_id = str(job["id"])
        model = self._model_for_job(job)
        calibration_only = bool((job.get("parameters") or {}).get("calibration_only"))
        scored: list[dict[str, Any]] = []
        for alert in alerts:
            quality_reasons = self._quality_reasons(job_id, alert)
            prediction = model.predict(
                alert,
                quality_reasons=quality_reasons,
                force_research_only=calibration_only,
            )
            fields = prediction.to_dict()
            expected = fields.get("expected_net_return_pct")
            details = dict(alert.get("details") or {})
            details["prediction"] = fields
            details["asset_metadata"] = self.job_asset_metadata.get(job_id, {}).get(str(alert.get("symbol") or ""), {})
            exact = details.get("exact_metrics") or {}
            spread = exact.get("spread_bps") if exact.get("spread_bps") is not None else exact.get("median_spread_bps")
            ask_notional = exact.get("ask_notional") if exact.get("ask_notional") is not None else exact.get("last_ask_notional")
            alert.update(
                {
                    "trigger_name": (
                        "preopen_activity_liquidity_volatility"
                        if alert.get("scan_type") == "preopen"
                        else "midday_return_from_prior_close"
                    ),
                    "target_net_pct": settings.target_net_return_pct,
                    "cost_buffer_pct": settings.total_cost_buffer_pct,
                    "gross_target_pct": settings.gross_target_pct,
                    "position_size_gbp": settings.position_size_gbp,
                    "expected_profit_gbp": (
                        settings.position_size_gbp * float(expected) / 100.0
                        if expected is not None else None
                    ),
                    "spread_bps": spread,
                    "displayed_ask_notional_usd": ask_notional,
                    "security_eligible": not any(reason in quality_reasons for reason in {
                        "non_ordinary_security", "not_currently_tradable",
                        "position_too_small_for_non_fractionable_share",
                    }),
                    "details": details,
                    **fields,
                }
            )
            scored.append(alert)
        scored.sort(
            key=lambda row: (
                0 if row.get("decision") == "trade" else 1,
                -(float(row.get("predicted_success_probability") or -1)),
                -(float(row.get("expected_net_return_pct") or -999)),
                str(row.get("symbol") or ""),
            )
        )
        for rank, row in enumerate(scored, 1):
            row["rank"] = rank
        return scored

    async def _run_preopen_job(self, job: dict[str, Any]) -> None:
        job_id = str(job["id"])
        trade_date = date.fromisoformat(str(job["trade_date"]))
        calendar_row = self.last_calendar_rows.get(trade_date)
        if not calendar_row:
            rows = await self.alpaca.get_calendar(trade_date, trade_date)
            if not rows:
                raise RuntimeError("No Alpaca market calendar row for the requested date")
            calendar_row = rows[0]
        symbols, _ = await self._universe_for_job(job)
        state = await self._coarse_state(job, symbols, calendar_row)
        cutoff = parse_ts(job["cutoff_at"])

        existing = self.store.select_all(
            "live_scan_candidates",
            filters={"job_id": f"eq.{job_id}"},
            order="symbol.asc",
        )
        if not existing:
            shortlist = shortlist_preopen(state, limit=settings.preopen_exact_candidate_limit)
            rows = [
                {
                    "job_id": job_id,
                    "symbol": row["symbol"],
                    "status": "pending",
                    "coarse_metrics": row,
                }
                for row in shortlist
            ]
            if rows:
                self.store.insert("live_scan_candidates", rows)
            existing = rows
        self.store.update_job(
            job_id,
            stage="exact_feature_collection",
            candidate_count=len(existing),
            processed_count=sum(1 for row in existing if row.get("status") in {"completed", "skipped"}),
        )

        pending = self.store.select_all(
            "live_scan_candidates",
            filters={"job_id": f"eq.{job_id}", "status": "in.(pending,processing,failed)"},
            order="symbol.asc",
        )
        semaphore = asyncio.Semaphore(settings.effective_detail_concurrency)
        progress_lock = asyncio.Lock()
        processed = len(existing) - len(pending)
        start = datetime.combine(trade_date, time(4, 0), ET).astimezone(UTC)
        feature_end = cutoff + timedelta(seconds=1)

        async def one(candidate: dict[str, Any]) -> None:
            nonlocal processed
            symbol = str(candidate["symbol"])
            async with semaphore:
                self.store.assert_job_active(job_id)
                self.store.update(
                    "live_scan_candidates",
                    {"job_id": f"eq.{job_id}", "symbol": f"eq.{symbol}"},
                    {"status": "processing", "last_error": None},
                )
                acc = FrozenPreopenAccumulator(feature_end)

                async def trades() -> None:
                    async for page in self.alpaca.iter_trades(
                        symbol,
                        start=start,
                        end=feature_end,
                        feed=settings.scanner_feed,
                        max_pages=settings.max_detail_pages_per_symbol,
                    ):
                        self.store.assert_job_active(job_id)
                        acc.trade_pages += 1
                        for row in page:
                            acc.add_trade(row)

                async def quotes() -> None:
                    async for page in self.alpaca.iter_quotes(
                        symbol,
                        start=start,
                        end=feature_end,
                        feed=settings.scanner_feed,
                        max_pages=settings.max_detail_pages_per_symbol,
                    ):
                        self.store.assert_job_active(job_id)
                        acc.quote_pages += 1
                        for row in page:
                            acc.add_quote(row)

                try:
                    await asyncio.gather(trades(), quotes())
                    acc.truncated = (
                        acc.trade_pages >= settings.max_detail_pages_per_symbol
                        or acc.quote_pages >= settings.max_detail_pages_per_symbol
                    )
                    summary = acc.summary()
                    if not summary:
                        values = {
                            "status": "skipped",
                            "quality_flags": ["insufficient_trade_or_quote_data"],
                            "exact_metrics": {},
                            "signal_match": False,
                            "last_error": None,
                        }
                    else:
                        flags = ["rest_reconstructed_at_frozen_cutoff"]
                        if acc.truncated:
                            flags.append("pagination_cap_reached")
                        score = float(summary["score"])
                        values = {
                            "status": "completed",
                            "quality_flags": flags,
                            "exact_metrics": summary,
                            "signal_value": score,
                            "signal_match": score >= PREOPEN_THRESHOLD,
                            "last_error": None,
                        }
                    self.store.update(
                        "live_scan_candidates",
                        {"job_id": f"eq.{job_id}", "symbol": f"eq.{symbol}"},
                        values,
                    )
                except Exception as exc:
                    self.store.update(
                        "live_scan_candidates",
                        {"job_id": f"eq.{job_id}", "symbol": f"eq.{symbol}"},
                        {"status": "failed", "last_error": str(exc)[:3000]},
                    )
                    raise
                finally:
                    async with progress_lock:
                        processed += 1
                        self.store.update_job(job_id, stage="exact_feature_collection", processed_count=processed)

        if pending:
            results = await asyncio.gather(*(one(row) for row in pending), return_exceptions=True)
            errors = [result for result in results if isinstance(result, BaseException)]
            if errors:
                if any(isinstance(error, JobCancelled) for error in errors):
                    raise JobCancelled(f"Job {job_id} was cancelled")
                raise RuntimeError(
                    f"{len(errors)} exact candidate(s) failed; completed candidates remain checkpointed. First: {errors[0]}"
                )

        matched = self.store.select_all(
            "live_scan_candidates",
            filters={"job_id": f"eq.{job_id}", "signal_match": "eq.true"},
            order="signal_value.desc",
        )
        alerts = []
        for rank, row in enumerate(matched, 1):
            symbol = str(row["symbol"])
            exact = row.get("exact_metrics") or {}
            coarse = row.get("coarse_metrics") or {}
            alerts.append(
                {
                    "job_id": job_id,
                    "trade_date": job["trade_date"],
                    "scan_type": "preopen",
                    "symbol": symbol,
                    "rank": rank,
                    "signal_value": row["signal_value"],
                    "threshold_value": PREOPEN_THRESHOLD,
                    "price": exact.get("last_trade_price"),
                    "prior_close": state.prior_closes.get(symbol),
                    "details": {"exact_metrics": exact, "coarse_metrics": coarse, "data_mode": "sip_rest_only"},
                    "quality_flags": row.get("quality_flags") or [],
                }
            )
        alerts = self._score_alert_rows(job, alerts)
        await self._complete_job_with_alerts(job, alerts, state, "preopen")

    async def _run_midday_job(self, job: dict[str, Any]) -> None:
        job_id = str(job["id"])
        trade_date = date.fromisoformat(str(job["trade_date"]))
        calendar_row = self.last_calendar_rows.get(trade_date)
        if not calendar_row:
            rows = await self.alpaca.get_calendar(trade_date, trade_date)
            if not rows:
                raise RuntimeError("No Alpaca market calendar row for the requested date")
            calendar_row = rows[0]
        symbols, _ = await self._universe_for_job(job)
        state = await self._coarse_state(job, symbols, calendar_row)
        cutoff = parse_ts(job["cutoff_at"])
        market_open, _ = self._market_times(calendar_row)

        existing = self.store.select_all(
            "live_scan_candidates",
            filters={"job_id": f"eq.{job_id}"},
            order="symbol.asc",
        )
        if not existing:
            candidate_rows = []
            for symbol, coarse_state in state.coarse.items():
                prior = state.prior_closes.get(symbol)
                ret = coarse_state.return_pct(prior)
                if ret is None or ret < settings.midday_watch_threshold_pct:
                    continue
                candidate_rows.append(
                    {
                        "job_id": job_id,
                        "symbol": symbol,
                        "status": "pending",
                        "coarse_metrics": {
                            "coarse_return_pct": ret,
                            "coarse_volume": coarse_state.volume,
                            "last_price": coarse_state.last_price,
                            "last_bar_at": coarse_state.last_bar_at,
                            "prior_close": prior,
                        },
                    }
                )
            if candidate_rows:
                self.store.insert("live_scan_candidates", candidate_rows)
            existing = candidate_rows
        self.store.update_job(
            job_id,
            stage="exact_midday_prices",
            candidate_count=len(existing),
            processed_count=sum(1 for row in existing if row.get("status") in {"completed", "skipped"}),
        )

        pending = self.store.select_all(
            "live_scan_candidates",
            filters={"job_id": f"eq.{job_id}", "status": "in.(pending,processing,failed)"},
            order="symbol.asc",
        )
        semaphore = asyncio.Semaphore(settings.effective_detail_concurrency)
        progress_lock = asyncio.Lock()
        processed = len(existing) - len(pending)
        exact_start = max(market_open, cutoff - timedelta(minutes=settings.midday_exact_lookback_minutes))
        feature_end = cutoff + timedelta(seconds=1)

        async def one(candidate: dict[str, Any]) -> None:
            nonlocal processed
            symbol = str(candidate["symbol"])
            coarse = candidate.get("coarse_metrics") or {}
            async with semaphore:
                self.store.assert_job_active(job_id)
                self.store.update(
                    "live_scan_candidates",
                    {"job_id": f"eq.{job_id}", "symbol": f"eq.{symbol}"},
                    {"status": "processing", "last_error": None},
                )
                try:
                    last_trade: tuple[datetime, float] | None = None
                    last_quote: tuple[datetime, float, float, int, int] | None = None
                    trade_pages = 0
                    quote_pages = 0

                    async def collect_trades() -> None:
                        nonlocal last_trade, trade_pages
                        async for page in self.alpaca.iter_trades(
                            symbol,
                            start=exact_start,
                            end=feature_end,
                            feed=settings.scanner_feed,
                            max_pages=settings.max_detail_pages_per_symbol,
                        ):
                            trade_pages += 1
                            for item in page:
                                ts = parse_ts(item.get("t") or item.get("timestamp"))
                                price = float(item.get("p") if item.get("p") is not None else item.get("price") or 0)
                                if ts < feature_end and price > 0 and (last_trade is None or ts >= last_trade[0]):
                                    last_trade = (ts, price)

                    async def collect_quotes() -> None:
                        nonlocal last_quote, quote_pages
                        quote_start = max(exact_start, cutoff - timedelta(minutes=10))
                        async for page in self.alpaca.iter_quotes(
                            symbol,
                            start=quote_start,
                            end=feature_end,
                            feed=settings.scanner_feed,
                            max_pages=settings.max_detail_pages_per_symbol,
                        ):
                            quote_pages += 1
                            for item in page:
                                ts = parse_ts(item.get("t") or item.get("timestamp"))
                                bid = float(item.get("bp") if item.get("bp") is not None else item.get("bid_price") or 0)
                                ask = float(item.get("ap") if item.get("ap") is not None else item.get("ask_price") or 0)
                                bid_size = int(item.get("bs") if item.get("bs") is not None else item.get("bid_size") or 0)
                                ask_size = int(item.get("as") if item.get("as") is not None else item.get("ask_size") or 0)
                                if ts < feature_end and bid > 0 and ask >= bid and (last_quote is None or ts >= last_quote[0]):
                                    last_quote = (ts, bid, ask, bid_size, ask_size)

                    await asyncio.gather(collect_trades(), collect_quotes())
                    prior = float(coarse.get("prior_close") or 0)
                    price = last_trade[1] if last_trade else float(coarse.get("last_price") or 0)
                    if prior <= 0 or price <= 0:
                        values = {
                            "status": "skipped",
                            "signal_match": False,
                            "quality_flags": ["missing_prior_close_or_cutoff_price"],
                            "last_error": None,
                        }
                    else:
                        ret = (price / prior - 1.0) * 100.0
                        quality = "exact_trade" if last_trade else "latest_completed_minute_bar"
                        flags = ["rest_reconstructed_at_frozen_cutoff"]
                        if not last_trade:
                            flags.append("minute_bar_price_proxy")
                        values = {
                            "status": "completed",
                            "signal_value": ret,
                            "signal_match": ret > MIDDAY_THRESHOLD_PCT,
                            "exact_metrics": {
                                "price": price,
                                "prior_close": prior,
                                "return_pct": ret,
                                "quality": quality,
                                "exact_trade_timestamp": last_trade[0].isoformat() if last_trade else None,
                                "trade_pages": trade_pages,
                                "quote_pages": quote_pages,
                                "bid_price": last_quote[1] if last_quote else None,
                                "ask_price": last_quote[2] if last_quote else None,
                                "bid_size": last_quote[3] if last_quote else None,
                                "ask_size": last_quote[4] if last_quote else None,
                                "ask_notional": (last_quote[2] * last_quote[4]) if last_quote else None,
                                "quote_timestamp": last_quote[0].isoformat() if last_quote else None,
                                "spread_bps": (
                                    (last_quote[2] - last_quote[1]) / ((last_quote[2] + last_quote[1]) / 2.0) * 10000.0
                                    if last_quote and (last_quote[2] + last_quote[1]) > 0 else None
                                ),
                            },
                            "quality_flags": flags,
                            "last_error": None,
                        }
                    self.store.update(
                        "live_scan_candidates",
                        {"job_id": f"eq.{job_id}", "symbol": f"eq.{symbol}"},
                        values,
                    )
                except Exception as exc:
                    self.store.update(
                        "live_scan_candidates",
                        {"job_id": f"eq.{job_id}", "symbol": f"eq.{symbol}"},
                        {"status": "failed", "last_error": str(exc)[:3000]},
                    )
                    raise
                finally:
                    async with progress_lock:
                        processed += 1
                        self.store.update_job(job_id, stage="exact_midday_prices", processed_count=processed)

        if pending:
            results = await asyncio.gather(*(one(row) for row in pending), return_exceptions=True)
            errors = [result for result in results if isinstance(result, BaseException)]
            if errors:
                if any(isinstance(error, JobCancelled) for error in errors):
                    raise JobCancelled(f"Job {job_id} was cancelled")
                raise RuntimeError(
                    f"{len(errors)} midday candidate(s) failed; completed candidates remain checkpointed. First: {errors[0]}"
                )

        matched = self.store.select_all(
            "live_scan_candidates",
            filters={"job_id": f"eq.{job_id}", "signal_match": "eq.true"},
            order="signal_value.desc",
        )
        alerts = []
        for rank, row in enumerate(matched, 1):
            exact = row.get("exact_metrics") or {}
            alerts.append(
                {
                    "job_id": job_id,
                    "trade_date": job["trade_date"],
                    "scan_type": "midday",
                    "symbol": row["symbol"],
                    "rank": rank,
                    "signal_value": row["signal_value"],
                    "threshold_value": MIDDAY_THRESHOLD_PCT,
                    "price": exact.get("price"),
                    "prior_close": exact.get("prior_close"),
                    "details": {"exact_metrics": exact, "coarse_metrics": row.get("coarse_metrics") or {}, "data_mode": "sip_rest_only"},
                    "quality_flags": row.get("quality_flags") or [],
                }
            )
        alerts = self._score_alert_rows(job, alerts)
        await self._complete_job_with_alerts(job, alerts, state, "midday")

    async def _complete_job_with_alerts(
        self,
        job: dict[str, Any],
        alerts: list[dict[str, Any]],
        state: DailyScannerState,
        scan_type: str,
    ) -> None:
        job_id = str(job["id"])
        if alerts:
            self.store.upsert("live_signal_alerts", alerts, on_conflict="job_id,symbol")
            review_due = await self._review_due_at(str(job["trade_date"]))
            self.store.queue_outcomes_for_job(job_id, review_due)

        trade_rows = [row for row in alerts if row.get("decision") == "trade"]
        watch_rows = [row for row in alerts if row.get("decision") in {"watch", "research"}]
        notification_rows = trade_rows
        if settings.notify_watch_candidates and not notification_rows:
            notification_rows = watch_rows
        top = [
            {
                "symbol": row["symbol"],
                "signal_value": row["signal_value"],
                "price": row.get("price"),
                "decision": row.get("decision"),
                "probability": row.get("predicted_success_probability"),
                "lower_bound": row.get("probability_lower_bound"),
                "expected_net_return_pct": row.get("expected_net_return_pct"),
                "confidence_grade": row.get("confidence_grade"),
            }
            for row in notification_rows
        ]
        cutoff = parse_ts(job["cutoff_at"])
        signal_name = "14:00 pre-open candidate" if scan_type == "preopen" else "17:00 continuation candidate"
        coverage = (
            f"SIP REST reconstruction; {len(state.coarse)} observed of "
            f"{len(state.prior_closes)} symbols with prior closes"
        )
        text = format_signal_digest(
            signal_name=signal_name,
            trade_date=str(job["trade_date"]),
            cutoff_local=cutoff.astimezone(self.london).strftime("%H:%M %Z"),
            rows=top,
            total_matches=len(alerts),
            dashboard_url=settings.public_base_url,
            coverage_note=(
                f"{coverage}; {len(trade_rows)} trade-grade, {len(watch_rows)} watch/research. "
                "No daily stock-count cap is applied."
            ),
        )
        is_historical_catchup = (
            date.fromisoformat(str(job["trade_date"]))
            < datetime.now(UTC).astimezone(ET).date()
        )
        if is_historical_catchup or bool((job.get("parameters") or {}).get("calibration_only")):
            delivery = {
                "dashboard": {
                    "ok": True,
                    "note": "Historical calibration recorded without sending a stale external alert",
                }
            }
        elif notification_rows:
            delivery = await self.notifier.send(
                title=f"Alpaca {signal_name}",
                text=text,
                payload={
                    "job_id": job_id,
                    "trigger_matches": len(alerts),
                    "trade_grade": len(trade_rows),
                    "watch": len(watch_rows),
                    "rows": top,
                    "data_mode": "sip_rest_only",
                },
            )
        else:
            delivery = {"dashboard": {"ok": True, "note": "No trade-grade candidate; dashboard only"}}
        self.store.update_job(
            job_id,
            status="completed",
            stage="completed",
            processed_count=max(int(job.get("processed_count") or 0), len(state.coarse)),
            signal_count=len(alerts),
            completed_at=iso(datetime.now(UTC)),
            delivery_results=delivery,
            coverage_note=coverage,
            parameters={
                **(job.get("parameters") or {}),
                "trade_grade_count": len(trade_rows),
                "watch_count": len(watch_rows),
                "target_net_pct": settings.target_net_return_pct,
                "cost_buffer_pct": settings.total_cost_buffer_pct,
                "model_version": settings.model_version,
            },
        )
        logger.info(
            "Completed %s job %s: %d trigger matches, %d trade-grade",
            scan_type,
            job_id,
            len(alerts),
            len(trade_rows),
        )

    async def _review_due_at(self, trade_date_text: str) -> str:
        d = date.fromisoformat(trade_date_text)
        row = self.last_calendar_rows.get(d)
        if not row:
            rows = await self.alpaca.get_calendar(d, d)
            row = rows[0] if rows else {"date": d.isoformat(), "close": "16:00"}
        _, close_at = self._market_times(row)
        return iso(close_at + timedelta(minutes=settings.performance_review_delay_minutes))

    async def _run_outcome_review(self, outcome: dict[str, Any]) -> None:
        outcome_id = int(outcome["id"])
        try:
            self.store.assert_outcome_active(outcome_id)
            alerts = self.store.select(
                "live_signal_alerts",
                filters={"id": f"eq.{outcome['alert_id']}"},
                limit=1,
            )
            if not alerts:
                raise RuntimeError("The source live alert no longer exists")
            alert = alerts[0]
            jobs = self.store.select(
                "live_scan_jobs",
                select="cutoff_at",
                filters={"id": f"eq.{alert['job_id']}"},
                limit=1,
            )
            if not jobs:
                raise RuntimeError("The source live scan job no longer exists")
            cutoff = parse_ts(jobs[0]["cutoff_at"])
            trade_date = date.fromisoformat(str(alert["trade_date"]))
            rows = await self.alpaca.get_calendar(trade_date, trade_date)
            row = rows[0] if rows else {"date": trade_date.isoformat(), "close": "16:00"}
            _, close_at = self._market_times(row)
            end = close_at + timedelta(minutes=1)
            self.store.update_outcome(
                outcome_id,
                status="running",
                stage="collecting_fully_paginated_minute_bars",
            )
            bars = await self.alpaca.get_bars(
                [str(alert["symbol"])],
                start=cutoff,
                end=end,
                timeframe="1Min",
                feed=settings.scanner_feed,
                adjustment="raw",
            )
            self.store.assert_outcome_active(outcome_id)
            market_open_at, _ = self._market_times(row)
            result = calculate_net_target_outcome(
                scan_type=str(alert.get("scan_type") or ""),
                signal_at=cutoff,
                signal_price=alert.get("price"),
                market_open_at=market_open_at,
                target_net_pct=float(alert.get("target_net_pct") or settings.target_net_return_pct),
                cost_buffer_pct=float(alert.get("cost_buffer_pct") or settings.total_cost_buffer_pct),
                bars=bars.get(str(alert["symbol"])) or [],
            )
            flags = list(alert.get("quality_flags") or [])
            if result["signal_price_basis_source"] != "alert_price":
                flags.append("entry_price_proxy_used")
            self.store.update_outcome(
                outcome_id,
                status="completed",
                stage="completed",
                completed_at=iso(datetime.now(UTC)),
                quality_flags=sorted(set(flags)),
                **result,
            )
        except asyncio.CancelledError:
            self.store.update_outcome(
                outcome_id,
                status="pending",
                stage="worker_shutdown_resume",
                last_error="Worker stopped; outcome review queued to resume",
            )
            raise
        except JobCancelled:
            self.store.update_outcome(
                outcome_id,
                status="cancelled",
                stage="cancelled_by_user",
                completed_at=iso(datetime.now(UTC)),
            )
        except Exception as exc:
            logger.exception("Outcome review %s failed", outcome_id)
            current = self.store.select("live_signal_outcomes", filters={"id": f"eq.{outcome_id}"}, limit=1)
            self.store.mark_outcome_failure(current[0] if current else outcome, exc)


async def main_async() -> None:
    worker = RestScannerWorker()
    try:
        await worker.run()
    finally:
        await worker.close()


def main() -> None:
    if os.getenv("LEGACY_RETIRED", "false").strip().lower() in {"1", "true", "yes", "on"}:
        logging.getLogger(__name__).warning("Legacy scanner retired; worker exits without database access")
        return
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
