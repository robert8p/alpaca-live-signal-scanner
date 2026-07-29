from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

PREOPEN_THRESHOLD = -0.007082378439967338
MIDDAY_THRESHOLD_PCT = 13.776879223878035

PREOPEN_COMPONENTS = {
    "log1p_trade_volume": {"mean": 8.18382400, "sd": 4.74614788, "sign": 1.0},
    "log1p_median_spread_bps": {"mean": 6.35332542, "sd": 1.52922959, "sign": -1.0},
    "realized_second_log_vol": {"mean": 0.18287512, "sd": 0.22326549, "sign": 1.0},
}


def parse_ts(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def frozen_preopen_score(
    trade_volume: int,
    median_spread_bps: float,
    realized_second_log_vol: float,
) -> float:
    values = {
        "log1p_trade_volume": math.log1p(max(0, int(trade_volume))),
        "log1p_median_spread_bps": math.log1p(max(0.0, float(median_spread_bps))),
        "realized_second_log_vol": max(0.0, float(realized_second_log_vol)),
    }
    terms = []
    for name, spec in PREOPEN_COMPONENTS.items():
        terms.append(spec["sign"] * (values[name] - spec["mean"]) / spec["sd"])
    return sum(terms) / len(terms)


def realized_log_vol(prices_by_second: dict[int, float]) -> float:
    prices = [prices_by_second[key] for key in sorted(prices_by_second)]
    if len(prices) < 2:
        return 0.0
    values = [
        math.log(current / previous)
        for previous, current in zip(prices, prices[1:])
        if previous > 0 and current > 0
    ]
    return math.sqrt(sum(value * value for value in values)) if values else 0.0


class FrozenPreopenAccumulator:
    """Recreates the exact one-second feature construction used in V3/V4."""

    def __init__(self, feature_end: datetime):
        self.feature_end = feature_end.astimezone(timezone.utc)
        self.trade_volume = 0
        self.last_trade_by_second: dict[int, float] = {}
        self.quote_seconds: dict[int, dict[str, float]] = {}
        self.trade_count = 0
        self.quote_count = 0
        self.trade_pages = 0
        self.quote_pages = 0
        self.truncated = False

    def add_trade(self, row: dict[str, Any]) -> None:
        ts = parse_ts(row.get("t") or row.get("timestamp"))
        if ts >= self.feature_end:
            return
        price = float(row.get("p") if row.get("p") is not None else row.get("price") or 0)
        size = int(row.get("s") if row.get("s") is not None else row.get("size_shares") or 0)
        if price <= 0 or size <= 0:
            return
        self.trade_volume += size
        self.last_trade_by_second[int(ts.timestamp())] = price
        self.trade_count += 1

    def add_quote(self, row: dict[str, Any]) -> None:
        ts = parse_ts(row.get("t") or row.get("timestamp"))
        if ts >= self.feature_end:
            return
        bid = float(row.get("bp") if row.get("bp") is not None else row.get("bid_price") or 0)
        ask = float(row.get("ap") if row.get("ap") is not None else row.get("ask_price") or 0)
        if bid <= 0 or ask < bid:
            return
        sec = int(ts.timestamp())
        spread = ask - bid
        state = self.quote_seconds.setdefault(
            sec, {"bid": bid, "ask": ask, "min_spread": spread}
        )
        state["bid"] = bid
        state["ask"] = ask
        state["min_spread"] = min(state["min_spread"], spread)
        self.quote_count += 1

    def summary(self) -> dict[str, Any] | None:
        spreads: list[float] = []
        for sec in sorted(self.quote_seconds):
            state = self.quote_seconds[sec]
            midpoint = (state["bid"] + state["ask"]) / 2
            if midpoint > 0:
                spreads.append(state["min_spread"] / midpoint * 10_000)
        med = statistics.median(spreads) if spreads else None
        if self.trade_volume <= 0 or med is None or not self.last_trade_by_second:
            return None
        rv = realized_log_vol(self.last_trade_by_second)
        last_trade_second = max(self.last_trade_by_second)
        return {
            "trade_volume": self.trade_volume,
            "median_spread_bps": med,
            "realized_second_log_vol": rv,
            "last_trade_price": self.last_trade_by_second[last_trade_second],
            "last_trade_at": datetime.fromtimestamp(last_trade_second, timezone.utc).isoformat(),
            "trade_seconds": len(self.last_trade_by_second),
            "quote_seconds": len(self.quote_seconds),
            "trade_count": self.trade_count,
            "quote_count": self.quote_count,
            "trade_pages": self.trade_pages,
            "quote_pages": self.quote_pages,
            "truncated": self.truncated,
            "score": frozen_preopen_score(self.trade_volume, med, rv),
        }


@dataclass
class CoarseSymbolState:
    volume: int = 0
    first_price: float | None = None
    last_price: float | None = None
    high: float | None = None
    low: float | None = None
    last_bar_at: str | None = None
    closes_by_minute: dict[int, float] = field(default_factory=dict)
    volume_by_minute: dict[int, int] = field(default_factory=dict)

    def update_bar(self, bar: dict[str, Any]) -> None:
        timestamp = parse_ts(bar.get("t") or bar.get("timestamp"))
        close = float(bar.get("c") if bar.get("c") is not None else bar.get("close") or 0)
        high = float(bar.get("h") if bar.get("h") is not None else bar.get("high") or close)
        low = float(bar.get("l") if bar.get("l") is not None else bar.get("low") or close)
        volume = int(bar.get("v") if bar.get("v") is not None else bar.get("volume") or 0)
        if close <= 0:
            return
        minute = int(timestamp.timestamp() // 60)
        previous_volume = self.volume_by_minute.get(minute, 0)
        self.volume += max(0, volume - previous_volume)
        self.volume_by_minute[minute] = max(previous_volume, volume)
        self.closes_by_minute[minute] = close
        if self.first_price is None:
            self.first_price = float(bar.get("o") or bar.get("open") or close)
        self.last_price = close
        self.high = high if self.high is None else max(self.high, high)
        self.low = low if self.low is None else min(self.low, low)
        self.last_bar_at = timestamp.isoformat()

    def minute_realized_vol(self) -> float:
        return realized_log_vol({key * 60: value for key, value in self.closes_by_minute.items()})

    def range_pct(self) -> float:
        if not self.low or not self.high or self.low <= 0:
            return 0.0
        return (self.high / self.low - 1.0) * 100.0

    def return_pct(self, prior_close: float | None) -> float | None:
        if not prior_close or not self.last_price:
            return None
        return (self.last_price / prior_close - 1.0) * 100.0

    def to_json(self) -> dict[str, Any]:
        return {
            "volume": self.volume,
            "first_price": self.first_price,
            "last_price": self.last_price,
            "high": self.high,
            "low": self.low,
            "last_bar_at": self.last_bar_at,
            "closes_by_minute": {str(k): v for k, v in self.closes_by_minute.items()},
            "volume_by_minute": {str(k): v for k, v in self.volume_by_minute.items()},
        }

    @classmethod
    def from_json(cls, value: dict[str, Any]) -> "CoarseSymbolState":
        return cls(
            volume=int(value.get("volume") or 0),
            first_price=value.get("first_price"),
            last_price=value.get("last_price"),
            high=value.get("high"),
            low=value.get("low"),
            last_bar_at=value.get("last_bar_at"),
            closes_by_minute={
                int(k): float(v) for k, v in (value.get("closes_by_minute") or {}).items()
            },
            volume_by_minute={
                int(k): int(v) for k, v in (value.get("volume_by_minute") or {}).items()
            },
        )


@dataclass
class DailyScannerState:
    trade_date: str
    prior_closes: dict[str, float] = field(default_factory=dict)
    coarse: dict[str, CoarseSymbolState] = field(default_factory=dict)
    exact_trade_prices: dict[str, tuple[str, float]] = field(default_factory=dict)
    checkpointed_at: str | None = None
    bar_messages: int = 0
    trade_messages: int = 0

    def update_bar(self, symbol: str, bar: dict[str, Any]) -> None:
        state = self.coarse.setdefault(symbol, CoarseSymbolState())
        state.update_bar(bar)
        self.bar_messages += 1

    def update_trade(self, symbol: str, trade: dict[str, Any]) -> None:
        ts = parse_ts(trade.get("t") or trade.get("timestamp"))
        price = float(trade.get("p") if trade.get("p") is not None else trade.get("price") or 0)
        if price <= 0:
            return
        current = self.exact_trade_prices.get(symbol)
        if current is None or parse_ts(current[0]) <= ts:
            self.exact_trade_prices[symbol] = (ts.isoformat(), price)
        self.trade_messages += 1

    def to_json(self) -> dict[str, Any]:
        return {
            "trade_date": self.trade_date,
            "prior_closes": self.prior_closes,
            "coarse": {symbol: state.to_json() for symbol, state in self.coarse.items()},
            "exact_trade_prices": {
                symbol: [value[0], value[1]] for symbol, value in self.exact_trade_prices.items()
            },
            "checkpointed_at": self.checkpointed_at,
            "bar_messages": self.bar_messages,
            "trade_messages": self.trade_messages,
        }

    @classmethod
    def from_json(cls, value: dict[str, Any]) -> "DailyScannerState":
        return cls(
            trade_date=str(value["trade_date"]),
            prior_closes={str(k): float(v) for k, v in (value.get("prior_closes") or {}).items()},
            coarse={
                str(symbol): CoarseSymbolState.from_json(state)
                for symbol, state in (value.get("coarse") or {}).items()
            },
            exact_trade_prices={
                str(symbol): (str(item[0]), float(item[1]))
                for symbol, item in (value.get("exact_trade_prices") or {}).items()
            },
            checkpointed_at=value.get("checkpointed_at"),
            bar_messages=int(value.get("bar_messages") or 0),
            trade_messages=int(value.get("trade_messages") or 0),
        )


def _z_scores(values: dict[str, float]) -> dict[str, float]:
    if not values:
        return {}
    sequence = list(values.values())
    mean = statistics.fmean(sequence)
    sd = statistics.pstdev(sequence)
    if sd <= 0:
        return {key: 0.0 for key in values}
    return {key: (value - mean) / sd for key, value in values.items()}


def shortlist_preopen(
    state: DailyScannerState,
    *,
    limit: int,
) -> list[dict[str, Any]]:
    observed = {
        symbol: value
        for symbol, value in state.coarse.items()
        if value.volume > 0 and value.last_price and len(value.closes_by_minute) >= 1
    }
    if len(observed) <= limit:
        return [
            {
                "symbol": symbol,
                "coarse_volume": value.volume,
                "coarse_range_pct": value.range_pct(),
                "coarse_minute_rv": value.minute_realized_vol(),
                "coarse_return_pct": value.return_pct(state.prior_closes.get(symbol)),
                "proxy_score": 0.0,
            }
            for symbol, value in sorted(observed.items())
        ]

    log_volume = {s: math.log1p(v.volume) for s, v in observed.items()}
    ranges = {s: v.range_pct() for s, v in observed.items()}
    vols = {s: v.minute_realized_vol() for s, v in observed.items()}
    abs_returns = {
        s: abs(v.return_pct(state.prior_closes.get(s)) or 0.0) for s, v in observed.items()
    }
    z_volume = _z_scores(log_volume)
    z_range = _z_scores(ranges)
    z_vol = _z_scores(vols)
    z_return = _z_scores(abs_returns)
    rows = []
    for symbol, value in observed.items():
        proxy = 0.35 * z_volume[symbol] + 0.25 * z_range[symbol] + 0.25 * z_vol[symbol] + 0.15 * z_return[symbol]
        rows.append(
            {
                "symbol": symbol,
                "coarse_volume": value.volume,
                "coarse_range_pct": ranges[symbol],
                "coarse_minute_rv": vols[symbol],
                "coarse_return_pct": value.return_pct(state.prior_closes.get(symbol)),
                "proxy_score": proxy,
            }
        )
    rows.sort(key=lambda row: (-float(row["proxy_score"]), row["symbol"]))
    return rows[:limit]


def midday_matches(
    state: DailyScannerState,
    threshold_pct: float = MIDDAY_THRESHOLD_PCT,
    *,
    cutoff: datetime | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for symbol, coarse in state.coarse.items():
        prior_close = state.prior_closes.get(symbol)
        if not prior_close or prior_close <= 0:
            continue
        exact = state.exact_trade_prices.get(symbol)
        if exact and cutoff is not None and parse_ts(exact[0]) >= cutoff.astimezone(timezone.utc) + timedelta(seconds=1):
            exact = None
        price = exact[1] if exact else coarse.last_price
        if not price or price <= 0:
            continue
        ret = (price / prior_close - 1.0) * 100.0
        if ret > threshold_pct:
            rows.append(
                {
                    "symbol": symbol,
                    "signal_value": ret,
                    "price": price,
                    "prior_close": prior_close,
                    "exact_trade_timestamp": exact[0] if exact else None,
                    "quality": "exact_trade" if exact else "latest_completed_minute_bar",
                    "coarse_volume": coarse.volume,
                }
            )
    rows.sort(key=lambda row: (-float(row["signal_value"]), row["symbol"]))
    return rows


def calculate_signal_outcome(
    *,
    signal_at: datetime,
    signal_price: float | None,
    prior_close: float | None,
    bars: list[dict[str, Any]],
) -> dict[str, Any]:
    """Summarise post-alert price performance from fully paginated one-minute bars.

    This is a post-review measurement, not an execution simulation. Returns use
    the recorded signal price where available; otherwise the first post-signal
    bar open is used and explicitly flagged.
    """
    cutoff = parse_ts(signal_at)
    cleaned: list[tuple[datetime, float, float, float, float, int]] = []
    for row in bars:
        ts = parse_ts(row.get("t") or row.get("timestamp"))
        if ts < cutoff:
            continue
        open_price = float(row.get("o") if row.get("o") is not None else row.get("open") or 0)
        high = float(row.get("h") if row.get("h") is not None else row.get("high") or 0)
        low = float(row.get("l") if row.get("l") is not None else row.get("low") or 0)
        close = float(row.get("c") if row.get("c") is not None else row.get("close") or 0)
        volume = int(row.get("v") if row.get("v") is not None else row.get("volume") or 0)
        if close > 0 and high > 0 and low > 0:
            cleaned.append((ts, open_price or close, high, low, close, volume))
    cleaned.sort(key=lambda item: item[0])
    if not cleaned:
        raise ValueError("No post-signal minute bars were available")

    basis = float(signal_price or 0)
    basis_source = "alert_price"
    if basis <= 0:
        basis = cleaned[0][1]
        basis_source = "first_post_signal_bar_open_proxy"
    if basis <= 0:
        raise ValueError("No valid signal-price basis was available")

    def ret(price: float | None) -> float | None:
        return None if price is None or price <= 0 else (price / basis - 1.0) * 100.0

    horizon_returns: dict[str, float | None] = {}
    for minutes in (5, 15, 30, 60):
        target = cutoff + timedelta(minutes=minutes)
        selected = next((row for row in cleaned if row[0] >= target), None)
        horizon_returns[f"return_{minutes}m_pct"] = ret(selected[4]) if selected else None

    highest = max(row[2] for row in cleaned)
    lowest = min(row[3] for row in cleaned)
    final_close = cleaned[-1][4]
    threshold_price = float(prior_close or 0) * 1.5 if prior_close and prior_close > 0 else None
    threshold_hit = None
    if threshold_price:
        threshold_hit = next((row[0] for row in cleaned if row[2] >= threshold_price), None)

    return {
        "signal_price_basis": basis,
        "signal_price_basis_source": basis_source,
        "bar_count": len(cleaned),
        "first_bar_at": cleaned[0][0].isoformat(),
        "last_bar_at": cleaned[-1][0].isoformat(),
        **horizon_returns,
        "close_price": final_close,
        "return_to_close_pct": ret(final_close),
        "post_signal_high": highest,
        "max_gain_pct": ret(highest),
        "post_signal_low": lowest,
        "max_drawdown_pct": ret(lowest),
        "post_signal_volume": sum(row[5] for row in cleaned),
        "threshold_price": threshold_price,
        "hit_50pct_threshold": bool(threshold_hit),
        "first_50pct_hit_at": threshold_hit.isoformat() if threshold_hit else None,
    }
