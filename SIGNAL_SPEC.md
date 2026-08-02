# Candidate and decision specification

## The objective changed

The app no longer predicts a later +50% threshold. The prior signals are retained as candidate generators because they identify unusual event-day momentum. The final decision is now based on estimated probability and expected return for a +3% net outcome.

## 14:00 London candidate generator

The existing pre-open score remains:

```text
score = mean(
  + (log1p(trade_volume) - 8.18382400) / 4.74614788,
  - (log1p(median_spread_bps) - 6.35332542) / 1.52922959,
  + (realised_second_log_vol - 0.18287512) / 0.22326549
)
```

Candidates at or above the original score threshold enter probability evaluation. The historical outcome starts from the first regular-session bar open, not the 14:00 pre-market price.

## 17:00 London candidate generator

Stocks with substantial event-day momentum are evaluated. The prior +13.776879% level remains a model feature and trigger-strength reference, not a promise that +50% will occur.

## Trade-grade decision

The final trade-grade decision requires:

- estimated P(+3% net) >= 65%;
- conservative lower bound >= 55%;
- expected net return >= +1%;
- P(drawdown <= -5%) <= 25%;
- adequate historical depth;
- acceptable spread and liquidity;
- eligible security and data quality.

Every passing stock is retained. There is no top-five or other daily limit.

## Alert-only safety

The scanner has no order endpoint, position-management function or live-trading switch.
