# V1.2.0 architecture

```text
London-time scheduler
        │
        ├── refuses future cutoffs
        ├── recreates missed cutoffs (default lookback: 3 days)
        ▼
Durable scan job
        │
        ├── active/tradable Alpaca universe (saved once)
        ├── split-action exclusions
        ├── SIP daily bars for prior close
        ├── SIP one-minute bars in resumable symbol batches
        ▼
Signal-specific stage
        │
        ├── 14:00: global coarse ranking → exact trades + NBBO quotes
        └── 17:00: full-universe return screen → exact trades for movers
        ▼
Alerts + post-close outcome review
```

## Resumption boundaries

`live_scan_batches` records each universe/coarse batch. Its compressed JSON artifact is stored under:

```text
rest-jobs/<job-id>/<phase>/<batch-key>.json.gz
```

`live_scan_candidates` records each exact candidate. Completed batches and candidates are skipped after any worker crash, redeployment or HTTP failure.

## Cutoff integrity

All historical requests have an `end` at the frozen cutoff. Returned bars/trades/quotes are filtered again in code. A 15-second settlement delay allows Alpaca to publish the final pre-cutoff records without changing the cutoff itself.

## 17:00 priority

If a pre-open job is still running when the same day's 17:00 job becomes due, the worker cancels the task safely. The pre-open job is requeued with all checkpoints intact; the newest due cutoff is claimed first.
