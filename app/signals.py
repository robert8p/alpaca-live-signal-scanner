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
        bid_size = int(row.get("bs") if row.get("bs") is not None else row.get("bid_size") or 0)
        ask_size = int(row.get("as") if row.get("as") is not None else row.get("ask_size") or 0)
        state = self.quote_seconds.setdefault(
            sec,
            {
                "bid": bid,
                "ask": ask,
                "bid_size": bid_size,
                "ask_size": ask_size,
                "min_spread": spread,
            },
        )
        state["bid"] = bid
        state["ask"] = ask
        state["bid_size"] = bid_size
        state["ask_size"] = ask_size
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
        last_quote_second = max(self.quote_seconds)
        last_quote = self.quote_seconds[last_quote_second]
        return {
            "trade_volume": self.trade_volume,
            "median_spread_bps": med,
            "realized_second_log_vol": rv,
            "last_trade_price": self.last_trade_by_second[last_trade_second],
            "last_trade_at": datetime.fromtimestamp(last_trade_second, timezone.utc).isoformat(),
            "last_quote_at": datetime.fromtimestamp(last_quote_second, timezone.utc).isoformat(),
            "last_bid": last_quote.get("bid"),
            "last_ask": last_quote.get("ask"),
            "last_bid_size": last_quote.get("bid_size", 0),
            "last_ask_size": last_quote.get("ask_size", 0),
            "last_ask_notional": float(last_quote.get("ask") or 0) * int(last_quote.get("ask_size") or 0),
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

    def trailing_return_pct(self, minutes: int) -> float | None:
        if not self.closes_by_minute or not self.last_price or minutes <= 0:
            return None
        ordered = sorted(self.closes_by_minute.items())
        last_minute = ordered[-1][0]
        target = last_minute - minutes
        prior = None
        for minute, price in ordered:
            if minute <= target:
                prior = price
            else:
                break
        if not prior or prior <= 0:
            return None
        return (self.last_price / prior - 1.0) * 100.0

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


# ---------------------------------------------------------------------------
# V2: net +3% continuation objective and empirical probability model
# ---------------------------------------------------------------------------

@dataclass
class ProbabilityPrediction:
    probability: float | None
    lower_bound: float | None
    expected_net_return_pct: float | None
    probability_loss_5pct: float | None
    effective_sample_size: float
    raw_neighbour_count: int
    distinct_dates: int
    confidence_grade: str
    decision: str
    reasons: list[str]
    model_version: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "predicted_success_probability": self.probability,
            "probability_lower_bound": self.lower_bound,
            "expected_net_return_pct": self.expected_net_return_pct,
            "probability_loss_5pct": self.probability_loss_5pct,
            "effective_sample_size": self.effective_sample_size,
            "training_observation_count": self.raw_neighbour_count,
            "training_distinct_dates": self.distinct_dates,
            "confidence_grade": self.confidence_grade,
            "decision": self.decision,
            "decision_reasons": self.reasons,
            "model_version": self.model_version,
        }


