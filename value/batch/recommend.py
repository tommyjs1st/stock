"""버핏식 추천 일단위 배치 (수집 배치 batch.collect 다음에 실행)

DB 의 최근 일별 지표(vi_stock_daily) + 최근 5년 재무(vi_fin_annual) 로
기준별 통과 여부·점수·내재가치·안전마진을 계산해 vi_recommend_score 에 저장합니다.
규칙은 common/buffett.py 에 있습니다.

사용법 (value 폴더에서):
  .venv/bin/python -m batch.recommend
  .venv/bin/python -m batch.recommend --dry-run     # 저장하지 않고 결과 상위만 출력
  .venv/bin/python -m batch.recommend --region us   # 미국(S&P 1500): vi_us_ 테이블 → vi_us_recommend_score
"""
import argparse
import logging
import sys
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from common.buffett import CRITERIA_LABELS, compute_metrics, evaluate
from common.config import BASE_DIR, LOG_DIR
from common.db import connect, ensure_schema, read_df, upsert
from common.queries import fin_annual
from common.region import KR, Region, ensure_us_schema, get as get_region

BATCH_NAME = "value_recommend"
log = logging.getLogger("value.recommend")

SAVE_COLS = [
    "stock_code", "base_date", "close_price", "per", "pbr", "per_pbr",
    "fin_years", "fin_last_year", "roe_avg", "roe_min", "debt_ratio", "fcf_plus_years", "fcf_years",
    "op_margin_avg", "op_margin_min", "eps_cagr", "eps_up_ratio", "revenue_cagr", "fcf_cagr",
    "oe_avg3", "oe_last", "recent_decline", "owner_earnings", "net_cash", "growth_rate",
    "intrinsic_value", "intrinsic_value_cons", "margin_of_safety", "margin_of_safety_base", "value_trap_warn", "is_fx",
    *CRITERIA_LABELS, "pass_count", "quality_score", "value_score", "total_score",
    "is_recommended", "excluded_reason",
]
ROUND2 = ["per", "pbr", "per_pbr", "roe_avg", "roe_min", "debt_ratio", "op_margin_avg", "op_margin_min",
          "eps_cagr", "revenue_cagr", "fcf_cagr", "growth_rate", "margin_of_safety", "margin_of_safety_base", "quality_score", "value_score",
          "total_score"]


def setup_logging(suffix: str = "") -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    log.setLevel(logging.INFO)
    log.handlers.clear()
    for handler in (logging.FileHandler(LOG_DIR / f"recommend{suffix}_{date.today():%Y%m%d}.log", encoding="utf-8"),
                    logging.StreamHandler(sys.stdout)):
        handler.setFormatter(fmt)
        log.addHandler(handler)


def ensure_recommend_schema(conn) -> None:
    """sql/recommend_schema.sql (vi_recommend_score) 실행 — 공통 schema.sql 과 분리해 관리"""
    sql = (BASE_DIR / "sql" / "recommend_schema.sql").read_text(encoding="utf-8")
    lines = [ln for ln in sql.splitlines() if not ln.strip().startswith("--")]
    with conn.cursor() as cur:
        for stmt in "\n".join(lines).split(";"):
            if stmt.strip():
                cur.execute(stmt)
        # 이미 만들어진 테이블에 나중에 추가된 컬럼 보강
        cur.execute("SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'vi_recommend_score'")
        have = {r["COLUMN_NAME"] for r in cur.fetchall()}
        for col, ddl in ADDED_COLUMNS:
            if col not in have:
                cur.execute(f"ALTER TABLE vi_recommend_score ADD COLUMN {col} {ddl}")
    conn.commit()


# 2026-12-09 내재가치 보수화로 추가된 컬럼 (recommend_schema.sql 에도 같은 정의가 있음)
ADDED_COLUMNS = [
    ("fcf_cagr", "DECIMAL(10,2) NULL COMMENT 'FCF 연평균 성장률(%)' AFTER revenue_cagr"),
    ("oe_avg3", "BIGINT NULL COMMENT '최근 3년 평균 FCF(원)' AFTER fcf_cagr"),
    ("oe_last", "BIGINT NULL COMMENT '최근 1년 FCF(원)' AFTER oe_avg3"),
    ("recent_decline", "TINYINT(1) NOT NULL DEFAULT 0 COMMENT '최근 1년 EPS 감소' AFTER oe_last"),
    ("net_cash", "BIGINT NULL COMMENT '순현금(원) = 현금성+단기금융 - 차입금·사채·리스' AFTER owner_earnings"),
    ("intrinsic_value_cons", "BIGINT NULL COMMENT '주당 내재가치 보수(성장 0%)' AFTER intrinsic_value"),
    ("margin_of_safety_base", "DECIMAL(10,2) NULL COMMENT '안전마진 기본(%)' AFTER margin_of_safety"),
    ("value_trap_warn", "TINYINT(1) NOT NULL DEFAULT 0 COMMENT '기본 내재가치가 주가 3배 초과' AFTER margin_of_safety_base"),
    ("is_fx", "TINYINT(1) NOT NULL DEFAULT 0 COMMENT '최근 연도 외화 재무제표(평가 제외)' AFTER value_trap_warn"),
]


