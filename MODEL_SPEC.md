# Model specification — v2.0.0

## Objective

Estimate, at each supported decision point, whether a candidate stock has a high enough probability of producing at least +3% net after a 0.5% cost allowance.

## Candidate generators

The former +50% signals are retained only to define economically plausible candidate populations:

1. 14:00 Europe/London pre-open activity/liquidity/volatility screen.
2. 17:00 Europe/London event-day momentum screen.

They do not themselves produce a trade-grade decision.

## Label

```text
success = +3.5% gross target is reached before the -5% stop or market close
```

When successful, the simulated result is +3.0% net. A stop exit is modelled at -5.0% gross less the 0.5% cost allowance. If neither target nor stop is reached, the result is the regular-session close return less 0.5%. If both levels occur within one minute, the stop is conservatively assumed first.

The model also records whether the post-entry path fell 5% or more below entry.

## Features

The model uses available candidate fields including:

- trigger strength and return from prior close;
- pre-market or intraday volume;
- recent five- and fifteen-minute return;
- realised volatility and range;
- distance from intraday high;
- quote spread and displayed ask notional;
- price and other event-time quality fields.

Only features present in both candidate and historical examples are compared. At least three shared features are required.

## Estimator

- Robust scale: median and median absolute deviation.
- Distance: mean normalised Euclidean distance across shared features.
- Neighbours: up to 75 nearest prior observations of the same scan type.
- Similarity weight: Gaussian decay by distance.
- Recency weight: half-life of 60 days.
- Same-symbol examples: excluded by default.
- Probability shrinkage: empirical rate with a six-observation prior.
- Uncertainty: Wilson lower confidence bound using effective sample size.

## Default trade-grade gates

All conditions must pass:

- effective sample size >= 30;
- at least 10 distinct historical dates;
- estimated success probability >= 0.65;
- Wilson lower bound >= 0.55;
- expected net return >= +1.0%;
- probability of a 5% drawdown <= 0.25;
- ordinary eligible security;
- tradeable on Alpaca;
- fractionable where the configured notional cannot buy a whole share;
- spread <= 100 basis points;
- displayed ask notional >= US$250;
- no unresolved data-quality exclusion.

## No daily count limit

Every candidate passing all gates is marked trade-grade. The model never keeps only the top five or any other arbitrary number.

## Time integrity

For a candidate on date D, only completed observations from dates before D are eligible. Historical calibration jobs are always marked calibration/research and do not generate retrospective trade alerts.
