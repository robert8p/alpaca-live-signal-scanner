# Alpaca Live Signal Scanner v1.1.0

Alert-only live scanner for the two frozen signals discovered and validated in the Alpaca +50% research project.

## Signals

1. **14:00 London pre-open score**
   - pre-market trade volume;
   - median NBBO spread;
   - one-second realised log volatility.
2. **17:00 London continuation signal**
   - return from the previous regular-session close greater than or equal to **13.776879%**.

The signal formulae and thresholds are unchanged from v1.0.0. This package adds operational protection and post-alert review; it does not retune the research.

## New in v1.1.0

### Alpaca-limit protection

- One shared rolling-window limiter for all market-data REST calls.
- Separate conservative limiter for assets/calendar calls.
- Defaults to 9,000 market-data requests/minute on Algo Trader Plus, leaving a 10% margin below Alpaca's published 10,000/minute allowance.
- Basic/IEX test mode defaults to 180/minute, below Alpaca's published 200/minute allowance.
- HTTP 429 responses do not immediately fail the job: the client honours `Retry-After` / rate-reset headers, pauses globally, and resumes the same paginated request.
- Detail concurrency is automatically reduced when the configured RPM budget is small.
- All bars, trades and quotes follow `next_page_token` until complete or the explicit safety cap is reached.
- The live stream reconnects and resubscribes automatically.
- API-budget, throttle and stream-reconnect diagnostics appear in the dashboard.

No software can guarantee that an external service will never be unavailable. The design prevents normal Alpaca quota pressure from discarding work and makes genuine external outages resumable.

### Historical performance review

Every live alert is permanently recorded. After the regular session closes, the worker independently reviews each triggered stock and stores:

- 5, 15, 30 and 60-minute return from the recorded alert price;
- return to the regular-session close;
- maximum post-alert gain;
- maximum post-alert drawdown;
- post-alert volume;
- whether the stock subsequently reached +50% versus the previous close;
- time of the first +50% hit;
- data-quality flags.

Each alert review is its own resumable database item. A failure or deployment resumes only unresolved reviews. The dashboard includes filters, aggregate performance and CSV export.

These measurements are observational. They are not executable fill-adjusted trading returns.

## Production data requirement

Full-universe production scanning uses `SCANNER_FEED=sip` and requires Alpaca Algo Trader Plus. Basic mode is available only as an IEX deployment test for up to 30 specified symbols.

## Safety

- No order endpoint.
- No automated trading.
- No position management.
- HTTP Basic authentication protects the dashboard.
- Supabase service credentials remain server-side.

## Main files

- `DEPLOYMENT.md` — simple deployment instructions.
- `supabase/schema.sql` — complete schema for a new deployment.
- `supabase/migration_v1_1_0.sql` — upgrade from v1.0.0.
- `SIGNAL_SPEC.md` — frozen signal definitions.
- `RATE_LIMIT_SAFETY.md` — operational details.
- `ARCHITECTURE.md` — application design.
- `VALIDATION.md` — package checks.
