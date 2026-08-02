# Changelog

## 2.0.0

- Removed +50% as the outcome target.
- Added +3% net target with configurable round-trip cost allowance.
- Added transparent time-aware empirical probability model.
- Added probability lower-bound, expected-return and downside-risk gates.
- Added security-type, fractionability, spread and displayed-liquidity checks.
- Added 30-day historical calibration queue.
- Added conservative post-close target-before-stop-or-close outcome labels for model reuse.
- Excluded legacy pre-open outcomes with the wrong entry basis.
- Added all-candidate dashboard rankings and approximate £100 P&L.
- Removed every daily stock-count limit; all independently qualifying stocks are retained.
- Expanded CSV history export and model audit fields.
- Preserved SIP REST-only operation, missed-cutoff recovery and resumable checkpoints.
- Preserved alert-only/no-order safety.
