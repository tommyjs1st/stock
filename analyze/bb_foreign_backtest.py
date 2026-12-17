"""
기존 절대조건(외국인 연속 순매수) x 스퀴즈 검증 (DB 읽기 전용, 기존 프로그램과 별개)

가격조건 = 종가가 20일선보다 1% 이상 아래 + 볼린저 하단선 위 + 거래량 1,000주 이상 + 40만원 이하
비교 그룹 (장 마감 후 판단, 다음 거래일 시가 매수)
  1. 가격조건 + 외국인 연속매수 + 최근 10일 내 스퀴즈 있음
  2. 가격조건 + 외국인 연속매수 + 최근 10일 내 스퀴즈 없음
  3. 가격조건 + 외국인 연속매수 (= 현재 절대조건, 1+2)
  4. 가격조건은 같지만 외국인 연속매수 아님 (대조군)

같은 폴더의 bb_squeeze_backtest.py를 함께 사용합니다.
실행: python bb_foreign_backtest.py
결과: logs/bb_foreign/ (report.txt, summary.csv, trades.csv)
"""
import argparse
import os

import numpy as np
import pandas as pd
import yaml

import bb_squeeze_backtest as base

OUT_DIR = os.path.join(base.BASE_DIR, "logs", "bb_foreign")
HORIZONS = base.HORIZONS
GROUPS = {"g1": "1 외국인+스퀴즈O", "g2": "2 외국인+스퀴즈X",
          "g3": "3 외국인 전체(현행)", "g4": "4 외국인 조건 없음"}


def load_data():
    import pymysql
    with open(os.path.join(base.BASE_DIR, "config.yaml"), encoding="utf-8") as f:
        c = yaml.safe_load(f)["database"]
    conn = pymysql.connect(host=c.get("host", "localhost"), port=c.get("port", 3306),
                           user=c["user"], password=c["password"], database=c["database"],
                           charset=c.get("charset", "utf8mb4"))
    try:
        with conn.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
            cur.execute("""SELECT stock_code, trade_date, open_price, high_price, low_price,
                                  close_price, volume, foreign_net_qty
                           FROM daily_stock_prices
                           WHERE open_price > 0 AND high_price > 0 AND low_price > 0
                             AND close_price > 0 AND volume > 0""")
            rows = cur.fetchall()
    finally:
        conn.close()
    df = pd.DataFrame(rows, columns=["code", "date", "open", "high", "low", "close", "volume", "frgn"])
    df["date"] = pd.to_datetime(df["date"])
    df["frgn"] = pd.to_numeric(df["frgn"], errors="coerce")
    return df


def add_groups(g, valid_dates):
    g = base.per_stock(g)
    c = g.close.astype(float)
    ma = c.rolling(20).mean()
    lower = ma - 2 * c.rolling(20).std()          # 기존 코드와 동일 (표본표준편차)
    price_ok = (((ma - c) / ma >= 0.01) & (c >= lower)
                & (g.volume >= 1000) & (c <= 400000))
    bw = (g.upper - g.lower) / g["mid"]
    sq = bw <= bw.rolling(base.SQ_WINDOW).quantile(base.SQ_Q)
    recent = sq.astype(float).rolling(base.LOOKBACK, min_periods=1).max() == 1
    ready = bw.rolling(base.SQ_WINDOW).count() == base.SQ_WINDOW
    # 오늘과 어제 모두 수급 데이터가 있는 날만 판단
    has = g.date.isin(valid_dates) & g.date.shift(1).isin(valid_dates) & g.frgn.notna() & g.frgn.shift(1).notna()
    buying = (g.frgn > 0) & (g.frgn.shift(1) > 0)
    ok = ready & price_ok & has
    g["g1"] = base.thin((ok & buying & recent).to_numpy())
    g["g2"] = base.thin((ok & buying & ~recent).to_numpy())
    g["g3"] = base.thin((ok & buying).to_numpy())
    g["g4"] = base.thin((ok & ~buying).to_numpy())
    return g


def summarize(df, cost):
    rows = []
    for k, label in GROUPS.items():
        for h in HORIZONS:
            x = df[df[k]].dropna(subset=[f"ret{h}"])
            if x.empty:
                continue
            net = x[f"ret{h}"] - cost
            trimmed = net[net < net.quantile(0.95)] if len(net) >= 20 else net
            rows.append({"그룹": label, "보유일": h, "건수": len(x), "평균%": net.mean(),
                         "상위5%제외%": trimmed.mean(), "중앙값%": net.median(),
                         "수익확률%": (net > 0).mean() * 100,
                         "시장대비%p": (x[f"ret{h}"] - x[f"mkt{h}"]).mean(),
                         "20일내 평균최대하락%": x.mdd20.mean() if h == 20 else np.nan})
    return pd.DataFrame(rows).round(2)


