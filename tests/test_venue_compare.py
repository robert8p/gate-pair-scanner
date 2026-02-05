from app.venue_compare import spread_bps, canonical_asset, split_gate_pair, VenueComparator

def test_spread_bps_basic():
    assert round(spread_bps(99, 101), 2) == round((2/100)*10000, 2)

def test_canonical_asset():
    assert canonical_asset("XBT") == "BTC"
    assert canonical_asset("btc") == "BTC"
    assert canonical_asset("XDG") == "DOGE"

def test_split_gate_pair():
    assert split_gate_pair("ETH_USDT") == ("ETH","USDT")
