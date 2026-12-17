"""
외국인 순매수 강도 + 기관 동반매수 검증 (DB 읽기 전용, 기존 프로그램과 별개)

대상: 기존 가격조건 통과 종목 (20일선 1% 이상 아래 + 볼린저 하단 위 + 거래량 1,000주 이상 + 40만원 이하)
      같은 종목은 10거래일 안의 반복 신호를 한 번으로 세고, 그날의 수급으로 그룹을 나눔
강도: 최근 3일 외국인 순매수량 합 / 최근 3일 거래량 합
매수: 다음 거래일 시가

같은 폴더의 bb_squeeze_backtest.py, bb_foreign_backtest.py를 함께 사용합니다.
실행: python bb_flow_backtest.py
결과: logs/bb_flow/ (report.txt, summary.csv, trades.csv)
"""
import argparse
import os

import numpy as np
import pandas as pd
import yaml

import bb_foreign_backtest as fb
import bb_squeeze_backtest as base

OUT_DIR = os.path.join(base.BASE_DIR, "logs", "bb_flow")
HORIZONS = (5, 10, 20)
GROUPS = {
    "s0": "A0 순매도/0", "s1": "A1 0~1%", "s2": "A2 1~5%", "s3": "A3 5~10%", "s4": "A4 10% 이상",
    "b0": "B0 둘 다 안 삼", "b1": "B1 기관만", "b2": "B2 외국인만", "b3": "B3 쌍끌이",
}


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
                                  close_price, volume, foreign_net_qty, institution_net_qty
                           FROM daily_stock_prices
                           WHERE open_price > 0 AND high_price > 0 AND low_price > 0
                             AND close_price > 0 AND volume > 0""")
            rows = cur.fetchall()
    finally:
        conn.close()
    df = pd.DataFrame(rows, columns=["code", "date", "open", "high", "low", "close",
                                     "volume", "frgn", "inst"])
    df["date"] = pd.to_datetime(df["date"])
    for col in ("frgn", "inst"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def add_groups(g, valid_dates):
    g = base.per_stock(g)
    c = g.close.astype(float)
    ma = c.rolling(20).mean()
    lower = ma - 2 * c.rolling(20).std()
    price_ok = (((ma - c) / ma >= 0.01) & (c >= lower) & (g.volume >= 1000) & (c <= 400000))
    bw = (g.upper - g.lower) / g["mid"]
    ready = bw.rolling(base.SQ_WINDOW).count() == base.SQ_WINDOW
    good = (g.date.isin(valid_dates) & g.frgn.notna() & g.inst.notna()).astype(float)
    has = good.rolling(3).sum() == 3
    f3 = g.frgn.rolling(3).sum()
    i3 = g.inst.rolling(3).sum()
    r = f3 / g.volume.astype(float).rolling(3).sum() * 100
    event = pd.Series(base.thin((ready & price_ok & has).to_numpy()), index=g.index)
    g["s0"] = event & (r <= 0)
    g["s1"] = event & (r > 0) & (r < 1)
    g["s2"] = event & (r >= 1) & (r < 5)
    g["s3"] = event & (r >= 5) & (r < 10)
    g["s4"] = event & (r >= 10)
    g["b0"] = event & (f3 <= 0) & (i3 <= 0)
    g["b1"] = event & (f3 <= 0) & (i3 > 0)
    g["b2"] = event & (f3 > 0) & (i3 <= 0)
    g["b3"] = event & (f3 > 0) & (i3 > 0)
    return g


def summarize(df, cost, mid_date):
    rows = []
    for k, label in GROUPS.items():
        for h in HORIZONS:
            x = df[df[k]].dropna(subset=[f"ret{h}"])
            if x.empty:
                continue
            net = x[f"ret{h}"] - cost
            exc = x[f"ret{h}"] - x[f"mkt{h}"]
            trimmed = net[net < net.quantile(0.95)] if len(net) >= 20 else net
            rows.append({"그룹": label, "보유일": h, "건수": len(x), "평균%": net.mean(),
                         "상위5%제외%": trimmed.mean(), "중앙값%": net.median(),
                         "수익확률%": (net > 0).mean() * 100, "시장대비%p": exc.mean(),
                         "전반기%p": exc[x.date < mid_date].mean(),
                         "후반기%p": exc[x.date >= mid_date].mean()})
    return pd.DataFrame(rows).round(2)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cost", type=float, default=0.23, help="왕복 거래비용 %% (기본 0.23)")
    cost = ap.parse_args().cost
    os.makedirs(OUT_DIR, exist_ok=True)

    print("DB에서 일봉과 수급을 읽는 중...", flush=True)
    raw = load_data()
    if raw.empty:
        raise SystemExit("daily_stock_prices에 데이터가 없습니다.")

    def filled(col):
        s = (raw[col].fillna(0) != 0).groupby(raw.date).mean()
        return s.index[s >= 0.5]
    valid_dates = filled("frgn").intersection(filled("inst"))
    if len(valid_dates) == 0:
        raise SystemExit("외국인/기관 데이터가 함께 채워진 날이 없습니다.")
    mid_date = valid_dates.sort_values()[len(valid_dates) // 2]
    head = (f"일봉: {raw.date.min().date()} ~ {raw.date.max().date()}, {raw.code.nunique()}종목\n"
            f"외국인+기관 데이터 사용일: {valid_dates.min().date()} ~ {valid_dates.max().date()} "
            f"({len(valid_dates)}거래일, 후반기 시작 {mid_date.date()})")
    print(head, flush=True)

    parts = [add_groups(g, valid_dates) for _, g in raw.groupby("code")
             if len(g) > base.SQ_WINDOW + base.BB_N]
    if not parts:
        raise SystemExit("이력이 충분한 종목이 없습니다.")
    df = pd.concat(parts, ignore_index=True)
    for h in HORIZONS:
        df[f"mkt{h}"] = df.groupby("date")[f"ret{h}"].transform("mean")

    summary = summarize(df, cost, mid_date)
    if summary.empty:
        raise SystemExit(f"{head}\n수익률을 계산할 수 있는 신호가 없습니다.")
    summary.to_csv(os.path.join(OUT_DIR, "summary.csv"), index=False, encoding="utf-8-sig")
    cols = list(GROUPS)
    keep = ["code", "date"] + cols + [f"ret{h}" for h in HORIZONS] + [f"mkt{h}" for h in HORIZONS]
    df.loc[df[cols].any(axis=1), keep].to_csv(os.path.join(OUT_DIR, "trades.csv"), index=False)

    with pd.option_context("display.width", 220, "display.max_rows", None,
                           "display.unicode.east_asian_width", True):
        table = summary.sort_values(["보유일", "그룹"]).to_string(index=False, na_rep="-")
    tests = [("강도 10% 이상 vs 순매도 (A4 - A0)", "s4", "s0"),
             ("강도 5~10%   vs 순매도 (A3 - A0)", "s3", "s0"),
             ("강도 1~5%    vs 순매도 (A2 - A0)", "s2", "s0"),
             ("강도 0~1%    vs 순매도 (A1 - A0)", "s1", "s0"),
             ("쌍끌이 vs 외국인만     (B3 - B2)", "b3", "b2"),
             ("쌍끌이 vs 둘 다 안 삼  (B3 - B0)", "b3", "b0")]
    lines = "\n".join(f"{name}: {fb.compare(df, a, b)}" for name, a, b in tests)
    report = (f"{head}\n거래비용 {cost}% 차감. 전반기/후반기%p는 시장대비 수익률\n\n{table}\n\n"
              f"[핵심 비교: 20일 보유, 시장대비 수익률 차이]\n{lines}\n")
    with open(os.path.join(OUT_DIR, "report.txt"), "w", encoding="utf-8") as f:
        f.write(report)
    print("\n" + report + f"\n결과 저장: {OUT_DIR}")


if __name__ == "__main__":
    main()
