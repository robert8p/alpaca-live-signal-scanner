# V2.0.0 architecture

```text
London-time scheduler
        │
        ├── reconstructs exact 14:00 / 17:00 cutoffs with SIP REST
        ├── refuses future cutoffs
        └── restores missed/retried jobs from durable checkpoints
        ▼
Candidate generation
        │
        ├── Alpaca active/tradeable universe and asset metadata
        ├── 14:00 pre-open activity shortlist + exact trades/NBBO
        └── 17:00 whole-universe momentum screen + exact cutoff quote/trade
        ▼
Practical quality gates
        │
        ├── ordinary security / tradeable / fractionability
        ├── spread and displayed ask notional
        └── data quality and corporate-action guards
        ▼
Time-aware empirical probability model
        │
        ├── prior dates only
        ├── same-symbol exclusion
        ├── nearest comparable observations
        ├── probability + Wilson lower bound
        ├── expected net return
        └── downside probability
        ▼
All independently qualifying stocks
        │
        ├── TRADE / WATCH / RESEARCH / REJECT
        ├── no daily stock-count cap
        ├── approximate £100 P&L and total capital requirement
        └── dashboard + optional notification
        ▼
Post-close outcome review
        │
        ├── +3.5% gross target before -5% stop / close
        ├── target-stop-close net result
        ├── maximum gain/drawdown
        └── reusable calibration observation
```

## Resumption boundaries

- Durable scan job record.
- Saved universe artifact.
- Completed coarse symbol batches.
- Completed exact candidates.
- Independent post-close outcome jobs.
- Independent historical calibration request.

A failure retries the same job. Completed work is skipped.

## Full-history calibration

The calibration request queues prior 14:00 and 17:00 cutoff jobs across the requested lookback. Live current-day work is claimed first. Historical jobs do not issue trade alerts; they only populate the model evidence base.
