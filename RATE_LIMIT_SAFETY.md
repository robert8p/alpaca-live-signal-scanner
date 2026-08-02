# Alpaca request-limit safety

V2.0.0 remains SIP REST-only and uses one shared rolling request budget across market-data calls.

Default controls:

```text
ALPACA_MARKET_DATA_RPM=9000
ALPACA_TRADING_API_RPM=180
REST_SYMBOL_BATCH_SIZE=150
REST_BATCH_CONCURRENCY=8
DETAIL_CONCURRENCY=12
ALPACA_MAX_RATE_LIMIT_RETRIES=120
```

The client:

- follows every pagination token;
- honours rate-limit and retry headers where supplied;
- pauses globally after HTTP 429;
- retries the same request/page;
- reduces effective concurrency when a lower RPM budget is configured;
- stores completed scan batches and exact candidates before continuing.

An ordinary limit interruption should delay work rather than erase it. A failed job resumes from durable checkpoints.
