# Alpaca rate-limit safety

## Published plan assumptions

The production Blueprint assumes the regular-user Algo Trader Plus equity plan:

- full US-exchange SIP coverage;
- unlimited equity WebSocket symbol subscriptions;
- 10,000 historical API calls per minute.

The app configures 9,000 market-data calls per minute, preserving a 10% margin. Basic/IEX test mode should use 180 against the published 200/minute allowance.

## Protection layers

1. **Streaming first** — whole-universe minute bars arrive over one WebSocket rather than REST polling.
2. **Single REST budget** — snapshots, bars, trades and quotes all share one limiter.
3. **Separate low trading-API budget** — assets and calendar requests use 180 RPM.
4. **Rolling window** — requests are admitted only when the previous 60-second budget has capacity.
5. **Adaptive concurrency** — low RPM settings automatically reduce concurrent detail collectors.
6. **Server-header awareness** — reported remaining/reset values are shown in the dashboard.
7. **429 preservation** — a 429 pauses the shared client and retries the same request/page.
8. **Pagination** — `next_page_token` is always followed.
9. **Candidate checkpointing** — completed exact candidates are not repeated after failure.
10. **Low-priority reviews** — historical outcome reviews wait until live scan work is clear.
11. **Stream reconnection** — the single connection reconnects with exponential backoff and resubscribes.

## Operational interpretation

The dashboard distinguishes:

- configured budget;
- requests in the current rolling minute;
- Alpaca-reported remaining allowance where present;
- 429 response count;
- total throttle waits and wait duration;
- stream reconnect count;
- effective detail concurrency.

If the account's actual allowance differs from the configured plan, lower `ALPACA_MARKET_DATA_RPM`. No database reset is required.
