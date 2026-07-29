# Validation — v1.1.0

Completed package checks:

- Python compilation of every application module;
- 27 automated tests;
- frozen signal formula tests;
- rolling-window limiter diagnostic test;
- post-signal performance calculation test;
- standalone schema check;
- historical outcome table/RPC presence;
- alert-only health check;
- no Alpaca order endpoint in source;
- web and worker Blueprint presence;
- JavaScript syntax validation;
- ZIP integrity validation.

Not validated in this offline build environment:

- the user's live Alpaca subscription and actual account limits;
- live SIP WebSocket throughput;
- Telegram/SMTP credentials;
- real Supabase/Render deployment.

The first live deployment should therefore be treated as an operational validation, not a trading launch.
