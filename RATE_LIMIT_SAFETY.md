# SIP REST-only safety

The scanner deliberately does not create a market-data WebSocket connection. This allows another Alpaca application to retain the SIP stream connection.

Alpaca market-data calls share one rolling-window limiter. With Algo Trader Plus, the default scanner budget is 9,000 requests/minute against the published 10,000/minute historical market-data allowance.

On HTTP 429 the client:

1. reads `Retry-After` and rate-reset headers;
2. pauses the shared REST limiter;
3. retries the same request/page;
4. leaves completed batch checkpoints untouched.

Transient HTTP/network failures are retried. If a scan job fails, the same job is requeued and skips completed batches/candidates.
