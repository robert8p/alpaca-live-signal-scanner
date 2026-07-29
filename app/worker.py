from __future__ import annotations

import asyncio
import gzip
import json
import logging
import os
import socket
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import websockets

from app.alpaca import AlpacaClient, AlpacaError, SubscriptionError
from app.config import settings
from app.notifier import Notifier, format_signal_digest
from app.signals import (
    DailyScannerState,
    FrozenPreopenAccumulator,
    MIDDAY_THRESHOLD_PCT,
    PREOPEN_THRESHOLD,
    midday_matches,
    parse_ts,
    shortlist_preopen,
    calculate_signal_outcome,
)
from app.store import JobCancelled, SupabaseStore

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("live-scanner-worker")

UTC = timezone.utc
ET = ZoneInfo("America/New_York")


def chunks(values: list[str], size: int):
    for i in range(0, len(values), size):
        yield values[i : i + size]


def iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


class LiveScannerWorker:
    def __init__(self) -> None:
        settings.validate_worker()
        self.store = SupabaseStore(settings)
        self.alpaca = AlpacaClient(settings)
        self.notifier = Notifier(settings)
        self.instance_id = f"{socket.gethostname()}-{uuid.uuid4()}"
        self.london = ZoneInfo(settings.signal_timezone)
        self.state: DailyScannerState | None = None
        self.state_lock = asyncio.Lock()
        self.assets: dict[str, dict[str, Any]] = {}
        self.corporate_action_excluded: set[str] = set()
        self.symbols: list[str] = []
        self.calendar_row: dict[str, Any] | None = None
        self.trade_date: date | None = None
        self.stream_task: asyncio.Task | None = None
        self.current_job_task: asyncio.Task | None = None
        self.current_job_id: str | None = None
        self.current_outcome_task: asyncio.Task | None = None
        self.current_outcome_id: int | None = None
        self.subscription_queue: asyncio.Queue[list[str]] = asyncio.Queue()
        self.watched_trades: set[str] = set()
        self.last_checkpoint_monotonic = 0.0
        self.last_lease_monotonic = 0.0
        self.stopping = False

    async def close(self) -> None:
        self.stopping = True
        if self.stream_task:
            self.stream_task.cancel()
            await asyncio.gather(self.stream_task, return_exceptions=True)
        if self.current_job_task:
            self.current_job_task.cancel()
            await asyncio.gather(self.current_job_task, return_exceptions=True)
        if self.current_outcome_task:
            self.current_outcome_task.cancel()
            await asyncio.gather(self.current_outcome_task, return_exceptions=True)
        self.store.release_lease(self.instance_id)
        self.store.close()
        await self.alpaca.close()
        await self.notifier.close()

    async def run(self) -> None:
        logger.info("Starting live scanner worker %s", self.instance_id)
        self.store.ensure_bucket()
        requeued = self.store.requeue_stale_jobs(settings.stale_job_minutes)
        if requeued:
            logger.warning("Requeued %d stale live scan job(s)", requeued)
        outcome_requeued = self.store.requeue_stale_outcomes(settings.stale_job_minutes)
        if outcome_requeued:
            logger.warning("Requeued %d stale outcome review(s)", outcome_requeued)
        while not self.stopping:
            try:
                acquired = self.store.acquire_lease(self.instance_id, settings.lease_seconds)
                if not acquired:
                    self.store.heartbeat_runtime(
                        worker_status="standby",
                        worker_instance_id=self.instance_id,
                        version=settings.version,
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
                        last_error=str(exc)[:3000],
                    )
                except Exception:
                    pass
                await asyncio.sleep(min(60, settings.worker_poll_seconds * 3))

    async def _iteration(self) -> None:
        now = datetime.now(UTC)
        et_date = now.astimezone(ET).date()
        if self.trade_date != et_date:
            await self._initialise_day(et_date)

        if not self.calendar_row:
            if self.current_outcome_task and self.current_outcome_task.done():
                await asyncio.gather(self.current_outcome_task, return_exceptions=True)
                self.current_outcome_task = None
                self.current_outcome_id = None
            if settings.performance_review_enabled and self.current_outcome_task is None:
                outcome = self.store.claim_next_outcome()
                if outcome:
                    self.current_outcome_id = int(outcome["id"])
                    self.current_outcome_task = asyncio.create_task(
                        self._run_outcome_review(outcome),
                        name=f"live-outcome-{outcome['id']}",
                    )
            outcome_counts = self.store.outcome_status_counts() if settings.performance_review_enabled else {}
            self.store.heartbeat_runtime(
                worker_status="reviewing_history" if self.current_outcome_task else "market_closed",
                worker_instance_id=self.instance_id,
                version=settings.version,
                feed=settings.scanner_feed,
                trade_date=self.trade_date.isoformat() if self.trade_date else None,
                market_open=False,
                alpaca_rate_diagnostics=self.alpaca.diagnostics(),
                outcome_reviews_pending=int(outcome_counts.get("pending", 0)) + int(outcome_counts.get("running", 0)),
                outcome_reviews_completed=int(outcome_counts.get("completed", 0)),
                outcome_reviews_failed=int(outcome_counts.get("failed", 0)),
                last_error=None,
            )
            await asyncio.sleep(settings.worker_poll_seconds)
            return

        await self._refresh_trade_watchlist()
        await self._checkpoint_if_due()
        await self._enqueue_due_jobs(now)

        if self.current_job_task and self.current_job_task.done():
            await asyncio.gather(self.current_job_task, return_exceptions=True)
            self.current_job_task = None
            self.current_job_id = None
        if self.current_job_task and self.current_job_id:
            self.store.update_job(self.current_job_id)
        if self.current_job_task is None:
            job = self.store.claim_next_job()
            if job:
                self.current_job_id = str(job["id"])
                self.current_job_task = asyncio.create_task(
                    self._run_job(job), name=f"live-scan-job-{job['id']}"
                )

        if self.current_outcome_task and self.current_outcome_task.done():
            await asyncio.gather(self.current_outcome_task, return_exceptions=True)
            self.current_outcome_task = None
            self.current_outcome_id = None
        # Post-signal review is deliberately lower priority than a live scan.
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

        market_times = self._market_times()
        market_is_open = bool(
            market_times and market_times[0] <= now < market_times[1]
        )
        outcome_counts = self.store.outcome_status_counts() if settings.performance_review_enabled else {}
        runtime = {
            "worker_status": "running",
            "worker_instance_id": self.instance_id,
            "version": settings.version,
            "feed": settings.scanner_feed,
            "trade_date": self.trade_date.isoformat() if self.trade_date else None,
            "market_open": market_is_open,
            "universe_count": len(self.symbols),
            "symbols_observed": len(self.state.coarse) if self.state else 0,
            "bars_seen": self.state.bar_messages if self.state else 0,
            "trades_seen": self.state.trade_messages if self.state else 0,
            "watched_trade_symbols": len(self.watched_trades),
            "alert_channels": self.notifier.channels(),
            "corporate_action_excluded_count": len(self.corporate_action_excluded),
            "last_error": None,
            "alpaca_rate_diagnostics": self.alpaca.diagnostics(),
            "outcome_reviews_pending": int(outcome_counts.get("pending", 0)) + int(outcome_counts.get("running", 0)),
            "outcome_reviews_completed": int(outcome_counts.get("completed", 0)),
            "outcome_reviews_failed": int(outcome_counts.get("failed", 0)),
        }
        self.store.heartbeat_runtime(**runtime)
        await asyncio.sleep(settings.worker_poll_seconds)

    async def _initialise_day(self, trade_date: date) -> None:
        logger.info("Initialising scanner for %s", trade_date)
        self.trade_date = trade_date
        self.calendar_row = None
        calendar = await self.alpaca.get_calendar(trade_date, trade_date)
        if calendar:
            self.calendar_row = calendar[0]
        else:
            self.state = DailyScannerState(trade_date=trade_date.isoformat())
            self.assets = {}
            self.symbols = []
            self.corporate_action_excluded = set()
            if self.stream_task:
                self.stream_task.cancel()
                await asyncio.gather(self.stream_task, return_exceptions=True)
                self.stream_task = None
            self.store.heartbeat_runtime(
                worker_status="market_closed",
                worker_instance_id=self.instance_id,
                version=settings.version,
                feed=settings.scanner_feed,
                trade_date=trade_date.isoformat(),
                universe_count=0,
                symbols_observed=0,
                subscription_verified=None,
                last_error=None,
            )
            return

        verification = await self.alpaca.verify_feed(settings.scanner_feed)
        if not verification.get("ok"):
            message = verification.get("error") or "SIP subscription validation failed"
            self.store.heartbeat_runtime(
                worker_status="blocked_subscription",
                worker_instance_id=self.instance_id,
                version=settings.version,
                feed=settings.scanner_feed,
                trade_date=trade_date.isoformat(),
                subscription_verified=False,
                last_error=message,
            )
            raise SubscriptionError(message)

        assets = await self.alpaca.get_assets()
        try:
            split_actions = await self.alpaca.get_corporate_actions(
                start=trade_date,
                end=trade_date,
                types="forward_split,reverse_split,unit_split",
            )
            corporate_action_filter_status = "available"
        except Exception as exc:
            logger.warning("Corporate-action filter unavailable: %s", exc)
            split_actions = []
            corporate_action_filter_status = "unavailable"
        excluded: set[str] = set()
        for action in split_actions:
            for key in ("symbol", "old_symbol", "new_symbol"):
                value = str(action.get(key) or "").strip().upper()
                if value:
                    excluded.add(value)
        self.corporate_action_excluded = excluded
        assets = [row for row in assets if str(row.get("symbol") or "").upper() not in excluded]
        if settings.scanner_feed == "iex":
            allowed = set(settings.iex_test_symbols)
            if not allowed:
                raise RuntimeError(
                    "IEX is test-only. Set IEX_TEST_SYMBOLS (maximum 30) or use SIP."
                )
            assets = [row for row in assets if row["symbol"] in allowed][:30]
        self.assets = {str(row["symbol"]): row for row in assets}
        self.symbols = sorted(self.assets)

        checkpoint_path = f"checkpoints/{trade_date.isoformat()}.json.gz"
        checkpoint = self.store.load_checkpoint(checkpoint_path)
        if checkpoint and checkpoint.get("trade_date") == trade_date.isoformat():
            self.state = DailyScannerState.from_json(checkpoint)
            logger.info("Restored checkpoint with %d observed symbols", len(self.state.coarse))
        else:
            self.state = DailyScannerState(trade_date=trade_date.isoformat())

        await self._load_prior_closes()

        if self.stream_task:
            self.stream_task.cancel()
            await asyncio.gather(self.stream_task, return_exceptions=True)
        self.watched_trades = set()
        self.subscription_queue = asyncio.Queue()
        self.stream_task = asyncio.create_task(self._stream_loop(), name="alpaca-market-stream")

        # Restore a missed period after the stream has started, so newly arriving bars
        # are not lost while historical bars are being fetched.
        if self.calendar_row:
            midday_cutoff = datetime.combine(
                trade_date,
                time(settings.midday_decision_hour, settings.midday_decision_minute),
                self.london,
            ).astimezone(UTC)
            if datetime.now(UTC) <= midday_cutoff + timedelta(minutes=settings.due_job_grace_minutes):
                await self._backfill_missing_bars()

        self.store.heartbeat_runtime(
            worker_status="initialised",
            worker_instance_id=self.instance_id,
            version=settings.version,
            feed=settings.scanner_feed,
            trade_date=trade_date.isoformat(),
            universe_count=len(self.symbols),
            symbols_observed=len(self.state.coarse if self.state else {}),
            subscription_verified=True,
            corporate_action_excluded_count=len(self.corporate_action_excluded),
            corporate_action_filter_status=corporate_action_filter_status,
            checkpoint_path=checkpoint_path,
        )

    async def _load_prior_closes(self) -> None:
        assert self.state is not None
        snapshots = await self.alpaca.get_snapshot_chunks(
            self.symbols,
            feed=settings.scanner_feed,
            chunk_size=200,
            concurrency=settings.effective_detail_concurrency,
        )
        prior: dict[str, float] = {}
        trade_date = self.trade_date
        assert trade_date is not None
        for symbol, snapshot in snapshots.items():
            candidates = []
            for key in ("dailyBar", "prevDailyBar"):
                bar = snapshot.get(key) or {}
                if not bar.get("t") or not bar.get("c"):
                    continue
                ts = parse_ts(bar["t"]).astimezone(ET)
                if ts.date() < trade_date:
                    candidates.append((ts, float(bar["c"])))
            if candidates:
                candidates.sort(key=lambda item: item[0])
                prior[symbol] = candidates[-1][1]
        self.state.prior_closes.update(prior)
        logger.info("Loaded prior closes for %d/%d symbols", len(prior), len(self.symbols))

    def _market_times(self) -> tuple[datetime, datetime] | None:
        if not self.calendar_row or not self.trade_date:
            return None
        open_text = str(self.calendar_row.get("open") or "09:30")
        close_text = str(self.calendar_row.get("close") or "16:00")
        open_h, open_m = [int(part) for part in open_text.split(":")[:2]]
        close_h, close_m = [int(part) for part in close_text.split(":")[:2]]
        return (
            datetime.combine(self.trade_date, time(open_h, open_m), ET).astimezone(UTC),
            datetime.combine(self.trade_date, time(close_h, close_m), ET).astimezone(UTC),
        )

    async def _backfill_missing_bars(self) -> None:
        assert self.state is not None and self.trade_date is not None
        now = datetime.now(UTC)
        session_start = datetime.combine(self.trade_date, time(4, 0), ET).astimezone(UTC)
        if now <= session_start:
            return
        latest_checkpoint = None
        if self.state.checkpointed_at:
            try:
                latest_checkpoint = parse_ts(self.state.checkpointed_at)
            except Exception:
                latest_checkpoint = None
        start = max(session_start, (latest_checkpoint - timedelta(minutes=2)) if latest_checkpoint else session_start)
        end = min(now, datetime.combine(self.trade_date, time(20, 0), ET).astimezone(UTC))
        if end <= start:
            return
        self.store.heartbeat_runtime(
            worker_status="backfilling_bars",
            trade_date=self.trade_date.isoformat(),
            backfill_start=iso(start),
            backfill_end=iso(end),
        )
        semaphore = asyncio.Semaphore(min(6, settings.effective_detail_concurrency))
        processed = 0

        async def one(batch: list[str]) -> None:
            nonlocal processed
            async with semaphore:
                bars = await self.alpaca.get_bars(
                    batch,
                    start=start,
                    end=end,
                    timeframe="1Min",
                    feed=settings.scanner_feed,
                    adjustment="raw",
                )
                async with self.state_lock:
                    for symbol, rows in bars.items():
                        for row in rows:
                            self.state.update_bar(symbol, row)
                processed += len(batch)
                if processed % 1000 == 0:
                    self.store.heartbeat_runtime(
                        worker_status="backfilling_bars",
                        backfill_symbols_processed=processed,
                        universe_count=len(self.symbols),
                    )

        await asyncio.gather(*(one(batch) for batch in chunks(self.symbols, 100)))
        logger.info("Bar backfill completed for %d symbols", processed)

    async def _stream_loop(self) -> None:
        backoff = 1
        while not self.stopping:
            try:
                url = f"{settings.alpaca_stream_base_url}/v2/{settings.scanner_feed}"
                async with websockets.connect(
                    url,
                    ping_interval=20,
                    ping_timeout=20,
                    max_size=None,
                    compression="deflate",
                ) as ws:
                    await self._expect_stream_success(ws, "connected")
                    await ws.send(
                        json.dumps(
                            {
                                "action": "auth",
                                "key": settings.alpaca_api_key,
                                "secret": settings.alpaca_secret_key,
                            }
                        )
                    )
                    await self._expect_stream_success(ws, "authenticated")
                    bars = ["*"] if settings.scanner_feed == "sip" else list(settings.iex_test_symbols)
                    await ws.send(json.dumps({"action": "subscribe", "bars": bars, "updatedBars": bars, "statuses": bars}))
                    if self.watched_trades:
                        await ws.send(json.dumps({"action": "subscribe", "trades": sorted(self.watched_trades)}))
                    sender = asyncio.create_task(self._stream_subscription_sender(ws))
                    backoff = 1
                    try:
                        async for raw in ws:
                            messages = json.loads(raw)
                            for message in messages if isinstance(messages, list) else [messages]:
                                await self._handle_stream_message(message)
                    finally:
                        sender.cancel()
                        await asyncio.gather(sender, return_exceptions=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.alpaca.note_stream_reconnect()
                logger.warning("Market stream disconnected: %s", exc)
                self.store.heartbeat_runtime(
                    worker_status="stream_reconnecting",
                    last_error=str(exc)[:3000],
                )
                await asyncio.sleep(min(30, backoff))
                backoff = min(30, backoff * 2)

    async def _expect_stream_success(self, ws: Any, expected: str) -> None:
        raw = await asyncio.wait_for(ws.recv(), timeout=10)
        messages = json.loads(raw)
        message = messages[0] if isinstance(messages, list) and messages else messages
        if message.get("T") != "success" or message.get("msg") != expected:
            raise RuntimeError(f"Alpaca stream {expected} failed: {message}")

    async def _stream_subscription_sender(self, ws: Any) -> None:
        while True:
            symbols = await self.subscription_queue.get()
            if symbols:
                await ws.send(json.dumps({"action": "subscribe", "trades": symbols}))

    async def _handle_stream_message(self, message: dict[str, Any]) -> None:
        if not self.state:
            return
        kind = message.get("T")
        symbol = str(message.get("S") or "")
        if not symbol:
            return
        if kind in {"b", "u"}:
            async with self.state_lock:
                self.state.update_bar(symbol, message)
        elif kind == "t" and symbol in self.watched_trades:
            async with self.state_lock:
                self.state.update_trade(symbol, message)
        elif kind == "error":
            code = message.get("code")
            if code in {405, 406, 409}:
                raise RuntimeError(f"Alpaca stream error: {message}")
            logger.warning("Alpaca stream error message: %s", message)

    async def _refresh_trade_watchlist(self) -> None:
        if not self.state or not self.calendar_row:
            return
        new: list[str] = []
        async with self.state_lock:
            for symbol, coarse in self.state.coarse.items():
                if symbol in self.watched_trades:
                    continue
                ret = coarse.return_pct(self.state.prior_closes.get(symbol))
                if ret is not None and ret >= settings.midday_watch_threshold_pct:
                    self.watched_trades.add(symbol)
                    new.append(symbol)
        for batch in chunks(new, 200):
            await self.subscription_queue.put(batch)
        if new:
            logger.info("Subscribed to exact trades for %d new midday candidates", len(new))

    async def _checkpoint_if_due(self, force: bool = False) -> str | None:
        if not self.state or not self.trade_date:
            return None
        loop = asyncio.get_running_loop()
        now_mono = loop.time()
        if not force and now_mono - self.last_checkpoint_monotonic < settings.checkpoint_seconds:
            return None
        async with self.state_lock:
            self.state.checkpointed_at = datetime.now(UTC).isoformat()
            payload = self.state.to_json()
        path = self.store.save_checkpoint(self.trade_date.isoformat(), payload)
        self.last_checkpoint_monotonic = now_mono
        self.store.heartbeat_runtime(
            checkpoint_path=path,
            checkpointed_at=payload["checkpointed_at"],
            symbols_observed=len(payload.get("coarse") or {}),
            bars_seen=payload.get("bar_messages", 0),
            trades_seen=payload.get("trade_messages", 0),
        )
        return path

    async def _freeze_state(self, scan_type: str, cutoff: datetime) -> str:
        assert self.state is not None and self.trade_date is not None
        async with self.state_lock:
            payload = self.state.to_json()
        path = f"snapshots/{self.trade_date.isoformat()}/{scan_type}-{cutoff.strftime('%H%M%S')}.json.gz"
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        self.store.upload_bytes(path, gzip.compress(raw, compresslevel=6), content_type="application/gzip")
        return path

    async def _enqueue_due_jobs(self, now: datetime) -> None:
        if not self.calendar_row or not self.trade_date or not self.state:
            return
        cutoffs = {
            "preopen": datetime.combine(
                self.trade_date,
                time(settings.preopen_decision_hour, settings.preopen_decision_minute),
                self.london,
            ).astimezone(UTC),
            "midday": datetime.combine(
                self.trade_date,
                time(settings.midday_decision_hour, settings.midday_decision_minute),
                self.london,
            ).astimezone(UTC),
        }
        market_times = self._market_times()
        for scan_type, cutoff in cutoffs.items():
            if not (cutoff <= now <= cutoff + timedelta(minutes=settings.due_job_grace_minutes)):
                continue
            existing = self.store.select(
                "live_scan_jobs",
                select="id",
                filters={
                    "trade_date": f"eq.{self.trade_date.isoformat()}",
                    "scan_type": f"eq.{scan_type}",
                    "cutoff_at": f"eq.{iso(cutoff)}",
                },
                limit=1,
            )
            if existing:
                continue
            if scan_type == "preopen" and market_times and cutoff >= market_times[0]:
                # The frozen 14:00 London rule was a pre-open signal in the study.
                # During DST mismatch weeks it can occur after the US open; do not
                # silently change its meaning.
                self.store.insert(
                    "live_scan_jobs",
                    {
                        "trade_date": self.trade_date.isoformat(),
                        "scan_type": scan_type,
                        "cutoff_at": iso(cutoff),
                        "source": "scheduled",
                        "status": "skipped",
                        "stage": "cutoff_not_preopen",
                        "completed_at": datetime.now(UTC).isoformat(),
                        "last_error": "14:00 London was not before the official US open",
                        "parameters": {},
                    },
                )
                continue
            snapshot_path = await self._freeze_state(scan_type, cutoff)
            self.store.enqueue_job(
                trade_date=self.trade_date.isoformat(),
                scan_type=scan_type,
                cutoff_at=iso(cutoff),
                source="scheduled",
                parameters={"state_snapshot_path": snapshot_path},
            )

    async def _load_job_state(self, job: dict[str, Any]) -> DailyScannerState:
        params = job.get("parameters") or {}
        path = params.get("state_snapshot_path")
        if path:
            payload = self.store.load_checkpoint(path)
            if payload:
                return DailyScannerState.from_json(payload)
        if self.state:
            async with self.state_lock:
                return DailyScannerState.from_json(self.state.to_json())
        raise RuntimeError("No scanner state is available for this job")

    async def _run_job(self, job: dict[str, Any]) -> None:
        job_id = str(job["id"])
        logger.info("Running %s job %s", job.get("scan_type"), job_id)
        try:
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
                last_error="Worker stopped; job queued to resume",
            )
            raise
        except JobCancelled:
            self.store.update_job(
                job_id,
                status="cancelled",
                stage="cancelled_by_user",
                completed_at=datetime.now(UTC).isoformat(),
            )
        except Exception as exc:
            logger.exception("Job %s failed", job_id)
            self.store.mark_job_failure(job, exc)

    async def _run_preopen_job(self, job: dict[str, Any]) -> None:
        job_id = str(job["id"])
        cutoff = parse_ts(job["cutoff_at"])
        state = await self._load_job_state(job)
        self.store.update_job(job_id, status="running", stage="shortlisting")

        existing = self.store.select_all(
            "live_scan_candidates",
            filters={"job_id": f"eq.{job_id}"},
            order="symbol.asc",
        )
        if not existing:
            shortlist = shortlist_preopen(
                state, limit=settings.preopen_exact_candidate_limit
            )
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
                self.store.upsert(
                    "live_scan_candidates",
                    rows,
                    on_conflict="job_id,symbol",
                )
            existing = rows
            self.store.update_job(
                job_id,
                stage="exact_feature_collection",
                universe_count=len(state.coarse),
                candidate_count=len(rows),
                processed_count=0,
            )

        pending = self.store.select_all(
            "live_scan_candidates",
            filters={"job_id": f"eq.{job_id}", "status": "in.(pending,processing,failed)"},
            order="symbol.asc",
        )
        semaphore = asyncio.Semaphore(settings.effective_detail_concurrency)
        processed_counter = int(job.get("processed_count") or 0)
        counter_lock = asyncio.Lock()
        start = datetime.combine(cutoff.astimezone(ET).date(), time(4, 0), ET).astimezone(UTC)
        feature_end = cutoff + timedelta(seconds=1)

        async def one(candidate: dict[str, Any]) -> None:
            nonlocal processed_counter
            symbol = str(candidate["symbol"])
            async with semaphore:
                self.store.assert_job_active(job_id)
                self.store.update(
                    "live_scan_candidates",
                    {"job_id": f"eq.{job_id}", "symbol": f"eq.{symbol}"},
                    {"status": "processing", "last_error": None},
                )
                accumulator = FrozenPreopenAccumulator(feature_end)

                async def trades() -> None:
                    async for page in self.alpaca.iter_trades(
                        symbol,
                        start=start,
                        end=feature_end,
                        feed=settings.scanner_feed,
                        max_pages=settings.max_detail_pages_per_symbol,
                    ):
                        self.store.assert_job_active(job_id)
                        accumulator.trade_pages += 1
                        for row in page:
                            accumulator.add_trade(row)

                async def quotes() -> None:
                    async for page in self.alpaca.iter_quotes(
                        symbol,
                        start=start,
                        end=feature_end,
                        feed=settings.scanner_feed,
                        max_pages=settings.max_detail_pages_per_symbol,
                    ):
                        self.store.assert_job_active(job_id)
                        accumulator.quote_pages += 1
                        for row in page:
                            accumulator.add_quote(row)

                try:
                    await asyncio.gather(trades(), quotes())
                    accumulator.truncated = (
                        accumulator.trade_pages >= settings.max_detail_pages_per_symbol
                        or accumulator.quote_pages >= settings.max_detail_pages_per_symbol
                    )
                    summary = accumulator.summary()
                    if not summary:
                        values = {
                            "status": "skipped",
                            "quality_flags": ["insufficient_trade_or_quote_data"],
                            "exact_metrics": {},
                            "signal_match": False,
                        }
                    else:
                        match = bool(summary["score"] >= PREOPEN_THRESHOLD and not summary["truncated"])
                        flags = ["detail_page_cap_reached"] if summary["truncated"] else []
                        values = {
                            "status": "completed",
                            "exact_metrics": summary,
                            "signal_value": summary["score"],
                            "signal_match": match,
                            "quality_flags": flags,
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
                        {"status": "failed", "last_error": str(exc)[:2000]},
                    )
                    raise
                finally:
                    async with counter_lock:
                        processed_counter += 1
                        if processed_counter % 10 == 0:
                            self.store.update_job(
                                job_id,
                                stage="exact_feature_collection",
                                processed_count=processed_counter,
                            )

        if pending:
            results = await asyncio.gather(*(one(row) for row in pending), return_exceptions=True)
            errors = [result for result in results if isinstance(result, BaseException)]
            if errors:
                if any(isinstance(error, JobCancelled) for error in errors):
                    raise JobCancelled(f"Job {job_id} was cancelled")
                raise RuntimeError(
                    f"{len(errors)} pre-open candidate(s) failed; the same job will resume unfinished candidates. First error: {errors[0]}"
                )

        matched = self.store.select_all(
            "live_scan_candidates",
            filters={"job_id": f"eq.{job_id}", "signal_match": "eq.true"},
            order="signal_value.desc",
        )
        alert_rows = []
        for rank, row in enumerate(matched, 1):
            symbol = row["symbol"]
            coarse = row.get("coarse_metrics") or {}
            exact_metrics = row.get("exact_metrics") or {}
            last_price = exact_metrics.get("last_trade_price")
            price_flags = list(row.get("quality_flags") or [])
            if not last_price and symbol in state.coarse:
                last_price = state.coarse[symbol].last_price
                price_flags.append("alert_price_minute_bar_proxy")
            alert_rows.append(
                {
                    "job_id": job_id,
                    "trade_date": job["trade_date"],
                    "scan_type": "preopen",
                    "symbol": symbol,
                    "rank": rank,
                    "signal_value": row.get("signal_value"),
                    "threshold_value": PREOPEN_THRESHOLD,
                    "price": last_price,
                    "prior_close": state.prior_closes.get(symbol),
                    "details": {
                        "exact_metrics": row.get("exact_metrics") or {},
                        "coarse_metrics": coarse,
                    },
                    "quality_flags": sorted(set(price_flags)),
                }
            )
        if alert_rows:
            self.store.upsert(
                "live_signal_alerts",
                alert_rows,
                on_conflict="job_id,symbol",
            )
            review_due_at = await self._review_due_at(str(job["trade_date"]))
            self.store.queue_outcomes_for_job(job_id, review_due_at)

        top = [
            {
                "symbol": row["symbol"],
                "signal_value": row.get("signal_value"),
                "price": (row.get("exact_metrics") or {}).get("last_trade_price") or (state.coarse.get(row["symbol"]).last_price if state.coarse.get(row["symbol"]) else None),
            }
            for row in matched[: settings.preopen_alert_top_n]
        ]
        coverage = f"whole-universe minute-bar screen; exact raw-trade/NBBO score for {len(existing)} of {len(state.coarse)} active symbols"
        text = format_signal_digest(
            signal_name="Pre-open frozen signal",
            trade_date=str(job["trade_date"]),
            cutoff_local=cutoff.astimezone(self.london).strftime("%H:%M %Z"),
            rows=top,
            total_matches=len(matched),
            dashboard_url=settings.public_base_url,
            coverage_note=coverage,
        )
        delivery = await self.notifier.send(
            title="Alpaca pre-open signal alert",
            text=text,
            payload={"job_id": job_id, "matches": len(matched), "top": top},
        )
        self.store.update_job(
            job_id,
            status="completed",
            stage="completed",
            processed_count=len(existing),
            signal_count=len(matched),
            completed_at=datetime.now(UTC).isoformat(),
            delivery_results=delivery,
            coverage_note=coverage,
        )

    async def _run_midday_job(self, job: dict[str, Any]) -> None:
        job_id = str(job["id"])
        cutoff = parse_ts(job["cutoff_at"])
        state = await self._load_job_state(job)
        self.store.update_job(
            job_id,
            status="running",
            stage="evaluating_full_universe",
            universe_count=len(state.prior_closes),
        )
        rows = midday_matches(state, MIDDAY_THRESHOLD_PCT, cutoff=cutoff)
        alerts = []
        for rank, row in enumerate(rows, 1):
            alerts.append(
                {
                    "job_id": job_id,
                    "trade_date": job["trade_date"],
                    "scan_type": "midday",
                    "symbol": row["symbol"],
                    "rank": rank,
                    "signal_value": row["signal_value"],
                    "threshold_value": MIDDAY_THRESHOLD_PCT,
                    "price": row["price"],
                    "prior_close": row["prior_close"],
                    "details": {
                        "quality": row["quality"],
                        "exact_trade_timestamp": row.get("exact_trade_timestamp"),
                        "coarse_volume": row.get("coarse_volume"),
                    },
                    "quality_flags": [] if row["quality"] == "exact_trade" else ["minute_bar_price_proxy"],
                }
            )
        if alerts:
            self.store.upsert(
                "live_signal_alerts",
                alerts,
                on_conflict="job_id,symbol",
            )
            review_due_at = await self._review_due_at(str(job["trade_date"]))
            self.store.queue_outcomes_for_job(job_id, review_due_at)
        top = rows[: settings.midday_alert_top_n]
        text = format_signal_digest(
            signal_name="17:00 frozen return signal",
            trade_date=str(job["trade_date"]),
            cutoff_local=cutoff.astimezone(self.london).strftime("%H:%M %Z"),
            rows=top,
            total_matches=len(rows),
            dashboard_url=settings.public_base_url,
            coverage_note=f"{len(state.prior_closes)} Alpaca-tradeable symbols; exact trades used for watched movers, otherwise last completed minute bar",
        )
        delivery = await self.notifier.send(
            title="Alpaca 17:00 signal alert",
            text=text,
            payload={"job_id": job_id, "matches": len(rows), "top": top},
        )
        self.store.update_job(
            job_id,
            status="completed",
            stage="completed",
            processed_count=len(state.prior_closes),
            signal_count=len(rows),
            completed_at=datetime.now(UTC).isoformat(),
            delivery_results=delivery,
            coverage_note="Full eligible universe",
        )


    async def _review_due_at(self, trade_date_text: str) -> str:
        trade_date = date.fromisoformat(trade_date_text)
        calendar = self.calendar_row if self.trade_date == trade_date and self.calendar_row else None
        if calendar is None:
            rows = await self.alpaca.get_calendar(trade_date, trade_date)
            calendar = rows[0] if rows else {"close": "16:00"}
        close_text = str(calendar.get("close") or "16:00")
        close_h, close_m = [int(part) for part in close_text.split(":")[:2]]
        close_at = datetime.combine(trade_date, time(close_h, close_m), ET).astimezone(UTC)
        return (close_at + timedelta(minutes=settings.performance_review_delay_minutes)).isoformat()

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
            calendar_rows = await self.alpaca.get_calendar(trade_date, trade_date)
            calendar = calendar_rows[0] if calendar_rows else {"close": "16:00"}
            close_text = str(calendar.get("close") or "16:00")
            close_h, close_m = [int(part) for part in close_text.split(":")[:2]]
            close_at = datetime.combine(trade_date, time(close_h, close_m), ET).astimezone(UTC)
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
            result = calculate_signal_outcome(
                signal_at=cutoff,
                signal_price=alert.get("price"),
                prior_close=alert.get("prior_close"),
                bars=bars.get(str(alert["symbol"])) or [],
            )
            flags = list(alert.get("quality_flags") or [])
            if result["signal_price_basis_source"] != "alert_price":
                flags.append("signal_price_proxy_used")
            self.store.update_outcome(
                outcome_id,
                status="completed",
                stage="completed",
                completed_at=datetime.now(UTC).isoformat(),
                quality_flags=sorted(set(flags)),
                **result,
            )
            logger.info("Completed historical outcome review for %s", alert["symbol"])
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
                completed_at=datetime.now(UTC).isoformat(),
            )
        except Exception as exc:
            logger.exception("Outcome review %s failed", outcome_id)
            self.store.mark_outcome_failure(outcome, exc)


async def main_async() -> None:
    worker = LiveScannerWorker()
    try:
        await worker.run()
    finally:
        await worker.close()


def main() -> None:
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
