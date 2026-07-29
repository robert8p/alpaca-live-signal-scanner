# Simple deployment instructions — v1.1.0

Use a separate GitHub repository, Supabase project and Render Blueprint from the historical mining/backtesting application.

## Before you begin

You need:

- Alpaca account and API key pair;
- Alpaca Algo Trader Plus for full SIP production scanning;
- Supabase account;
- GitHub account;
- Render account;
- the extracted `alpaca_live_signal_scanner_v1.1.0` folder.

## A. New deployment

### 1. Create Supabase

1. Sign in to Supabase.
2. Select **New project**.
3. Name it `alpaca-live-signal-scanner`.
4. Save the database password.
5. Wait for the project to finish provisioning.
6. Open **SQL Editor → New query**.
7. Open `supabase/schema.sql` from this package.
8. Copy the whole file into the SQL Editor.
9. Press **Run**.
10. Confirm that it completes successfully.

Copy and retain:

- **Project URL**;
- **Secret/service-role key**.

Never put the secret key into GitHub or browser JavaScript.

### 2. Prepare Alpaca

1. Sign in to Alpaca.
2. Subscribe to **Algo Trader Plus** for production SIP coverage.
3. Open your Paper Trading account.
4. Generate an API key pair.
5. Copy the API key and secret immediately.

The app is alert-only; it does not submit orders.

### 3. Create GitHub repository

1. Create a new **private** GitHub repository named `alpaca-live-signal-scanner`.
2. Do not initialise it with another README.
3. Select **Add file → Upload files**.
4. Upload everything **inside** the extracted package folder.
5. Commit the files.
6. Confirm `render.yaml` is visible at the repository root.

### 4. Deploy the Render Blueprint

1. Sign in to Render.
2. Connect GitHub.
3. Select **New → Blueprint**.
4. Choose the new repository.
5. Render reads the root-level `render.yaml` and proposes:
   - `alpaca-live-signal-scanner-web`;
   - `alpaca-live-signal-scanner-worker`.
6. Enter the requested values.

For the **web service**:

- `APP_PASSWORD` — create a strong password;
- `SUPABASE_URL`;
- `SUPABASE_SERVICE_ROLE_KEY`;
- `PUBLIC_BASE_URL` — you can add the Render web URL after the first deployment.

For the **worker**:

- `ALPACA_API_KEY`;
- `ALPACA_SECRET_KEY`;
- `SUPABASE_URL`;
- `SUPABASE_SERVICE_ROLE_KEY`;
- optional Telegram/webhook values.

Keep these production values unchanged:

```text
SCANNER_FEED=sip
ALPACA_PLAN=algo_trader_plus
ALPACA_MARKET_DATA_RPM=9000
ALPACA_TRADING_API_RPM=180
```

7. Select **Deploy Blueprint**.
8. Wait for both services to show **Live**.

### 5. Verify the deployment

Open:

```text
https://YOUR-WEB-SERVICE.onrender.com/health
```

It should show:

```text
"version": "1.1.0"
"trading_enabled": false
"performance_review_enabled": true
```

Open the dashboard and log in with:

```text
Username: admin
Password: your APP_PASSWORD
```

Check:

- worker status is running or market closed;
- feed is SIP;
- subscription is verified;
- API-budget panel shows a 9,000 RPM market-data budget;
- no subscription error appears.

### 6. Test notifications

Optional Telegram setup:

1. Create a Telegram bot through BotFather.
2. Start a chat with the bot.
3. Add `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` to the worker.
4. Redeploy/restart the worker.

Manual diagnostic scans use the current moment and are only for operational validation. They are not substitutes for the scheduled 14:00 and 17:00 cutoffs.

### 7. Leave the worker running

The worker must be live before the signal times. It checkpoints state to Supabase every minute and automatically restores missed minute bars after a restart.

After an alert, the performance review becomes eligible shortly after the regular close. Results appear under **Historical signal performance** and can be downloaded through **Export CSV**.

## B. Upgrade an existing v1.0.0 live scanner

1. Suspend the existing Render worker.
2. Open the same scanner Supabase project.
3. Run `supabase/migration_v1_1_0.sql` in the SQL Editor.
4. Confirm it completes successfully.
5. Replace the existing GitHub repository files with the v1.1.0 contents.
6. Commit the changes.
7. Wait for both Render services to redeploy.
8. Confirm `/health` shows `1.1.0`.
9. Resume the worker.

The migration preserves existing alerts and queues them for historical performance review where possible.

## C. Basic/IEX test mode only

Basic does not provide equivalent market coverage. To test with no Plus subscription:

```text
SCANNER_FEED=iex
ALPACA_PLAN=basic
ALPACA_MARKET_DATA_RPM=180
IEX_TEST_SYMBOLS=AAPL,MSFT,NVDA
```

Use no more than 30 symbols. Do not treat IEX-test results as equivalent to the SIP research signal.

## D. If Alpaca returns HTTP 429

Do not create another job. The app will:

1. pause all REST calls;
2. honour Alpaca's retry/reset header;
3. retain the current page token and candidate status;
4. resume automatically;
5. show the event in the API-budget panel.

Repeated 429s usually indicate that the Render environment variable is higher than the actual account allowance. Set the RPM variable to a lower value and redeploy; saved progress remains.

## E. If the worker restarts

Do not recreate the app or clear Supabase. The worker restores:

- the daily scanner checkpoint;
- missing minute bars;
- unfinished exact candidates;
- queued or stale scan jobs;
- unfinished post-signal reviews.