def _number(value: Any) -> float | None:
    try:
        if value is None:
            return None
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def alert_feature_vector(row: dict[str, Any]) -> dict[str, float]:
    """Create a stable feature vector from an alert or candidate payload.

    No ticker identity, future outcome, or post-cutoff value is used. Missing
    features are permitted; distance calculation uses the available overlap.
    """
    details = row.get("details") or {}
    exact = details.get("exact_metrics") or row.get("exact_metrics") or {}
    coarse = details.get("coarse_metrics") or row.get("coarse_metrics") or {}
    scan_type = str(row.get("scan_type") or "")
    signal_value = _number(row.get("signal_value"))
    price = _number(row.get("price") or exact.get("price") or exact.get("last_trade_price"))
    volume = _number(
        exact.get("trade_volume")
        or coarse.get("coarse_volume")
        or coarse.get("volume")
    )
    spread_bps = _number(
        exact.get("spread_bps")
        or exact.get("median_spread_bps")
    )
    values: dict[str, float | None] = {
        "signal_value": signal_value,
        "log_price": math.log(max(price, 1e-6)) if price and price > 0 else None,
        "log_volume": math.log1p(max(volume or 0.0, 0.0)) if volume is not None else None,
        "spread_bps": spread_bps,
        "coarse_return_pct": _number(coarse.get("coarse_return_pct")),
        "coarse_range_pct": _number(coarse.get("coarse_range_pct")),
        "coarse_minute_rv": _number(coarse.get("coarse_minute_rv")),
        "return_5m_pct": _number(coarse.get("return_5m_pct")),
        "return_15m_pct": _number(coarse.get("return_15m_pct")),
        "distance_from_high_pct": _number(coarse.get("distance_from_high_pct")),
    }
    if scan_type == "preopen":
        values.update(
            {
                "exact_realized_vol": _number(exact.get("realized_second_log_vol")),
                "quote_seconds": _number(exact.get("quote_seconds")),
                "trade_seconds": _number(exact.get("trade_seconds")),
            }
        )
    return {key: float(value) for key, value in values.items() if value is not None}


def wilson_lower_bound(probability: float, effective_n: float, z: float = 1.96) -> float:
    if effective_n <= 0:
        return 0.0
    p = min(1.0, max(0.0, probability))
    denominator = 1.0 + z * z / effective_n
    centre = p + z * z / (2.0 * effective_n)
    margin = z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * effective_n)) / effective_n)
    return max(0.0, (centre - margin) / denominator)


@dataclass
class _TrainingExample:
    trade_date: datetime
    symbol: str
    scan_type: str
    features: dict[str, float]
    success: float
    net_return_pct: float
    loss_5pct: float


