# Alpaca Net +3% Probability Scanner v2.0.0

Alert-only scanner for Alpaca-tradeable US stocks. It no longer treats a later +50% price as the objective.

The app asks a more useful question at the established 14:00 and 17:00 London trigger points:

> Based only on earlier comparable observations, how likely is this stock to achieve at least +3% net after a conservative cost allowance, and is the expected outcome attractive enough to flag?

## Core behaviour

- Screens the Alpaca-tradeable universe using **SIP REST only**.
- Retains the existing 14:00 pre-open activity signal and 17:00 momentum trigger as **candidate generators**, not automatic trade recommendations.
- Learns from completed historical and live post-alert outcomes.
- Estimates:
  - probability of achieving +3% net;
  - conservative lower confidence bound;
  - expected net return;
  - probability of a drawdown of at least 5%;
  - effective comparable sample size and distinct historical dates.
- Applies liquidity, spread, security-type, fractionability and data-quality gates.
- Flags every stock that independently passes the frozen gates.
- Applies **no maximum number of stocks per day**.
- Shows the total approximate GBP capital required at £100 per qualifying stock.
- Stores and reviews every trigger, including rejected, watch and trade-grade candidates.
- Places no orders.

## Economic outcome definition

Default assumptions:

```text
Target net return:          +3.0%
Round-trip cost allowance:  0.5%
Required gross move:        +3.5%
Illustrative position:      £100
Large-loss diagnostic:      -5.0%
```

A historical observation is labelled successful only when the price reaches the +3.5% gross target **before** a -5% stop or market close. If a one-minute bar contains both levels, the stop is conservatively assumed to occur first. If neither level is reached, the position is modelled as exiting at the regular-session close. The 0.5% cost allowance is deducted from every exit.

Entry basis:

- **14:00 pre-open candidate:** first regular-session one-minute bar open after the US market opens. This is a conservative reproducible proxy, not a guaranteed executable quote.
- **17:00 candidate:** stored cutoff price; the first post-cutoff bar open is used only when the cutoff price is unavailable.

These labels are suitable for probability calibration and monitoring, but they are not a full order-book execution backtest.

## Probability model

The transparent `empirical_knn_v1` model uses only observations from dates earlier than the candidate date. By default, examples from the same symbol are excluded.

It compares each candidate with up to 75 historically similar observations using robustly scaled event-day features. Similar observations receive more weight; recent observations receive more weight than older ones.

A candidate cannot become trade-grade unless all default gates pass:

```text
Estimated P(+3% net):                 >= 65%
Wilson lower confidence bound:        >= 55%
Expected net return:                  >= +1%
Estimated P(drawdown of 5% or worse): <= 25%
Effective sample size:                >= 30
Distinct historical dates:            >= 10
```

It must also pass spread, displayed-liquidity, security-type and data-quality checks.

Before sufficient evidence exists, the app labels candidates **research** or **watch** rather than inventing confidence.

## Calibration bootstrap

The dashboard includes **Queue 30-day calibration**. It reconstructs the previous 30 calendar days at the frozen 14:00 and 17:00 cutoffs and reviews their subsequent outcomes.

- Current-day live jobs retain priority.
- Every job, batch and exact candidate is resumable.
- All legacy v1.x outcome rows remain available for reporting but are excluded from model training because they do not preserve target-versus-stop ordering; legacy pre-open rows also used the wrong entry basis.
- The calibration bootstrap recomputes clean v2 observations.

## Decisions shown

- **TRADE:** all model and practical-quality gates passed.
- **WATCH:** trigger exists, but one or more probability/evidence gates failed.
- **RESEARCH / CALIBRATION:** insufficient prior evidence or a historical bootstrap job.
- **REJECT:** practical entry, security-type or data-quality gate failed.

The dashboard ranks all rows by decision, estimated probability and expected return. It does not suppress valid candidates to enforce a daily count.

## Historical review

For every trigger, the app retains:

- model inputs and probability at the decision time;
- entry and price-basis source;
- whether the +3% net target was subsequently reached;
- time of first target reach;
- simulated net return under the target-or-close rule;
- maximum subsequent gain and drawdown;
- return to close;
- model eligibility and any exclusion reason.

CSV export is paginated up to 100,000 rows rather than capped at 1,000.

## Important limitations

- A probability estimate is only as reliable as the number, diversity and relevance of earlier observations.
- The first-bar/open and cutoff-price entry assumptions are not guaranteed fills.
- The model does not yet incorporate broker-specific FX conversion, tax, borrow constraints or manual reaction latency beyond the defined data basis.
- A short calibration window may be regime-specific.
- No historical model can guarantee a positive return.

Use this as a research and alerting tool. It contains no Alpaca order-submission code.

See `DEPLOYMENT.md` and `MODEL_SPEC.md`.
