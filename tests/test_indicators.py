from app.indicators import parse_gate_candles, rsi, vwap

def test_parse_gate_candles_list_format():
    raw = [
        [100, "10", "2", "3", "1", "2.5"],
        [200, "5", "2.2", "2.4", "2.0", "2.1"],
    ]
    candles = parse_gate_candles(raw)
    assert len(candles) == 2
    assert candles[0].t == 100
    assert abs(candles[0].c - 2.0) < 1e-9

def test_rsi_basic():
    closes = [1,2,3,4,5,6,7,8,9,10,9,8,7,6,5,4,3,2,1]
    val = rsi(closes, 14)
    assert val is not None
    assert 0 <= val <= 100

def test_vwap_basic():
    raw = [[100, "10", "2", "3", "1", "2.5"], [200, "10", "4", "5", "3", "3.5"]]
    candles = parse_gate_candles(raw)
    vw = vwap(candles)
    assert vw is not None
