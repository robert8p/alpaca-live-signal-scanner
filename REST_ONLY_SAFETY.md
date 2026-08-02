# SIP REST-only safety

The scanner does not open an Alpaca market-data WebSocket. It reconstructs each frozen cutoff using cutoff-bounded historical SIP REST requests.

This permits it to coexist with another application using the account's SIP stream connection.

Safeguards:

- future cutoffs cannot be claimed;
- missed cutoffs can be reconstructed;
- returned records are filtered against the cutoff again in code;
- universes, coarse batches and exact candidates are checkpointed;
- current-day 17:00 work can pre-empt slower historical/pre-open catch-up;
- historical calibration suppresses stale external notifications.
