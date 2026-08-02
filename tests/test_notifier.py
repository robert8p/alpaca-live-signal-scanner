from app.notifier import format_signal_digest


def test_digest_says_no_orders_and_no_cap():
    text = format_signal_digest(
        signal_name="17:00 continuation candidate",
        trade_date="2026-07-01",
        cutoff_local="17:00 BST",
        rows=[{
            "symbol": "ABC", "signal_value": 15.0, "price": 2.5,
            "probability": 0.72, "lower_bound": 0.60,
            "expected_net_return_pct": 1.8, "confidence_grade": "high",
        }],
        total_matches=1,
        dashboard_url="https://example.com",
    )
    assert "ABC" in text
    assert "P(+3% net) 72.0%" in text
    assert "No order was placed" in text
    assert "no daily stock-count cap" in text


def test_empty_digest_is_explicit():
    text = format_signal_digest(
        signal_name="14:00 pre-open candidate",
        trade_date="2026-07-01",
        cutoff_local="14:00 BST",
        rows=[],
        total_matches=0,
        dashboard_url="",
    )
    assert "No trade-grade stocks" in text
