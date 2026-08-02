from __future__ import annotations

import os
from dataclasses import dataclass


def _bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    return int(raw) if raw not in (None, "") else default


def _float(name: str, default: float) -> float:
    raw = os.getenv(name)
    return float(raw) if raw not in (None, "") else default


@dataclass(frozen=True)
class Settings:
    version: str = "2.0.0"
    alpaca_api_key: str = os.getenv("ALPACA_API_KEY", "")
    alpaca_secret_key: str = os.getenv("ALPACA_SECRET_KEY", "")
    alpaca_trading_base_url: str = os.getenv(
        "ALPACA_TRADING_BASE_URL", "https://paper-api.alpaca.markets"
    )
    alpaca_data_base_url: str = os.getenv(
        "ALPACA_DATA_BASE_URL", "https://data.alpaca.markets"
    )

    # SIP REST-only: the scanner deliberately opens no market-data WebSocket.
    scanner_feed: str = os.getenv("SCANNER_FEED", "sip").lower()
    scanner_data_mode: str = os.getenv("SCANNER_DATA_MODE", "sip_rest_only").lower()
    alpaca_plan: str = os.getenv("ALPACA_PLAN", "algo_trader_plus").lower()

    # One shared safety budget across every Alpaca market-data endpoint.
    alpaca_market_data_rpm: int = _int("ALPACA_MARKET_DATA_RPM", 9000)
    alpaca_trading_api_rpm: int = _int("ALPACA_TRADING_API_RPM", 180)
    alpaca_rate_window_seconds: int = _int("ALPACA_RATE_WINDOW_SECONDS", 60)
    alpaca_max_rate_limit_retries: int = _int("ALPACA_MAX_RATE_LIMIT_RETRIES", 120)
    alpaca_max_retry_after_seconds: int = _int("ALPACA_MAX_RETRY_AFTER_SECONDS", 120)

    supabase_url: str = os.getenv("SUPABASE_URL", "")
    supabase_service_role_key: str = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
    storage_bucket: str = os.getenv("SUPABASE_STORAGE_BUCKET", "alpaca-live-scanner")

    app_username: str = os.getenv("APP_USERNAME", "admin")
    app_password: str = os.getenv("APP_PASSWORD", "")
    public_base_url: str = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
    app_environment: str = os.getenv("APP_ENVIRONMENT", "production")

    signal_timezone: str = os.getenv("SIGNAL_TIMEZONE", "Europe/London")
    preopen_decision_hour: int = _int("PREOPEN_DECISION_HOUR", 14)
    preopen_decision_minute: int = _int("PREOPEN_DECISION_MINUTE", 0)
    midday_decision_hour: int = _int("MIDDAY_DECISION_HOUR", 17)
    midday_decision_minute: int = _int("MIDDAY_DECISION_MINUTE", 0)

    # Existing validated trigger definitions remain candidate generators only.
    preopen_exact_candidate_limit: int = _int("PREOPEN_EXACT_CANDIDATE_LIMIT", 250)
    midday_watch_threshold_pct: float = _float("MIDDAY_WATCH_THRESHOLD_PCT", 10.0)
    midday_exact_lookback_minutes: int = _int("MIDDAY_EXACT_LOOKBACK_MINUTES", 180)

    # New economic objective. Percentages are currency-invariant; the GBP value
    # is used only to display the approximate capital requirement and P&L.
    target_net_return_pct: float = _float("TARGET_NET_RETURN_PCT", 3.0)
    total_cost_buffer_pct: float = _float("TOTAL_COST_BUFFER_PCT", 0.50)
    position_size_gbp: float = _float("POSITION_SIZE_GBP", 100.0)
    position_notional_usd: float = _float("POSITION_NOTIONAL_USD", 130.0)
    minimum_displayed_notional_usd: float = _float("MIN_DISPLAYED_NOTIONAL_USD", 250.0)
    maximum_spread_bps: float = _float("MAXIMUM_SPREAD_BPS", 100.0)
    maximum_loss_risk_pct: float = _float("MAXIMUM_LOSS_RISK_PCT", 5.0)

    # Conservative empirical probability gate. There is deliberately no maximum
    # number of qualifying stocks per day: every independently qualifying stock
    # is retained and flagged.
    model_version: str = os.getenv("MODEL_VERSION", "empirical_knn_v1")
    model_min_effective_samples: float = _float("MODEL_MIN_EFFECTIVE_SAMPLES", 30.0)
    model_min_distinct_dates: int = _int("MODEL_MIN_DISTINCT_DATES", 10)
    model_max_neighbours: int = _int("MODEL_MAX_NEIGHBOURS", 75)
    model_min_probability: float = _float("MODEL_MIN_PROBABILITY", 0.65)
    model_min_probability_lower_bound: float = _float("MODEL_MIN_PROBABILITY_LOWER_BOUND", 0.55)
    model_min_expected_net_return_pct: float = _float("MODEL_MIN_EXPECTED_NET_RETURN_PCT", 1.0)
    model_max_probability_loss_5pct: float = _float("MODEL_MAX_PROBABILITY_LOSS_5PCT", 0.25)
    model_recency_half_life_days: float = _float("MODEL_RECENCY_HALF_LIFE_DAYS", 60.0)
    model_exclude_same_symbol: bool = _bool("MODEL_EXCLUDE_SAME_SYMBOL", True)
    notify_watch_candidates: bool = _bool("NOTIFY_WATCH_CANDIDATES", False)
    alert_digest_chunk_size: int = _int("ALERT_DIGEST_CHUNK_SIZE", 25)

    # Historical calibration bootstrap. The button queues up to 30 calendar days;
    # current-day scans are always prioritised by the job claim function.
    calibration_default_lookback_days: int = _int("CALIBRATION_DEFAULT_LOOKBACK_DAYS", 30)
    calibration_max_lookback_days: int = _int("CALIBRATION_MAX_LOOKBACK_DAYS", 60)

    worker_poll_seconds: int = _int("WORKER_POLL_SECONDS", 10)
    rest_cutoff_settle_seconds: int = _int("REST_CUTOFF_SETTLE_SECONDS", 15)
    auto_retry_limit: int = _int("AUTO_RETRY_LIMIT", 5)
    stale_job_minutes: int = _int("STALE_JOB_MINUTES", 20)
    lease_seconds: int = _int("SCANNER_LEASE_SECONDS", 60)

    rest_symbol_batch_size: int = _int("REST_SYMBOL_BATCH_SIZE", 150)
    rest_batch_concurrency: int = _int("REST_BATCH_CONCURRENCY", 8)
    detail_concurrency: int = _int("DETAIL_CONCURRENCY", 12)
    max_detail_pages_per_symbol: int = _int("MAX_DETAIL_PAGES_PER_SYMBOL", 250)
    prior_close_lookback_days: int = _int("PRIOR_CLOSE_LOOKBACK_DAYS", 14)
    missed_scan_lookback_days: int = _int("MISSED_SCAN_LOOKBACK_DAYS", 3)
    request_timeout_seconds: int = _int("REQUEST_TIMEOUT_SECONDS", 90)
    max_http_retries: int = _int("MAX_HTTP_RETRIES", 7)
    request_pause_seconds: float = _float("REQUEST_PAUSE_SECONDS", 0.0)

    performance_review_enabled: bool = _bool("PERFORMANCE_REVIEW_ENABLED", True)
    performance_review_delay_minutes: int = _int("PERFORMANCE_REVIEW_DELAY_MINUTES", 10)
    performance_review_retry_limit: int = _int("PERFORMANCE_REVIEW_RETRY_LIMIT", 10)

    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")
    alert_webhook_url: str = os.getenv("ALERT_WEBHOOK_URL", "")

    smtp_host: str = os.getenv("SMTP_HOST", "")
    smtp_port: int = _int("SMTP_PORT", 587)
    smtp_username: str = os.getenv("SMTP_USERNAME", "")
    smtp_password: str = os.getenv("SMTP_PASSWORD", "")
    smtp_use_tls: bool = _bool("SMTP_USE_TLS", True)
    alert_email_from: str = os.getenv("ALERT_EMAIL_FROM", "")
    alert_email_to: str = os.getenv("ALERT_EMAIL_TO", "")

    @property
    def gross_target_pct(self) -> float:
        return self.target_net_return_pct + self.total_cost_buffer_pct

    @property
    def effective_detail_concurrency(self) -> int:
        budget_based = max(1, self.alpaca_market_data_rpm // 60)
        return min(self.detail_concurrency, budget_based)

    @property
    def effective_batch_concurrency(self) -> int:
        budget_based = max(1, self.alpaca_market_data_rpm // 120)
        return min(self.rest_batch_concurrency, budget_based)

    def validate_web(self) -> None:
        missing = [
            name
            for name, value in (
                ("SUPABASE_URL", self.supabase_url),
                ("SUPABASE_SERVICE_ROLE_KEY", self.supabase_service_role_key),
                ("APP_PASSWORD", self.app_password),
            )
            if not value
        ]
        if missing:
            raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")

    def validate_worker(self) -> None:
        missing = [
            name
            for name, value in (
                ("ALPACA_API_KEY", self.alpaca_api_key),
                ("ALPACA_SECRET_KEY", self.alpaca_secret_key),
                ("SUPABASE_URL", self.supabase_url),
                ("SUPABASE_SERVICE_ROLE_KEY", self.supabase_service_role_key),
            )
            if not value
        ]
        if missing:
            raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")
        if self.scanner_feed != "sip":
            raise RuntimeError("V2.0.0 production scanner is SIP REST-only; set SCANNER_FEED=sip")
        if self.scanner_data_mode != "sip_rest_only":
            raise RuntimeError("SCANNER_DATA_MODE must be sip_rest_only")
        if self.alpaca_plan != "algo_trader_plus":
            raise RuntimeError("Current/recent SIP REST scanning requires ALPACA_PLAN=algo_trader_plus")
        if self.alpaca_market_data_rpm < 1 or self.alpaca_trading_api_rpm < 1:
            raise RuntimeError("Alpaca RPM limits must be positive")
        if self.rest_symbol_batch_size < 1:
            raise RuntimeError("REST_SYMBOL_BATCH_SIZE must be positive")
        if self.target_net_return_pct <= 0 or self.total_cost_buffer_pct < 0:
            raise RuntimeError("Target return must be positive and cost buffer cannot be negative")
        if not 0 < self.model_min_probability < 1:
            raise RuntimeError("MODEL_MIN_PROBABILITY must be between 0 and 1")


settings = Settings()
