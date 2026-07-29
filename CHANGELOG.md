# Changelog

## 1.1.0

- Added account-plan-aware Alpaca REST rate limiting.
- Added global pause and resume for HTTP 429 responses.
- Added automatic concurrency reduction under smaller request budgets.
- Added rate-limit and stream health metrics to the dashboard.
- Added independently resumable post-alert performance reviews.
- Added 5/15/30/60-minute, close, maximum-gain and maximum-drawdown metrics.
- Added +50% follow-through measurement and first-hit timestamp.
- Added historical-performance dashboard filters and CSV export.
- Added migration that queues existing v1.0.0 alerts for review.
- Preserved frozen signal definitions and alert-only safety.