def load_daily(days_back: int = 14, region: Region | str = KR) -> pd.DataFrame:
    """종목별 가장 최근 일별 지표 (상장주식수 포함)"""
    r = get_region(region)
    since = date.today() - timedelta(days=days_back)
    return read_df(
        f"""
        SELECT m.stock_code, m.stock_name, m.market, m.is_financial,
               d.base_date, d.close_price, d.market_cap, d.listed_shares, d.per, d.pbr
        FROM {r.master} m
        JOIN {r.daily} d ON d.stock_code = m.stock_code
        JOIN (SELECT stock_code, MAX(base_date) AS bd FROM {r.daily}
              WHERE base_date >= %s GROUP BY stock_code) x
          ON x.stock_code = d.stock_code AND x.bd = d.base_date
        WHERE m.is_active = 1
        """,
        (since,),
    )


def to_rows(df: pd.DataFrame, price_digits: int = 0) -> list[dict]:
    out = df[SAVE_COLS].copy()
    for c in ROUND2:
        out[c] = pd.to_numeric(out[c], errors="coerce").round(2)
    out["eps_up_ratio"] = pd.to_numeric(out["eps_up_ratio"], errors="coerce").round(3)
    for c in ("oe_avg3", "oe_last", "owner_earnings", "net_cash"):
        out[c] = pd.to_numeric(out[c], errors="coerce").round(0)
    for c in ("close_price", "intrinsic_value", "intrinsic_value_cons"):  # 미국은 센트까지
        out[c] = pd.to_numeric(out[c], errors="coerce").round(price_digits)
    for c in [*CRITERIA_LABELS, "is_recommended", "recent_decline", "value_trap_warn", "is_fx"]:
        out[c] = out[c].astype(int)
    out = out.replace([np.inf, -np.inf], np.nan).astype(object).where(out.notna(), None)
    rows = out.to_dict("records")
    for r in rows:  # numpy 숫자 → 파이썬 숫자 (PyMySQL 호환)
        for k, v in r.items():
            if isinstance(v, np.generic):
                r[k] = v.item()
    return rows


def _refresh_home() -> None:
    """첫 화면 배치 이력(진행 중/완료) 갱신. 실패해도 배치는 계속"""
    try:
        from web_build.index import refresh as refresh_home
        refresh_home()
    except Exception as e:  # noqa: BLE001
        log.warning(f"첫 화면 갱신 실패: {e}")


def main() -> int:
    parser = argparse.ArgumentParser(description="버핏식 추천 배치")
    parser.add_argument("--dry-run", action="store_true", help="저장하지 않고 상위 결과만 출력")
    parser.add_argument("--region", default="kr", choices=["kr", "us"], help="kr: 국내(기본), us: 미국 S&P 1500")
    args = parser.parse_args()
    region = get_region(args.region)
    us = region.key == "us"
    setup_logging(region.suffix)
    batch_name = BATCH_NAME + region.suffix

    daily = load_daily(region=region)
    if daily.empty:
        log.warning(f"최근 일별 지표가 없습니다. 수집 배치({'batch.collect_us' if us else 'batch.collect'})를 먼저 실행해 주세요.")
        return 1
    fin = fin_annual(5, region=region)
    if us and "currency" in fin:
        fin["currency"] = None  # 미국 재무는 모두 달러: buffett.py 의 외화(KRW 아님) 제외 규칙에 걸리지 않게
    result = evaluate(compute_metrics(daily, fin), region.criteria or None)
    rec = result[result["is_recommended"]]
    log.info(f"평가 {len(result)}개, 모든 기준 통과 {len(rec)}개")

    if args.dry_run:
        top = result.sort_values("total_score", ascending=False).head(20)
        print(top[["stock_code", "stock_name", "total_score", "pass_count", "margin_of_safety"]].to_string())
        return 0

    conn = connect()
    if us:
        ensure_us_schema(conn)
    else:
        ensure_schema(conn)
        ensure_recommend_schema(conn)
    with conn.cursor() as cur:
        cur.execute("INSERT INTO vi_batch_log (batch_name, started_at, status) VALUES (%s, %s, 'running')",
                    (batch_name, datetime.now()))
        batch_id = cur.lastrowid
    conn.commit()
    _refresh_home()

    status, message = "failed", ""
    try:
        rows = to_rows(result, region.price_digits)
        for i in range(0, len(rows), 500):
            upsert(conn, region.score, rows[i:i + 500], ["stock_code", "base_date"])
        conn.commit()
        status, message = "done", f"평가 {len(rows)}개, 추천 {len(rec)}개"
    except Exception as e:
        conn.rollback()
        message = f"{type(e).__name__}: {e}"
        log.exception("추천 배치 실패")
    finally:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE vi_batch_log SET finished_at=%s, status=%s, total_cnt=%s, success_cnt=%s, fail_cnt=%s, "
                "message=%s WHERE id=%s",
                (datetime.now(), status, len(result), len(rec), 0, message[:2000], batch_id))
        conn.commit()
        conn.close()
    _refresh_home()
    log.info(f"추천 배치({region.label}) 종료: {status} {message}")
    return 0 if status == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
