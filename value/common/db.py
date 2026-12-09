"""MySQL 접속 공통 모듈 (배치와 화면이 같이 사용)"""
from contextlib import contextmanager

import pandas as pd
import pymysql

from .config import BASE_DIR, load_db_config


def connect(db_config: dict | None = None) -> pymysql.connections.Connection:
    cfg = db_config or load_db_config()
    return pymysql.connect(
        host=cfg["host"],
        port=cfg["port"],
        user=cfg["user"],
        password=cfg["password"],
        database=cfg["database"],
        charset=cfg.get("charset", "utf8mb4"),
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
    )


@contextmanager
def connection(db_config: dict | None = None):
    conn = connect(db_config)
    try:
        yield conn
    finally:
        conn.close()


def ensure_schema(conn) -> None:
    """sql/schema.sql 의 CREATE TABLE IF NOT EXISTS 문을 실행"""
    sql = (BASE_DIR / "sql" / "schema.sql").read_text(encoding="utf-8")
    lines = [ln for ln in sql.splitlines() if not ln.strip().startswith("--")]
    with conn.cursor() as cur:
        for stmt in "\n".join(lines).split(";"):
            if stmt.strip():
                cur.execute(stmt)
    conn.commit()


def read_df(sql: str, params=None, db_config: dict | None = None) -> pd.DataFrame:
    with connection(db_config) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
    return pd.DataFrame(rows)


def upsert(conn, table: str, rows: list[dict], key_cols: list[str]) -> int:
    """INSERT ... ON DUPLICATE KEY UPDATE (rows 의 키는 모두 같아야 함)"""
    if not rows:
        return 0
    cols = list(rows[0].keys())
    updates = ", ".join(f"{c}=VALUES({c})" for c in cols if c not in key_cols)
    sql = (
        f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) "
        f"ON DUPLICATE KEY UPDATE {updates}"
    )
    with conn.cursor() as cur:
        cur.executemany(sql, [tuple(r.get(c) for c in cols) for r in rows])
    return len(rows)
