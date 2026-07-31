# Frozen live-signal specification

This scanner implements the two candidate signals that survived discovery, chronological validation and an untouched sealed test. The formulas are not retuned in this app.

## Signal 1 — 14:00 Europe/London pre-open ranking

Decision cutoff:

```text
14:00 Europe/London
```

The app reconstructs the same one-second features used in the historical study between 04:00 America/New_York and the decision cutoff:

- total eligible trade volume;
- median of each second's minimum NBBO spread, expressed in basis points;
- square root of the sum of squared consecutive one-second log returns.

The frozen score is:

```text
score = mean(
  + (log1p(trade_volume) - 8.18382400) / 4.74614788,
  - (log1p(median_spread_bps) - 6.35332542) / 1.52922959,
  + (realised_second_log_vol - 0.18287512) / 0.22326549
)
```

A stock matches when:

```text
score >= -0.007082378439967338
```

### Practical live architecture

Streaming every SIP quote for every US stock would generate an unnecessarily large quote firehose. The scanner therefore:

1. watches one-minute bars for the complete Alpaca-tradeable universe;
2. ranks active pre-market stocks using volume, range, minute volatility and absolute return;
3. reconstructs the exact frozen raw-trade/NBBO features for the top configured candidate set (600 by default);
4. alerts on candidates that cross the frozen score threshold.

The dashboard and alerts disclose the exact candidate coverage. Increase `PREOPEN_EXACT_CANDIDATE_LIMIT` if the worker has sufficient time, memory and bandwidth.

During the short spring/autumn periods when 14:00 London occurs after the US market has already opened, the app skips this signal rather than silently alter the frozen definition.

## Signal 2 — 17:00 Europe/London return threshold

Decision cutoff:

```text
17:00 Europe/London
```

The frozen signal is:

```text
return from previous regular-session close > 13.776879223878035%
```

The entire eligible universe is evaluated. The scanner subscribes to exact trades for stocks already near the threshold and otherwise uses the latest completed one-minute bar available at the frozen cutoff. Every proxy-priced alert is marked with a quality flag.

## Corporate actions

Stocks reported by Alpaca as undergoing a forward split, reverse split or unit split on the scan date are excluded. Alpaca warns that corporate-action records can be delayed, so this guard is useful but cannot be treated as infallible.

## No execution capability

This package contains no order endpoint, no account-position logic and no automated trading function. It produces research alerts only.

## Post-alert performance review

The historical review does not alter either signal. It starts at the stored alert cutoff and measures subsequent one-minute bars through the regular-session close. The recorded alert price is the return basis where available; otherwise the first post-alert bar open is used and flagged as a proxy.

Reported 5/15/30/60-minute, close, maximum-gain and maximum-drawdown figures are observational diagnostics. They do not model executable asks, bids, position size, slippage, halts or failed fills.

## V1.2.0 data delivery

The formulas and thresholds above are unchanged. V1.2.0 reconstructs input data from Alpaca SIP REST endpoints at the frozen cutoff rather than relying on a live WebSocket state. Every request is cutoff-bounded and resumable.