class EmpiricalContinuationModel:
    """Transparent, time-aware nearest-neighbour probability estimator.

    It is deliberately conservative: only earlier dates are used, same-symbol
    examples can be excluded, and a Wilson lower bound plus expected-return and
    downside gates are required before a candidate becomes trade-grade.
    """

    def __init__(
        self,
        rows: list[dict[str, Any]],
        *,
        model_version: str,
        current_trade_date: datetime,
        target_net_pct: float,
        cost_buffer_pct: float,
        min_effective_samples: float,
        min_distinct_dates: int,
        max_neighbours: int,
        min_probability: float,
        min_lower_bound: float,
        min_expected_net_return_pct: float,
        max_probability_loss_5pct: float,
        recency_half_life_days: float,
        exclude_same_symbol: bool,
    ) -> None:
        self.model_version = model_version
        self.current_trade_date = current_trade_date
        self.target_net_pct = target_net_pct
        self.cost_buffer_pct = cost_buffer_pct
        self.gross_target_pct = target_net_pct + cost_buffer_pct
        self.min_effective_samples = min_effective_samples
        self.min_distinct_dates = min_distinct_dates
        self.max_neighbours = max_neighbours
        self.min_probability = min_probability
        self.min_lower_bound = min_lower_bound
        self.min_expected_net_return_pct = min_expected_net_return_pct
        self.max_probability_loss_5pct = max_probability_loss_5pct
        self.recency_half_life_days = max(1.0, recency_half_life_days)
        self.exclude_same_symbol = exclude_same_symbol
        self.examples = self._examples(rows)
        self.examples_by_scan_type = {
            scan_type: [example for example in self.examples if example.scan_type == scan_type]
            for scan_type in ("preopen", "midday")
        }
        self.scales_by_scan_type = {
            scan_type: self._robust_scale(examples)
            for scan_type, examples in self.examples_by_scan_type.items()
        }

    def _examples(self, rows: list[dict[str, Any]]) -> list[_TrainingExample]:
        out: list[_TrainingExample] = []
        cutoff_date = self.current_trade_date.date()
        for row in rows:
            if str(row.get("status") or "") != "completed":
                continue
            try:
                d = datetime.fromisoformat(str(row.get("trade_date")))
            except ValueError:
                continue
            if d.date() >= cutoff_date:
                continue
            scan_type = str(row.get("scan_type") or "")
            if scan_type not in {"preopen", "midday"}:
                continue
            eligible = row.get("eligible_for_model")
            if eligible is False:
                continue
            success = row.get("success_net_target")
            net_return = _number(row.get("net_return_pct"))
            loss_5 = row.get("loss_5pct")

            # V1.x summaries cannot establish target-vs-stop ordering and
            # pre-open rows used the wrong entry basis. Only clean v2 outcomes
            # are eligible for probability calibration.
            if success is None or net_return is None:
                continue
            features = alert_feature_vector(row)
            if len(features) < 3:
                continue
            out.append(
                _TrainingExample(
                    trade_date=d,
                    symbol=str(row.get("symbol") or ""),
                    scan_type=scan_type,
                    features=features,
                    success=1.0 if bool(success) else 0.0,
                    net_return_pct=float(net_return),
                    loss_5pct=1.0 if bool(loss_5) else 0.0,
                )
            )
        return out

    @staticmethod
    def _robust_scale(examples: list[_TrainingExample]) -> dict[str, tuple[float, float]]:
        keys = sorted({key for example in examples for key in example.features})
        scales: dict[str, tuple[float, float]] = {}
        for key in keys:
            values = [e.features[key] for e in examples if key in e.features]
            if not values:
                continue
            med = statistics.median(values)
            deviations = [abs(value - med) for value in values]
            mad = statistics.median(deviations) if deviations else 0.0
            scale = max(1e-9, 1.4826 * mad)
            if scale <= 1e-8 and len(values) > 1:
                scale = max(1e-9, statistics.pstdev(values))
            scales[key] = (med, scale)
        return scales

    def predict(
        self,
        row: dict[str, Any],
        *,
        quality_reasons: list[str] | None = None,
        force_research_only: bool = False,
    ) -> ProbabilityPrediction:
        scan_type = str(row.get("scan_type") or "")
        symbol = str(row.get("symbol") or "")
        features = alert_feature_vector(row)
        pool = self.examples_by_scan_type.get(scan_type, [])
        if self.exclude_same_symbol:
            pool = [e for e in pool if e.symbol != symbol]
        reasons = list(quality_reasons or [])
        if len(features) < 3:
            reasons.append("insufficient_candidate_features")
        if not pool:
            reasons.append("no_prior_calibration_examples")
        if len(features) < 3 or not pool:
            return ProbabilityPrediction(
                probability=None,
                lower_bound=None,
                expected_net_return_pct=None,
                probability_loss_5pct=None,
                effective_sample_size=0.0,
                raw_neighbour_count=0,
                distinct_dates=0,
                confidence_grade="unavailable",
                decision="research",
                reasons=sorted(set(reasons)),
                model_version=self.model_version,
            )

        scales = self.scales_by_scan_type.get(scan_type, {})
        ranked: list[tuple[float, _TrainingExample, int]] = []
        for example in pool:
            shared = [key for key in features if key in example.features and key in scales]
            if len(shared) < 3:
                continue
            squared = 0.0
            for key in shared:
                _, scale = scales[key]
                squared += ((features[key] - example.features[key]) / scale) ** 2
            distance = math.sqrt(squared / len(shared))
            ranked.append((distance, example, len(shared)))
        ranked.sort(key=lambda item: item[0])
        neighbours = ranked[: max(1, self.max_neighbours)]
        if not neighbours:
            reasons.append("no_comparable_historical_examples")
            return ProbabilityPrediction(
                None, None, None, None, 0.0, 0, 0, "unavailable", "research",
                sorted(set(reasons)), self.model_version,
            )

        weights: list[float] = []
        for distance, example, _ in neighbours:
            age_days = max(0, (self.current_trade_date.date() - example.trade_date.date()).days)
            recency = 0.5 ** (age_days / self.recency_half_life_days)
            similarity = math.exp(-0.5 * min(distance, 8.0) ** 2)
            weights.append(max(1e-6, similarity * recency))
        total_weight = sum(weights)
        effective_n = total_weight * total_weight / sum(weight * weight for weight in weights)
        successes = sum(weight * example.success for weight, (_, example, _) in zip(weights, neighbours))
        weighted_net = sum(weight * example.net_return_pct for weight, (_, example, _) in zip(weights, neighbours)) / total_weight
        weighted_loss = sum(weight * example.loss_5pct for weight, (_, example, _) in zip(weights, neighbours)) / total_weight
        global_rate = statistics.fmean(example.success for example in pool)
        prior_strength = 6.0
        probability = (successes + prior_strength * global_rate) / (total_weight + prior_strength)
        lower = wilson_lower_bound(probability, effective_n)
        distinct_dates = len({example.trade_date.date() for _, example, _ in neighbours})

        if effective_n >= 50 and distinct_dates >= 15:
            confidence = "high"
        elif effective_n >= self.min_effective_samples and distinct_dates >= self.min_distinct_dates:
            confidence = "medium"
        else:
            confidence = "low"
            reasons.append("insufficient_calibration_depth")
        if probability < self.min_probability:
            reasons.append("probability_below_gate")
        if lower < self.min_lower_bound:
            reasons.append("lower_confidence_bound_below_gate")
        if weighted_net < self.min_expected_net_return_pct:
            reasons.append("expected_net_return_below_gate")
        if weighted_loss > self.max_probability_loss_5pct:
            reasons.append("downside_probability_above_gate")
        if force_research_only:
            reasons.append("historical_calibration_job")

        pass_model = (
            effective_n >= self.min_effective_samples
            and distinct_dates >= self.min_distinct_dates
            and probability >= self.min_probability
            and lower >= self.min_lower_bound
            and weighted_net >= self.min_expected_net_return_pct
            and weighted_loss <= self.max_probability_loss_5pct
            and not quality_reasons
            and not force_research_only
        )
        return ProbabilityPrediction(
            probability=probability,
            lower_bound=lower,
            expected_net_return_pct=weighted_net,
            probability_loss_5pct=weighted_loss,
            effective_sample_size=effective_n,
            raw_neighbour_count=len(neighbours),
            distinct_dates=distinct_dates,
            confidence_grade=confidence,
            decision="trade" if pass_model else ("watch" if not force_research_only else "calibration"),
            reasons=sorted(set(reasons)),
            model_version=self.model_version,
        )


