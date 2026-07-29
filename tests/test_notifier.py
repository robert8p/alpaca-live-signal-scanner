from app.notifier import format_signal_digest


def test_digest_says_no_orders():
    text = format_signal_digest(
        signal_name="17:00 frozen return signal",
        trade_date="2026-07-01",
        cutoff_local="17:00 BST",
        rows=[{"symbol": "ABC", "signal_value": 15.0, "price": 2.5}],
        total_matches=1,
        dashboard_url="https://example.com",
    )
    assert "ABC" in text
    assert "No order was placed" in text


def test_empty_digest():
    text = format_signal_digest(
        signal_name="Pre-open frozen signal",
        trade_date="2026-07-01",
        cutoff_local="14:00 BST",
        rows=[],
        total_matches=0,
        dashboard_url="",
    )
    assert "No stocks matched" in text
