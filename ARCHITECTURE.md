# Architecture

## Services

### Render web service

- authenticated dashboard;
- status, alerts and scan jobs;
- API-limit diagnostics;
- historical performance table and CSV export;
- no Alpaca credentials and no order endpoint.

### Render background worker

- obtains a database lease so only one worker owns the scanner;
- loads the active Alpaca-tradeable universe;
- uses one live market-data WebSocket;
- checkpoints daily state every minute;
- runs frozen scheduled signal jobs;
- sends optional notifications;
- processes post-close historical outcomes.

### Supabase

- runtime heartbeat and diagnostics;
- resumable scan jobs and per-candidate progress;
- immutable live alerts;
- independently resumable post-alert outcomes;
- compressed state snapshots in private Storage.

## Live-data flow

```text
Alpaca SIP WebSocket
  → all-symbol minute bars
  → daily checkpoint
  → frozen 14:00 / 17:00 state snapshot
  → signal job
  → live alert
  → notification + dashboard
```

## Exact pre-open flow

```text
all-symbol minute-bar proxy ranking
  → bounded shortlist
  → rate-limited paginated trades + NBBO quotes
  → frozen score
  → per-candidate database checkpoint
```

## Post-review flow

```text
live alert
  → pending outcome row
  → wait until after regular close
  → rate-limited paginated one-minute bars
  → 5m/15m/30m/60m/close/max-gain/max-drawdown metrics
  → dashboard history + CSV
```

A failed outcome affects only that alert. It does not rerun the live scanner or other completed reviews.
