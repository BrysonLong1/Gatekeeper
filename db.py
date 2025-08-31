# db.py
from __future__ import annotations
import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from config import DATABASE_URL

# A global pool you can import anywhere
pool = ConnectionPool(
    conninfo=DATABASE_URL,
    kwargs={"row_factory": dict_row},   # rows as dicts
    max_size=10,                        # tune as needed
    num_workers=3,
    timeout=10
)

def get_conn():
    """
    Context-managed connection from the pool.
    Usage:
      with get_conn() as conn, conn.cursor() as cur:
          cur.execute("SELECT 1")
    """
    return pool.connection()