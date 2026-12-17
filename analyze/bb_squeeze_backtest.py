"""
볼린저밴드 스퀴즈 검증 (DB 읽기 전용, 기존 프로그램과 별개)

신호 (모두 그날 종가까지의 정보로 판단, 매수는 다음 거래일 시가)
  A. 스퀴즈 발생: 밴드폭이 최근 120일 하위 10%에 새로 진입
  B. 최근 10일 안에 스퀴즈 + 종가 상단선 돌파
  C. B + 거래량 >= 직전 20일 평균의 1.5배
  D. 스퀴즈 후 10일 안에 종가 2영업일 연속 상승
  Z. (대조군) 최근 스퀴즈 없이 종가 2영업일 연속 상승

N일 수익률 = 매수일을 1일째로 N일째 종가 / 매수일 시가 - 1 (요약에서 왕복 거래비용 차감)

실행: python bb_squeeze_backtest.py
결과: logs/bb_squeeze/ (report.txt, summary.csv, trades.csv, 사례 차트 png)
"""
import argparse
import os

import numpy as np
import pandas as pd
import yaml

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(BASE_DIR, "logs", "bb_squeeze")

BB_N, BB_K = 20, 2
SQ_WINDOW, SQ_Q, LOOKBACK = 120, 0.10, 10
VOL_MULT = 1.5
HORIZONS = (5, 10, 20, 60)
COOLDOWN = 10
SIGNALS = {"A": "A 스퀴즈 발생", "B": "B 스퀴즈+상단돌파", "C": "C B+거래량",
           "D": "D 스퀴즈+2일상승", "Z": "Z 스퀴즈없이 2일상승"}


def load_prices():
    import pymysql
    with open(os.path.join(BASE_DIR, "config.yaml"), encoding="utf-8") as f:
        c = yaml.safe_load(f)["database"]
    conn = pymysql.connect(host=c.get("host", "localhost"), port=c.get("port", 3306),
                           user=c["user"], password=c["password"], database=c["database"],
                           charset=c.get("charset", "utf8mb4"))
    try:
        with conn.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
            cur.execute("""SELECT stock_code, trade_date, open_price, high_price, low_price,
                                  close_price, volume
                           FROM daily_stock_prices
                           WHERE open_price > 0 AND high_price > 0 AND low_price > 0
                             AND close_price > 0 AND volume > 0""")
            rows = cur.fetchall()
    finally:
        conn.close()
    df = pd.DataFrame(rows, columns=["code", "date", "open", "high", "low", "close", "volume"])
    df["date"] = pd.to_datetime(df["date"])
    return df


def thin(mask):
    """같은 종목에서 COOLDOWN일 안에 반복되는 신호는 첫 번째만"""
    out, last = np.zeros(len(mask), bool), -10**9
    for i in np.flatnonzero(mask):
        if i - last > COOLDOWN:
            out[i], last = True, i
    return out


def per_stock(g):
    g = g.sort_values("date").reset_index(drop=True)
    c = g.close.astype(float)
    mid = c.rolling(BB_N).mean()
    sd = c.rolling(BB_N).std(ddof=0)
    g["mid"], g["upper"], g["lower"] = mid, mid + BB_K * sd, mid - BB_K * sd
    bw = (g.upper - g.lower) / mid
    ready = bw.rolling(SQ_WINDOW).count() == SQ_WINDOW
    sq = ready & (bw <= bw.rolling(SQ_WINDOW).quantile(SQ_Q))
    s = sq.astype(float)
    recent = s.rolling(LOOKBACK, min_periods=1).max() == 1
    before_rise = s.shift(2).rolling(LOOKBACK, min_periods=1).max() == 1
    up = c > c.shift(1)
    up2 = up & up.shift(1, fill_value=False)
    vol_ok = g.volume >= VOL_MULT * g.volume.rolling(20).mean().shift(1)

    raw = {
        "A": sq & ~(s.shift(1).rolling(LOOKBACK, min_periods=1).max() == 1),
        "B": ready & recent & (c > g.upper),
        "C": ready & recent & (c > g.upper) & vol_ok,
        "D": ready & before_rise & up2,
        "Z": ready & ~recent & ~before_rise & up2,
    }
    for k, v in raw.items():
        g["sig_" + k] = thin(v.to_numpy())

    # 가격제한폭(30%)을 넘는 변동 = 액면분할 등 미수정 주가로 보고 해당 구간 제외
    jump = ((c / c.shift(1) - 1).abs() > 0.31).astype(float)
    clean_past = jump.rolling(SQ_WINDOW + BB_N, min_periods=1).sum() == 0
    entry = g.open.shift(-1).astype(float)
    buyable = entry < c * 1.295          # 다음날 시초 상한가는 매수 불가
    for h in HORIZONS:
        fwd_jump = jump[::-1].rolling(h, min_periods=h).sum()[::-1].shift(-1)
        ok = ready & clean_past & buyable & (fwd_jump == 0)
        g[f"ret{h}"] = (c.shift(-h) / entry - 1).where(ok) * 100
    low20 = g.low.astype(float)[::-1].rolling(20, min_periods=20).min()[::-1].shift(-1)
    g["mdd20"] = ((low20 / entry - 1) * 100).clip(upper=0).where(g.ret20.notna())
    return g