def calculate_net_target_outcome(
    *,
    scan_type: str,
    signal_at: datetime,
    signal_price: float | None,
    market_open_at: datetime,
    target_net_pct: float,
    cost_buffer_pct: float,
    bars: list[dict[str, Any]],
    stop_loss_pct: float = 5.0,
) -> dict[str, Any]:
    """Execution-aware-enough post review for a fixed target/close strategy.

    Midday entry uses the recorded cutoff price. Pre-open entry uses the first
    regular-session bar open, because the 14:00 alert is a planning signal and a
    purchase cannot occur in the regular session until the market opens.
    A conservative cost buffer is deducted from every exit. Success requires
    the gross target to be reached before a fixed stop or market close. When a
    one-minute bar contains both target and stop, the stop is assumed first.
    """
    cutoff = parse_ts(signal_at)
    open_at = parse_ts(market_open_at)
    cleaned: list[tuple[datetime, float, float, float, float, int]] = []
    for row in bars:
        ts = parse_ts(row.get("t") or row.get("timestamp"))
        open_price = float(row.get("o") if row.get("o") is not None else row.get("open") or 0)
        high = float(row.get("h") if row.get("h") is not None else row.get("high") or 0)
        low = float(row.get("l") if row.get("l") is not None else row.get("low") or 0)
        close = float(row.get("c") if row.get("c") is not None else row.get("close") or 0)
        volume = int(row.get("v") if row.get("v") is not None else row.get("volume") or 0)
        if high > 0 and low > 0 and close > 0:
            cleaned.append((ts, open_price or close, high, low, close, volume))
    cleaned.sort(key=lambda item: item[0])
    if scan_type == "preopen":
        eligible = [row for row in cleaned if row[0] >= open_at]
        if not eligible:
            raise ValueError("No regular-session bars were available after the pre-open alert")
        basis = eligible[0][1]
        entry_at = eligible[0][0]
        basis_source = "first_regular_session_bar_open_proxy"
        path = eligible
    else:
        eligible = [row for row in cleaned if row[0] >= cutoff]
        if not eligible:
            raise ValueError("No post-signal bars were available")
        basis = float(signal_price or 0)
        basis_source = "alert_price"
        if basis <= 0:
            basis = eligible[0][1]
            basis_source = "first_post_signal_bar_open_proxy"
        entry_at = cutoff
        path = eligible
    if basis <= 0:
        raise ValueError("No valid entry-price basis was available")

    gross_target_pct = target_net_pct + cost_buffer_pct
    target_price = basis * (1.0 + gross_target_pct / 100.0)
    stop_loss_pct = abs(float(stop_loss_pct))
    stop_price = basis * (1.0 - stop_loss_pct / 100.0)

    first_target = None
    first_stop = None
    exit_index = len(path) - 1
    for index, row in enumerate(path):
        target_touched = row[2] >= target_price
        stop_touched = row[3] <= stop_price
        # Minute bars do not reveal intrabar ordering. The conservative rule is
        # to assume the stop occurred first whenever both levels appear.
        if stop_touched:
            first_stop = row
            exit_index = index
            break
        if target_touched:
            first_target = row
            exit_index = index
            break

    observed_path = path[: exit_index + 1]
    highest = max(row[2] for row in observed_path)
    lowest = min(row[3] for row in observed_path)
    final_close = path[-1][4]
    close_return = (final_close / basis - 1.0) * 100.0
    if first_target:
        gross_return = gross_target_pct
        net_return = target_net_pct
        exit_price = target_price
        exit_at = first_target[0]
        exit_reason = "net_target_limit_assumed_filled"
    elif first_stop:
        gross_return = -stop_loss_pct
        net_return = -stop_loss_pct - cost_buffer_pct
        exit_price = stop_price
        exit_at = first_stop[0]
        exit_reason = "stop_loss_assumed_filled"
    else:
        gross_return = close_return
        net_return = close_return - cost_buffer_pct
        exit_price = final_close
        exit_at = path[-1][0]
        exit_reason = "market_close_proxy"
    max_gain = (highest / basis - 1.0) * 100.0
    max_drawdown = (lowest / basis - 1.0) * 100.0
    return {
        "signal_price_basis": basis,
        "signal_price_basis_source": basis_source,
        "entry_at": entry_at.isoformat(),
        "entry_price": basis,
        "entry_source": basis_source,
        "target_net_pct": target_net_pct,
        "cost_buffer_pct": cost_buffer_pct,
        "gross_target_pct": gross_target_pct,
        "gross_target_price": target_price,
        "stop_loss_pct": stop_loss_pct,
        "stop_price": stop_price,
        "target_hit": bool(first_target),
        "first_target_hit_at": first_target[0].isoformat() if first_target else None,
        "stop_hit": bool(first_stop),
        "first_stop_hit_at": first_stop[0].isoformat() if first_stop else None,
        "simulated_exit_at": exit_at.isoformat(),
        "simulated_exit_price": exit_price,
        "simulated_exit_reason": exit_reason,
        "gross_return_pct": gross_return,
        "net_return_pct": net_return,
        "success_net_target": bool(first_target),
        "loss_5pct": bool(first_stop) if abs(stop_loss_pct - 5.0) < 1e-9 else max_drawdown <= -5.0,
        "eligible_for_model": True,
        "model_exclusion_reason": None,
        "max_gain_pct": max_gain,
        "max_drawdown_pct": max_drawdown,
        "return_to_close_pct": close_return,
        "close_price": final_close,
        "post_signal_high": highest,
        "post_signal_low": lowest,
        "post_signal_volume": sum(row[5] for row in path),
        "bar_count": len(path),
        "first_bar_at": path[0][0].isoformat(),
        "last_bar_at": path[-1][0].isoformat(),
    }
