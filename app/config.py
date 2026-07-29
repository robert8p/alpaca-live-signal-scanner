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
    version: str = "1.1.0"
    alpaca_api_key: str = os.getenv("ALPACA_API_KEY", "")
    alpaca_secret_key: str = os.getenv("ALPACA_SECRET_KEY", "")
    alpaca_trading_base_url: str = os.getenv(
        "ALPACA_TRADING_BASE_URL", "https://paper-api.alpaca.markets"
    )
    alpaca_data_base_url: str = os.getenv(
        "ALPACA_DATA_BASE_URL", "https://data.alpaca.markets"
    )
    alpaca_stream_base_url: str = os.getenv(
        "ALPACA_STREAM_BASE_URL", "wss://stream.data.alpaca.markets"
    )
    scanner_feed: str = os.getenv("SCANNER_FEED", "sip").lower()
    alpaca_plan: str = os.getenv("ALPACA_PLAN", "algo_trader_plus").lower()
    iex_test_symbols: tuple[str, ...] = tuple(
        s.strip().upper() for s in os.getenv("IEX_TEST_SYMBOLS", "").split(",") if s.strip()
    )

    # Alpaca publishes 200 historical requests/minute for Basic and 10,000/minute
    # for Algo Trader Plus. Defaults deliberately retain a 10% safety margin.
    alpaca_market_data_rpm: int = _int(
        "ALPACA_MARKET_DATA_RPM",
        9000 if os.getenv("ALPACA_PLAN", "algo_trader_plus").lower() == "algo_trader_plus" else 180,
    )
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

    preopen_exact_candidate_limit: int = _int("PREOPEN_EXACT_CANDIDATE_LIMIT", 600)
    preopen_alert_top_n: int = _int("PREOPEN_ALERT_TOP_N", 20)
    midday_alert_top_n: int = _int("MIDDAY_ALERT_TOP_N", 50)
    midday_watch_threshold_pct: float = _float("MIDDAY_WATCH_THRESHOLD_PCT", 10.0)

    worker_poll_seconds: int = _int("WORKER_POLL_SECONDS", 5)
    checkpoint_seconds: int = _int("CHECKPOINT_SECONDS", 60)
    auto_retry_limit: int = _int("AUTO_RETRY_LIMIT", 5)
    detail_concurrency: int = _int("DETAIL_CONCURRENCY", 12)
    max_detail_pages_per_symbol: int = _int("MAX_DETAIL_PAGES_PER_SYMBOL", 250)
    request_timeout_seconds: int = _int("REQUEST_TIMEOUT_SECONDS", 90)
    max_http_retries: int = _int("MAX_HTTP_RETRIES", 7)
    request_pause_seconds: float = _float("REQUEST_PAUSE_SECONDS", 0.0)
    lease_seconds: int = _int("SCANNER_LEASE_SECONDS", 60)
    due_job_grace_minutes: int = _int("DUE_JOB_GRACE_MINUTES", 30)
    stale_job_minutes: int = _int("STALE_JOB_MINUTES", 20)

    # Post-signal historical review. Each alert is independently checkpointed in
    # the database, so a worker restart resumes only unresolved outcomes.
    performance_review_enabled: bool = _bool("PERFORMANCE_REVIEW_ENABLED", True)
    performance_review_delay_minutes: int = _int("PERFORMANCE_REVIEW_DELAY_MINUTES", 10)
    performance_review_retry_limit: int = _int("PERFORMANCE_REVIEW_RETRY_LIMIT", 10)
    performance_review_batch_size: int = _int("PERFORMANCE_REVIEW_BATCH_SIZE", 10)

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
    def effective_detail_concurrency(self) -> int:
        # A Basic-plan budget of 180 RPM should not launch twelve simultaneous
        # historical paginations. Plus remains capped by DETAIL_CONCURRENCY.
        budget_based = max(1, self.alpaca_market_data_rpm // 60)
        return min(self.detail_concurrency, budget_based)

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
        if self.scanner_feed not in {"sip", "iex"}:
            raise RuntimeError("SCANNER_FEED must be sip or iex")
        if self.scanner_feed == "sip" and self.alpaca_plan != "algo_trader_plus":
            raise RuntimeError("SIP production scanning requires ALPACA_PLAN=algo_trader_plus")
        if self.alpaca_market_data_rpm < 1 or self.alpaca_trading_api_rpm < 1:
            raise RuntimeError("Alpaca RPM limits must be positive")


settings = Settings()
