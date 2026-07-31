# Alpaca Live Signal Scanner v1.2.0

Alert-only scanner for the two frozen Alpaca stock signals validated in the historical study.

## Why v1.2.0 exists

V1.1.0 depended on a continuous Alpaca SIP WebSocket. If another application used the account's permitted SIP stream connection, the scanner could load the asset universe but receive no bars or trades. Scheduled jobs then failed because no in-memory scanner state existed.

V1.2.0 uses **SIP REST only**:

- it does not open any market-data WebSocket;
- it reconstructs the exact 14:00 and 17:00 London cutoffs from Alpaca historical SIP bars, trades and quotes;
- it can recreate a missed cutoff after worker downtime;
- every universe, symbol batch and exact candidate is checkpointed;
- a failed job resumes only unfinished work;
- the database refuses to claim a job before its cutoff;
- a due 17:00 job pre-empts a slow pre-open catch-up and the pre-open job resumes afterwards.

No trading/order endpoint is present.

## Frozen signals

### 14:00 London pre-open

The whole Alpaca-tradable universe is screened using SIP one-minute bars from 04:00 ET to the frozen cutoff. The strongest candidates then receive exact trade and NBBO quote collection. The frozen score is:

`mean(z(log1p(trade volume)), -z(log1p(median spread bps)), z(realised second-log volatility))`

Alert threshold: `-0.007082378439967338`.

### 17:00 London

Stocks are screened using SIP one-minute bars from the US regular open to the frozen cutoff. Stocks above the 10% watch threshold receive an exact cutoff-trade reconstruction where available.

Alert threshold: return from prior regular-session close greater than `13.776879223878035%`.

## Historical post-review

Every alert is reviewed after the market close. The dashboard and CSV contain 5/15/30/60-minute returns, close return, maximum gain, maximum drawdown and whether +50% was later reached.

## Requirements

- Alpaca Algo Trader Plus with current/recent SIP REST entitlement.
- Existing Supabase and Render deployment from v1.1.0, or a new Supabase project.
- One Render web service and one Render background worker.

See `DEPLOYMENT.md`.
