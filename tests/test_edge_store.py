import os
import tempfile
from app.edge_store import EdgeStore

def test_edge_store_basic_roundtrip():
    with tempfile.TemporaryDirectory() as d:
        db_path = os.path.join(d, "scanner.db")
        s = EdgeStore(db_path)
        bucket = "RISK_ON|D9|LA"
        # Empty stats
        st = s.get_bucket_stats(bucket)
        assert st.total == 0
        assert 0 < st.prob2() < 1
        # Record two events
        s.record_events([
            (1700000000, "BTC_USDT", bucket, 100.0, 1700000000 + 240*60),
            (1700000001, "ETH_USDT", bucket, 200.0, 1700000001 + 240*60),
        ])
        # Increment stats
        s.upsert_bucket_increment(bucket, 1, 0)
        s.upsert_bucket_increment(bucket, 0, 0)
        st2 = s.get_bucket_stats(bucket)
        assert st2.total == 2
        assert st2.wins2 == 1
        assert st2.wins5 == 0
        # Smoothing should produce sensible values
        p2 = st2.prob2()
        p5 = st2.prob5()
        assert 0 < p2 < 1
        assert 0 < p5 < 1
        s.close()