def compare(df, a, b, h=20, n_boot=5000):
    """두 그룹의 시장대비 수익률 차이와 95% 구간 (주 단위 묶음 부트스트랩)"""
    def part(k):
        x = df[df[k]].dropna(subset=[f"ret{h}"])
        e = x[f"ret{h}"] - x[f"mkt{h}"]
        return e.groupby(x.date.dt.to_period("W")).agg(["sum", "count"])
    pa, pb = part(a), part(b)
    weeks = pa.index.union(pb.index)
    if len(weeks) < 8 or pa["count"].sum() < 30 or pb["count"].sum() < 30:
        return "표본이 적어 판단 보류"
    A = pa.reindex(weeks, fill_value=0).to_numpy()
    B = pb.reindex(weeks, fill_value=0).to_numpy()
    point = A[:, 0].sum() / A[:, 1].sum() - B[:, 0].sum() / B[:, 1].sum()
    rng = np.random.default_rng(42)
    d = []
    for _ in range(n_boot):
        i = rng.integers(0, len(weeks), len(weeks))
        sa, sb = A[i].sum(0), B[i].sum(0)
        if sa[1] and sb[1]:
            d.append(sa[0] / sa[1] - sb[0] / sb[1])
    lo, hi = np.percentile(d, [2.5, 97.5])
    verdict = "차이 있음 (우세)" if lo > 0 else "차이 있음 (열세)" if hi < 0 else "우연일 수 있음"
    return f"{point:+.2f}%p  (95% 구간 {lo:+.2f} ~ {hi:+.2f})  -> {verdict}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cost", type=float, default=0.23, help="왕복 거래비용 %% (기본 0.23)")
    cost = ap.parse_args().cost
    os.makedirs(OUT_DIR, exist_ok=True)

    print("DB에서 일봉과 수급을 읽는 중...", flush=True)
    raw = load_data()
    if raw.empty:
        raise SystemExit("daily_stock_prices에 데이터가 없습니다.")
    # 외국인 데이터가 실제로 채워진 날: 종목의 절반 이상이 NULL도 0도 아닌 날
    filled = (raw.frgn.fillna(0) != 0).groupby(raw.date).mean()
    valid_dates = filled.index[filled >= 0.5]
    if len(valid_dates) == 0:
        raise SystemExit("외국인 순매수 데이터가 채워진 날이 없습니다.")
    head = (f"일봉: {raw.date.min().date()} ~ {raw.date.max().date()}, {raw.code.nunique()}종목\n"
            f"외국인 데이터 사용일: {valid_dates.min().date()} ~ {valid_dates.max().date()} ({len(valid_dates)}거래일)")
    print(head, flush=True)

    parts = [add_groups(g, valid_dates) for _, g in raw.groupby("code")
             if len(g) > base.SQ_WINDOW + base.BB_N]
    if not parts:
        raise SystemExit("이력이 충분한 종목이 없습니다.")
    df = pd.concat(parts, ignore_index=True)
    for h in HORIZONS:
        df[f"mkt{h}"] = df.groupby("date")[f"ret{h}"].transform("mean")

    summary = summarize(df, cost)
    if summary.empty:
        raise SystemExit(f"{head}\n수익률을 계산할 수 있는 신호가 없습니다.")
    summary.to_csv(os.path.join(OUT_DIR, "summary.csv"), index=False, encoding="utf-8-sig")
    cols = list(GROUPS)
    keep = ["code", "date"] + cols + [f"ret{h}" for h in HORIZONS] + [f"mkt{h}" for h in HORIZONS] + ["mdd20"]
    df.loc[df[cols].any(axis=1), keep].to_csv(os.path.join(OUT_DIR, "trades.csv"), index=False)

    with pd.option_context("display.width", 200, "display.max_rows", None,
                           "display.unicode.east_asian_width", True):
        table = summary.to_string(index=False, na_rep="-")
    report = (f"{head}\n거래비용 {cost}% 차감\n\n{table}\n\n"
              "[핵심 비교: 20일 보유, 시장대비 수익률 차이]\n"
              f"외국인 매수 효과   (3 - 4): {compare(df, 'g3', 'g4')}\n"
              f"스퀴즈 추가 효과   (1 - 2): {compare(df, 'g1', 'g2')}\n")
    with open(os.path.join(OUT_DIR, "report.txt"), "w", encoding="utf-8") as f:
        f.write(report)
    print("\n" + report + f"\n결과 저장: {OUT_DIR}")


if __name__ == "__main__":
    main()
