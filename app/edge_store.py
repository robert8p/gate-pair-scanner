from __future__ import annotations

import os
import sqlite3
import time
import threading
from dataclasses import dataclass
from typing import Optional, Tuple, Dict, Any, List

@dataclass(frozen=True)
class BucketStats:
    bucket: str
    total: int
    wins2: int
    wins5: int

    def prob2(self) -> float:
        # Laplace smoothing
        return (self.wins2 + 1) / (self.total + 2)

    def prob5(self) -> float:
        return (self.wins5 + 1) / (self.total + 2)

class EdgeStore:
    """
    SQLite-backed store for empirical Edge% (probability that a setup goes up over a fixed horizon).
    Designed to be safe on Render:
      - If you mount a persistent disk and point EDGE_DB_PATH at it, stats persist across deploys.
      - If not, it still works but resets when the container is rebuilt.
    """
    def __init__(self, db_path: str):
        self.db_path = db_path
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        # One connection, guarded by a lock, usable across threads.
        self._conn = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._lock = threading.Lock()
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts_start INTEGER NOT NULL,
                pair TEXT NOT NULL,
                bucket TEXT NOT NULL,
                start_price REAL NOT NULL,
                ts_due INTEGER NOT NULL,
                evaluated INTEGER NOT NULL DEFAULT 0,
                end_price REAL,
                ret REAL,
                win2 INTEGER,
                win5 INTEGER
            );

            CREATE INDEX IF NOT EXISTS idx_events_due
            ON events(evaluated, ts_due);

            CREATE TABLE IF NOT EXISTS bucket_stats (
                bucket TEXT PRIMARY KEY,
                total INTEGER NOT NULL DEFAULT 0,
                wins2 INTEGER NOT NULL DEFAULT 0,
                wins5 INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL DEFAULT 0
            );
            """)

    # --- Stats ---
    def get_bucket_stats(self, bucket: str) -> BucketStats:
        with self._lock:
            cur = self._conn.execute(
                "SELECT bucket, total, wins2, wins5 FROM bucket_stats WHERE bucket=?",
                (bucket,),
            )
            row = cur.fetchone()
        if not row:
            return BucketStats(bucket=bucket, total=0, wins2=0, wins5=0)
        return BucketStats(bucket=row[0], total=int(row[1]), wins2=int(row[2]), wins5=int(row[3]))

    def upsert_bucket_increment(self, bucket: str, win2: int, win5: int) -> None:
        now = int(time.time())
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO bucket_stats(bucket, total, wins2, wins5, updated_at)
                VALUES (?, 1, ?, ?, ?)
                ON CONFLICT(bucket) DO UPDATE SET
                    total = total + 1,
                    wins2 = wins2 + excluded.wins2,
                    wins5 = wins5 + excluded.wins5,
                    updated_at = excluded.updated_at
                """,
                (bucket, int(win2), int(win5), now),
            )

    # --- Events ---
    def record_events(self, rows: List[Tuple[int, str, str, float, int]]) -> None:
        """
        rows: [(ts_start, pair, bucket, start_price, ts_due), ...]
        """
        if not rows:
            return
        with self._lock:
            self._conn.executemany(
                "INSERT INTO events(ts_start, pair, bucket, start_price, ts_due) VALUES(?,?,?,?,?)",
                rows,
            )

    def fetch_due_events(self, now_ts: int, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            cur = self._conn.execute(
                """
                SELECT id, pair, bucket, start_price, ts_due
                FROM events
                WHERE evaluated=0 AND ts_due <= ?
                ORDER BY ts_due ASC
                LIMIT ?
                """,
                (int(now_ts), int(limit)),
            )
            rows = cur.fetchall()
        out = []
        for r in rows:
            out.append({"id": int(r[0]), "pair": r[1], "bucket": r[2], "start_price": float(r[3]), "ts_due": int(r[4])})
        return out

    def mark_event_evaluated(self, event_id: int, end_price: float, ret: float, win2: int, win5: int) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE events
                SET evaluated=1, end_price=?, ret=?, win2=?, win5=?
                WHERE id=?
                """,
                (float(end_price), float(ret), int(win2), int(win5), int(event_id)),
            )
