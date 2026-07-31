# Changelog

## 1.2.0

- Replaced continuous SIP WebSocket dependence with SIP REST-only reconstruction.
- Added durable universe and symbol-batch checkpoints.
- Added missed-cutoff reconstruction.
- Added database and worker guards against running future jobs.
- Added current-day 17:00 priority over unfinished pre-open catch-up.
- Added invalid-symbol recovery for multi-symbol bar requests.
- Preserved exact frozen signal formulas and historical post-review.
- Suppressed stale external notifications for prior-day catch-up jobs.
