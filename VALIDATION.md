# Validation

The package is validated locally, not against the user's live Alpaca/Supabase deployment.

Checks performed (34 automated tests passed):

- Python compilation.
- JavaScript syntax validation.
- FastAPI health endpoint.
- Standalone schema and upgrade migration presence.
- SIP REST-only mode and no WebSocket dependency.
- No Alpaca order endpoint or order-placement function.
- +3% net / +3.5% gross outcome calculation.
- Pre-open post-open entry basis.
- Wilson confidence-bound calculation.
- Time-aware no-history model behaviour.
- No daily stock-count cap in configuration or output logic.
- Resumable scan/calibration tables and claim functions.
- ZIP integrity and package manifest.

Operational validation after deployment should confirm:

1. `/health` reports version 2.0.0.
2. Worker heartbeat is current.
3. The 30-day calibration request completes or resumes after interruption.
4. Model observation/date counts increase.
5. Historical jobs issue no retrospective external trade alerts.
6. Current-day alerts retain all independently qualifying rows.
