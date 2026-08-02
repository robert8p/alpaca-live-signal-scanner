# V2.0.0 simple deployment instructions

These steps upgrade the existing deployed SIP REST-only scanner. Existing jobs, alerts, outcome history and stored checkpoints are preserved.

## 1. Download and extract V2

Download and extract `alpaca_net3_probability_scanner_v2.0.0.zip`.

You will upload everything **inside** the extracted folder, not the ZIP itself.

## 2. Suspend the Render worker

In Render:

1. Open the current scanner worker.
2. Select **Suspend service**.
3. Wait until it shows **Suspended**.

Leave the web service running.

## 3. Run the Supabase migration

In the Supabase project used by this scanner:

1. Open **SQL Editor → New query**.
2. Open `supabase/migration_v2_0_0.sql` from the package.
3. Copy all of it into the SQL Editor.
4. Press **Run**.

Expected result:

```text
Success. No rows returned
```

This migration does not use or require `public.scans`. It changes only the standalone `live_*` scanner tables.

For a completely new deployment, run `supabase/schema.sql` instead of the migration.

## 4. Replace the GitHub files

1. Open the existing scanner GitHub repository.
2. Select **Add file → Upload files**.
3. Upload everything inside the extracted V2 folder.
4. Allow GitHub to replace the existing files.
5. Commit the changes.

Confirm `render.yaml` remains at the repository root.

## 5. Keep the existing Render services

Because this is an upgrade, do not create another Blueprint unless you deliberately want separate services.

The package names new Blueprint services `alpaca-net3-probability-scanner-*`, but your existing services may retain their old Render names. That is harmless; the deployed application version is what matters.

Wait for both services to redeploy from GitHub.

## 6. Confirm worker environment variables

Keep the existing Alpaca and Supabase credentials. Confirm or add these worker values:

```text
SCANNER_FEED=sip
SCANNER_DATA_MODE=sip_rest_only
ALPACA_PLAN=algo_trader_plus
ALPACA_MARKET_DATA_RPM=9000
ALPACA_TRADING_API_RPM=180
PREOPEN_EXACT_CANDIDATE_LIMIT=250
REST_SYMBOL_BATCH_SIZE=150
REST_BATCH_CONCURRENCY=8
DETAIL_CONCURRENCY=12
MISSED_SCAN_LOOKBACK_DAYS=3
AUTO_RETRY_LIMIT=5
PERFORMANCE_REVIEW_ENABLED=true

TARGET_NET_RETURN_PCT=3.0
TOTAL_COST_BUFFER_PCT=0.50
POSITION_SIZE_GBP=100
POSITION_NOTIONAL_USD=130
MIN_DISPLAYED_NOTIONAL_USD=250
MAXIMUM_SPREAD_BPS=100
MAXIMUM_LOSS_RISK_PCT=5

MODEL_VERSION=empirical_knn_v1
MODEL_MIN_EFFECTIVE_SAMPLES=30
MODEL_MIN_DISTINCT_DATES=10
MODEL_MAX_NEIGHBOURS=75
MODEL_MIN_PROBABILITY=0.65
MODEL_MIN_PROBABILITY_LOWER_BOUND=0.55
MODEL_MIN_EXPECTED_NET_RETURN_PCT=1.0
MODEL_MAX_PROBABILITY_LOSS_5PCT=0.25
MODEL_RECENCY_HALF_LIFE_DAYS=60
MODEL_EXCLUDE_SAME_SYMBOL=true
CALIBRATION_DEFAULT_LOOKBACK_DAYS=30
CALIBRATION_MAX_LOOKBACK_DAYS=60
NOTIFY_WATCH_CANDIDATES=false
```

There is deliberately no `MAX_STOCKS_PER_DAY` setting.

## 7. Verify the web service

Open:

```text
https://YOUR-SCANNER.onrender.com/health
```

Expected fields include:

```json
{
  "status": "ok",
  "version": "2.0.0",
  "app": "alpaca-net3-probability-scanner",
  "data_mode": "sip_rest_only",
  "websocket_in_use": false,
  "trading_enabled": false,
  "target_net_return_pct": 3.0,
  "daily_stock_limit": null
}
```

## 8. Resume the worker

1. Open the Render worker.
2. Select **Resume service**.
3. Open **Logs**.

A healthy worker should start, update its heartbeat and continue using SIP REST without opening a WebSocket.

## 9. Queue the 30-day calibration

Open the dashboard and press:

```text
Queue 30-day calibration
```

Do this once.

The worker will reconstruct the previous 30 calendar days at both decision points. Current-day live scans take priority. The calibration can take time because it processes the complete historical candidate population and reviews whether the +3% net target was reached before the -5% stop or close.

If interrupted, do not create a replacement request. The same underlying jobs and completed batches are resumable.

## 10. Understand the initial output

Before the evidence gates are met, candidates will show as **RESEARCH**, **CALIBRATION** or **WATCH**.

A **TRADE** label is allowed only after the model has at least:

```text
30 effective comparable observations
10 distinct earlier trading dates
```

and all probability, expected-return, downside, spread and liquidity gates pass.

The app will show every independently qualifying stock. It will not restrict the result to five stocks or any other arbitrary daily count.

## 11. Check model progress

The dashboard shows:

- completed model observations;
- distinct model dates;
- trade-grade alerts today;
- watch/research candidates today;
- calibration status.

The historical CSV now includes the probabilities, decisions, reasons and net-target outcomes used for audit.

## 12. Failure behaviour

- Scan jobs automatically retry.
- Completed universes, symbol batches and exact candidates are reused.
- Outcome reviews retry independently.
- Historical calibration creates resumable normal scan jobs.
- Use **Retry and resume** on the same failed job rather than queuing duplicates.

## 13. Safety

The scanner remains alert-only. It has no Alpaca order endpoint and cannot buy or sell stocks.
