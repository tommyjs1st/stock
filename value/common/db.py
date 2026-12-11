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
    for table, columns in ADDED_COLUMNS.items():
        add_missing_columns(conn, table, columns)


def run_schema_file(conn, filename: str) -> None:
    """sql/ 아래 SQL 파일의 CREATE TABLE IF NOT EXISTS 문 실행 (예: us_schema.sql)"""
    sql = (BASE_DIR / "sql" / filename).read_text(encoding="utf-8")
    lines = [ln for ln in sql.splitlines() if not ln.strip().startswith("--")]
    with conn.cursor() as cur:
        for stmt in "\n".join(lines).split(";"):
            if stmt.strip():
                cur.execute(stmt)
    conn.commit()


# 나중에 추가한 컬럼 (이미 있는 테이블에 ALTER 로 붙임. schema.sql 의 CREATE 문에도 같이 적어 둠)
ADDED_COLUMNS = {
    "vi_stock_master": [
        ("induty_code", "VARCHAR(10) NULL COMMENT 'DART 업종코드(표준산업분류, 금융 업종만)'"),
    ],
    "vi_fin_annual": [
        ("cash_equiv", "BIGINT NULL COMMENT '현금및현금성자산(원, 기말, DART)'"),
        ("short_fin_assets", "BIGINT NULL COMMENT '단기금융상품/단기금융자산(원)'"),
        ("short_borrowings", "BIGINT NULL COMMENT '단기차입금(원)'"),
        ("current_ltd", "BIGINT NULL COMMENT '유동성장기부채 + 유동성사채(원)'"),
        ("long_borrowings", "BIGINT NULL COMMENT '장기차입금(원)'"),
        ("bonds", "BIGINT NULL COMMENT '사채(원)'"),
        ("lease_liab", "BIGINT NULL COMMENT '리스부채 유동+비유동(원)'"),
        ("currency", "CHAR(3) NULL COMMENT 'DART 재무제표 통화(KRW 외에는 외화 재무)'"),
        ("share_factor", "DECIMAL(12,6) NULL COMMENT '현재 상장주식수 / 그 해 주식수(분할·병합·무상증자 비율, 아니면 1)'"),
        ("eps_adj", "DECIMAL(16,2) NULL COMMENT '현재 주식수 기준 EPS = eps / share_factor'"),
        ("bps_adj", "DECIMAL(16,2) NULL COMMENT '현재 주식수 기준 BPS'"),
        ("dps_adj", "DECIMAL(16,2) NULL COMMENT '현재 주식수 기준 주당배당금'"),
    ],
}


def add_missing_columns(conn, table: str, columns: list[tuple[str, str]]) -> None:
    with conn.cursor() as cur:
        cur.execute("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s",
                    (table,))
        have = {r["COLUMN_NAME"].lower() for r in cur.fetchall()}
        for name, ddl in columns:
            if name not in have:
                cur.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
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
