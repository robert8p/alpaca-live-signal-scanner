# V1.2.0 simple upgrade instructions

These steps upgrade the already-deployed v1.1.0 scanner. Existing alerts and historical performance records are retained.

## 1. Suspend the worker

In Render:

1. Open `alpaca-live-signal-scanner-worker`.
2. Select **Suspend service**.
3. Wait until it shows **Suspended**.

Leave the web service running.

## 2. Run the Supabase migration

1. Open the Supabase project used by the live scanner.
2. Open **SQL Editor → New query**.
3. Open `supabase/migration_v1_2_0.sql` from this package.
4. Copy all its contents into Supabase.
5. Press **Run**.

The migration:

- creates resumable REST batch checkpoints;
- prevents future jobs being claimed before their cutoff;
- cancels legacy queued/running WebSocket work;
- automatically requeues recent failed jobs whose error said no scanner state was available;
- preserves completed jobs, alerts and outcome history.

For a completely new deployment, run `supabase/schema.sql` instead.

## 3. Replace the GitHub repository files

1. Download and extract the v1.2.0 ZIP.
2. Open the existing scanner GitHub repository.
3. Select **Add file → Upload files**.
4. Upload everything inside the extracted folder.
5. Allow GitHub to replace the old files.
6. Commit the changes.

`render.yaml` must remain at the repository root.

## 4. Confirm the worker environment

Keep the existing Alpaca and Supabase credentials. Confirm these values in the Render worker:

```text
SCANNER_FEED=sip
SCANNER_DATA_MODE=sip_rest_only
ALPACA_PLAN=algo_trader_plus
ALPACA_MARKET_DATA_RPM=9000
ALPACA_TRADING_API_RPM=180
REST_SYMBOL_BATCH_SIZE=150
REST_BATCH_CONCURRENCY=8
DETAIL_CONCURRENCY=12
PREOPEN_EXACT_CANDIDATE_LIMIT=250
MISSED_SCAN_LOOKBACK_DAYS=3
REST_CUTOFF_SETTLE_SECONDS=15
AUTO_RETRY_LIMIT=5
PERFORMANCE_REVIEW_ENABLED=true
```

No WebSocket URL or IEX symbol list is required.

## 5. Wait for deployment

GitHub should redeploy both Render services. Wait until the web service is **Live**.

Open:

```text
https://YOUR-SCANNER.onrender.com/health
```

Expected response includes:

```json
{
  "status": "ok",
  "version": "1.2.0",
  "app": "alpaca-live-signal-scanner",
  "trading_enabled": false,
  "data_mode": "sip_rest_only",
  "websocket_in_use": false,
  "feed": "sip"
}
```

## 6. Resume the worker

1. Return to the Render worker.
2. Select **Resume service**.
3. Open **Logs**.

Healthy startup contains:

```text
Starting SIP REST-only scanner worker
```

It should not attempt to connect to `stream.data.alpaca.markets`.

## 7. Verify Supabase runtime

Run:

```sql
select
  version,
  worker_status,
  data_mode,
  websocket_in_use,
  feed,
  scheduler_checked_at,
  heartbeat_at,
  last_error
from public.live_scanner_runtime
where id = 1;
```

Expected:

```text
version = 1.2.0
data_mode = sip_rest_only
websocket_in_use = false
feed = sip
heartbeat_at = recent
```

## 8. Verify scheduling

The database now has a second safety guard: even if a future job is accidentally inserted, the worker cannot claim it before `cutoff_at`.

After a cutoff, query:

```sql
select
  trade_date,
  scan_type,
  cutoff_at,
  source,
  status,
  stage,
  processed_count,
  candidate_count,
  signal_count,
  retry_count,
  last_error
from public.live_scan_jobs
order by cutoff_at desc
limit 10;
```

A missed cutoff is reconstructed automatically from SIP REST data. It does not require any WebSocket state.

## 9. Manual reconstruction

The dashboard buttons now reconstruct today's **frozen scheduled cutoff**, not the current moment.

- A future cutoff is rejected.
- A failed/cancelled job for today's cutoff is requeued.
- Completed REST batches and candidates are reused.

## 10. Failure behaviour

Do not create a replacement job after a failure. The same job automatically retries up to five times. If it ultimately fails, select **Retry and resume**.

The app retains:

- the saved universe;
- every completed coarse symbol batch;
- every completed exact candidate;
- existing alerts and outcome records.

Only unfinished work is repeated.