def summarize(df, cost):
    rows = []
    for k, label in SIGNALS.items():
        t = df[df["sig_" + k]]
        for regime, sub in [("전체", t), ("상승장", t[t.bull == True]), ("하락장", t[t.bull == False])]:
            for h in HORIZONS:
                x = sub.dropna(subset=[f"ret{h}"])
                if x.empty:
                    continue
                net = x[f"ret{h}"] - cost
                exc = x[f"ret{h}"] - x[f"mkt{h}"]
                daily = exc.groupby(x.date).mean()
                # 보유기간이 겹치는 만큼 표본 수를 줄여 잡는 보수적 근사
                tstat = (daily.mean() / (daily.std() / np.sqrt(len(daily) / h))
                         if len(daily) > 2 and daily.std() > 0 else np.nan)
                rows.append({"신호": label, "장세": regime, "보유일": h, "건수": len(x),
                             "평균%": net.mean(), "중앙값%": net.median(),
                             "수익확률%": (net > 0).mean() * 100,
                             "시장대비%p": exc.mean(), "t값": tstat,
                             "20일내 평균최대하락%": x.mdd20.mean() if h == 20 else np.nan})
    return pd.DataFrame(rows).round(2)


def draw_examples(df):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams["font.family"] = ["AppleGothic", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    t = df[df.sig_D].dropna(subset=["ret20"]).sort_values("ret20")
    if len(t) < 10:
        return
    for name, q in [("fail", 0.10), ("median", 0.50), ("success", 0.90)]:
        row = t.iloc[int(q * (len(t) - 1))]
        g = df[df.code == row.code].sort_values("date").reset_index(drop=True)
        i = g.index[g.date == row.date][0]
        w = g.iloc[max(i - 60, 0):i + 25]
        fig, ax = plt.subplots(figsize=(11, 5))
        ax.plot(w.date, w.close, color="black", label="종가")
        ax.plot(w.date, w["mid"], color="gray", lw=0.8, label="20일선")
        ax.fill_between(w.date, w.lower.astype(float), w.upper.astype(float), alpha=0.15, label="볼린저밴드")
        ax.axvline(row.date, color="red", ls="--", label="D 신호")
        ax.set_title(f"{row.code}  {row.date.date()}  20일 수익률 {row.ret20:+.1f}%")
        ax.legend()
        fig.autofmt_xdate()
        fig.savefig(os.path.join(OUT_DIR, f"example_D_{name}.png"), dpi=110, bbox_inches="tight")
        plt.close(fig)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cost", type=float, default=0.23, help="왕복 거래비용 %% (기본 0.23)")
    cost = ap.parse_args().cost
    os.makedirs(OUT_DIR, exist_ok=True)

    print("DB에서 일봉을 읽는 중...", flush=True)
    raw = load_prices()
    if raw.empty:
        raise SystemExit("daily_stock_prices에 데이터가 없습니다.")
    head = (f"데이터: {raw.date.min().date()} ~ {raw.date.max().date()} "
            f"({raw.date.nunique()}거래일, {raw.code.nunique()}종목, {len(raw):,}행)")
    print(head, flush=True)

    parts = [per_stock(g) for _, g in raw.groupby("code") if len(g) > SQ_WINDOW + BB_N]
    if not parts:
        raise SystemExit(f"{head}\n{SQ_WINDOW + BB_N}일 넘는 이력을 가진 종목이 없습니다.")
    df = pd.concat(parts, ignore_index=True)

    # 비교 기준: 같은 날 전체 종목 평균 수익률
    for h in HORIZONS:
        df[f"mkt{h}"] = df.groupby("date")[f"ret{h}"].transform("mean")
    # 장세: 전 종목 동일가중 지수가 60일선 위면 상승장
    r = raw.sort_values(["code", "date"])
    chg = r.close.astype(float).groupby(r.code).pct_change()
    ok = chg.abs() <= 0.31
    idx = (1 + chg[ok].groupby(r.date[ok]).mean()).cumprod()
    ma = idx.rolling(60).mean()
    bull = (idx > ma).astype(object).where(ma.notna())
    df["bull"] = df.date.map(bull)

    summary = summarize(df, cost)
    if summary.empty:
        raise SystemExit(f"{head}\n수익률을 계산할 수 있는 신호가 없습니다. 데이터 기간을 확인해 주세요.")
    summary.to_csv(os.path.join(OUT_DIR, "summary.csv"), index=False, encoding="utf-8-sig")
    sig_cols = ["sig_" + k for k in SIGNALS]
    keep = ["code", "date", "bull"] + sig_cols + [f"ret{h}" for h in HORIZONS] + [f"mkt{h}" for h in HORIZONS] + ["mdd20"]
    df.loc[df[sig_cols].any(axis=1), keep].to_csv(os.path.join(OUT_DIR, "trades.csv"), index=False)

    with pd.option_context("display.width", 200, "display.max_rows", None,
                           "display.unicode.east_asian_width", True):
        main_view = summary[summary["장세"] == "전체"].drop(columns="장세").to_string(index=False, na_rep="-")
        regime_view = summary[(summary["장세"] != "전체") & (summary["보유일"] == 20)].to_string(index=False, na_rep="-")
    report = (f"{head}\n거래비용 {cost}% 차감 (시장대비%p는 비용 차감 전끼리 비교)\n\n"
              f"[전체]\n{main_view}\n\n[장세별, 20일 보유]\n{regime_view}\n\n"
              "t값 절대값 2 미만이면 우연일 가능성을 배제하기 어려움\n")
    with open(os.path.join(OUT_DIR, "report.txt"), "w", encoding="utf-8") as f:
        f.write(report)
    print("\n" + report)

    try:
        draw_examples(df)
    except Exception as e:
        print(f"사례 차트 생략: {e}")
    print(f"결과 저장: {OUT_DIR}")


if __name__ == "__main__":
    main()
