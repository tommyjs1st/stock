"""
개선안(v2) 매수·매도 규칙 백테스트 (실제 추천 프로그램과 별개)

판단은 장 마감 후, 매수는 다음 거래일 시가.
손절/1차 익절은 장중 가격, 나머지 매도는 종가 판단 후 다음 거래일 시가.

실행: python strategy_v2_backtest.py [--start 20241201] [--refresh] [--no-market-filter]
"""
import argparse
import logging
import os
import time
from datetime import datetime, timedelta

import pandas as pd

from data_fetcher import DataFetcher

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(BASE_DIR, "logs", "v2_prices.pkl")
BENCHMARK = "069500"  # KODEX 200
PRICE_URL = "https://openapi.koreainvestment.com:9443/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice"

COST = 0.0023          # 왕복 거래비용 (매도 때 차감)
STOP = 0.07            # 손절
TARGET = 0.12          # 1차 익절 (절반)
TRAIL = 0.08           # 1차 익절 후 최고 종가 대비
MAX_DAYS, MIN_GAIN = 20, 0.03
PER_DAY, MAX_HOLD = 2, 5
MIN_VALUE = 1e10       # 20일 평균 거래대금


def fetch(fetcher, code, start):
    """수정주가 일봉 전체. 오류 응답은 재시도하고, 끝내 실패하면 예외"""
    rows, end = [], datetime.now() - timedelta(days=1)  # 당일 미완성 봉 제외
    chunk_start = start
    while chunk_start <= end:
        chunk_end = min(chunk_start + timedelta(days=130), end)
        params = {"fid_cond_mrkt_div_code": "J", "fid_input_iscd": code,
                  "fid_input_date_1": chunk_start.strftime("%Y%m%d"),
                  "fid_input_date_2": chunk_end.strftime("%Y%m%d"),
                  "fid_period_div_code": "D", "fid_org_adj_prc": "0"}
        for attempt in range(4):
            data = fetcher.api_request(PRICE_URL, params, "FHKST03010100")
            if data and data.get("rt_cd") == "0":
                break
            time.sleep(1 + attempt)
        else:
            raise RuntimeError(f"{code} 조회 실패: {(data or {}).get('msg1')}")
        rows += [r for r in data.get("output2", []) if r.get("stck_bsop_date")]
        chunk_start = chunk_end + timedelta(days=1)

    columns = {"stck_bsop_date": "date", "stck_oprc": "open", "stck_hgpr": "high",
               "stck_lwpr": "low", "stck_clpr": "close", "acml_vol": "volume", "acml_tr_pbmn": "value"}
    if not rows:
        return None
    df = pd.DataFrame(rows)[list(columns)].rename(columns=columns)
    df[df.columns[1:]] = df[df.columns[1:]].apply(pd.to_numeric, errors="coerce")
    df = df[(df.open > 0) & (df.volume > 0)]  # 거래정지일 제외
    return df.drop_duplicates("date").sort_values("date").set_index("date")


def load_prices(start, refresh):
    if os.path.exists(CACHE) and not refresh:
        return pd.read_pickle(CACHE)
    fetcher = DataFetcher()
    codes = {code: name for name, code in fetcher.get_top_200_stocks(top_n=300).items()}
    codes[BENCHMARK] = "KODEX 200"
    prices, names = {}, {}
    for i, (code, name) in enumerate(codes.items(), 1):
        df = fetch(fetcher, code, start - timedelta(days=130))
        if df is not None:
            prices[code], names[code] = df, name
        if i % 50 == 0:
            print(f"  주가 조회 {i}/{len(codes)}", flush=True)
    pd.to_pickle((prices, names), CACHE)
    return prices, names


def add_signals(df):
    """매수 조건 계산 (그날까지의 데이터만 사용)"""
    ma20 = df.close.rolling(20).mean()
    ma60 = df.close.rolling(60).mean()
    avg_volume = df.volume.rolling(20).mean().shift(1)
    near = (df.low <= ma20 * 1.03) & (df.low >= ma20 * 0.97)
    df = df.assign(ma20=ma20, ratio=df.volume / avg_volume)
    df["signal"] = (
        (df.close > ma60) & (ma60.diff() > 0)                     # 추세
        & (near.astype(float).rolling(5).max() == 1)              # 눌림
        & (df.close > df.open) & (df.close > df.high.shift(1))    # 반등
        & (df.ratio >= 1.3)
        & (df.value.rolling(20).mean() >= MIN_VALUE)              # 유동성
    )
    return df


def simulate(data, market_ok, dates, supply=None):
    """보유 종목 수 제한을 둔 모의 매매. supply(code, date)가 있으면 수급 조건 적용"""
    cash, positions, trades, curve, orders = 1.0, {}, [], [], []

    def sell(code, price, day, fraction, reason):
        nonlocal cash
        pos = positions[code]
        shares = pos["shares"] * fraction
        cash += shares * price * (1 - COST)
        pos["shares"] -= shares
        pos["proceeds"] += shares * price * (1 - COST)
        if pos["shares"] <= 1e-12:
            trades.append({"code": code, "buy_date": pos["date"], "sell_date": day, "buy": pos["entry"],
                           "return": (pos["proceeds"] / pos["cost"] - 1) * 100,
                           "days": pos["days"], "reason": reason})
            del positions[code]

    equity = 1.0
    for day in dates:
        # 1) 전날 정한 매도, 매수를 시가에 실행
        for code in list(positions):
            if positions[code].get("exit") and day in data[code].index:
                sell(code, data[code].at[day, "open"], day, 1, positions[code]["exit"])
        for code in orders:
            if code in positions or len(positions) >= MAX_HOLD or day not in data[code].index:
                continue
            price = data[code].at[day, "open"]
            amount = min(cash, equity / MAX_HOLD)
            if amount <= 0:
                continue
            cash -= amount
            positions[code] = {"entry": price, "date": day, "shares": amount / price, "cost": amount,
                               "proceeds": 0.0, "days": 0, "half": False, "peak": price, "last": price}

        # 2) 장중 손절/익절 (같은 날 둘 다 닿으면 손절로 간주)
        for code in list(positions):
            if day not in data[code].index:
                continue
            bar, pos = data[code].loc[day], positions[code]
            pos["days"] += 1
            pos["last"] = bar.close
            stop = pos["entry"] if pos["half"] else pos["entry"] * (1 - STOP)
            target = pos["entry"] * (1 + TARGET)
            if bar.low <= stop:
                sell(code, min(bar.open, stop), day, 1, "본전" if pos["half"] else "손절")
                continue
            if not pos["half"] and bar.high >= target:
                sell(code, max(bar.open, target), day, 0.5, "익절")
                pos["half"] = True

            # 3) 종가 판단 -> 다음 날 시가 매도
            pos["peak"] = max(pos["peak"], bar.close)
            if bar.close < bar.ma20:
                pos["exit"] = "20일선 이탈"
            elif pos["half"] and bar.close <= pos["peak"] * (1 - TRAIL):
                pos["exit"] = "고점 대비 하락"
            elif pos["days"] >= MAX_DAYS and bar.close < pos["entry"] * (1 + MIN_GAIN):
                pos["exit"] = "기간 만료"

        equity = cash + sum(p["shares"] * p["last"] for p in positions.values())
        curve.append(equity)

        # 4) 다음 날 매수 대상
        orders = []
        if market_ok.get(day, False):
            candidates = []
            for code, df in data.items():
                if code in positions or day not in df.index or not df.at[day, "signal"]:
                    continue
                score = supply(code, day, df) if supply else df.at[day, "ratio"]
                if score is not None:
                    candidates.append((score, code))
            orders = [code for _, code in sorted(candidates, reverse=True)[:PER_DAY]]

    return pd.DataFrame(trades), pd.Series(curve, index=dates), positions


def drawdown(curve):
    return (curve / curve.cummax().clip(lower=1) - 1).min() * 100


def report(label, trades, curve, universe_daily, bench_close):
    dates = curve.index
    universe = (1 + universe_daily.reindex(dates).fillna(0)).cumprod()
    bench = bench_close.reindex(dates) / bench_close.reindex(dates).iloc[0]
    print(f"\n=== {label}: {dates[0]} ~ {dates[-1]} ({len(dates)}거래일) ===")
    for name, series in (("v2 전략", curve), ("300종목 평균", universe), ("KODEX 200", bench)):
        print(f"{name:<10} 수익률 {(series.iloc[-1] / series.iloc[0] - 1) * 100:+8.1f}% | "
              f"최대 낙폭 {drawdown(series / series.iloc[0]):6.1f}%")
    t = trades[(trades.buy_date >= dates[0]) & (trades.buy_date <= dates[-1])] if len(trades) else trades
    if not len(t):
        print("매매 없음")
        return
    wins, losses = t[t["return"] > 0]["return"], t[t["return"] <= 0]["return"]
    print(f"매매 {len(t)}건 | 수익 비율 {len(wins) / len(t) * 100:.1f}% | 평균 {t['return'].mean():+.2f}% | "
          f"평균 이익 {wins.mean():+.2f}% | 평균 손실 {losses.mean():+.2f}% | 평균 보유 {t.days.mean():.1f}일")
    # 같은 보유 기간의 300종목 평균과 비교
    excess = [r["return"] - ((1 + universe_daily.loc[r.buy_date:r.sell_date]).prod() - 1) * 100
              for _, r in t.iterrows()]
    print(f"매매당 300종목 평균 대비 {sum(excess) / len(excess):+.2f}%p")


def main():
    parser = argparse.ArgumentParser(description="v2 전략 백테스트")
    parser.add_argument("--start", default="20241201")
    parser.add_argument("--refresh", action="store_true", help="주가 다시 조회")
    parser.add_argument("--no-market-filter", action="store_true")
    args = parser.parse_args()
    logging.disable(logging.INFO)

    prices, names = load_prices(datetime.strptime(args.start, "%Y%m%d"), args.refresh)
    bench = prices.pop(BENCHMARK)
    ma20 = bench.close.rolling(20).mean()
    market_ok = (bench.close > ma20) & (ma20.diff() > 0)
    if args.no_market_filter:
        market_ok[:] = True
    data = {code: add_signals(df) for code, df in prices.items()}
    dates = [d for d in bench.index if d >= args.start]
    universe_daily = pd.DataFrame({c: df.close.pct_change() for c, df in data.items()}).mean(axis=1)

    trades, curve, open_positions = simulate(data, market_ok.to_dict(), dates)
    print(f"대상 {len(data)}종목, 시장 조건 충족 {market_ok.reindex(dates).mean() * 100:.0f}%의 날, "
          f"미청산 {len(open_positions)}종목")
    half = len(dates) // 2
    for label, part in (("전체", curve), ("앞 절반", curve.iloc[:half]), ("뒤 절반", curve.iloc[half:])):
        report(label, trades, part, universe_daily, bench.close)

    if len(trades):
        print("\n매도 사유별")
        print(trades.groupby("reason")["return"].agg(["count", "mean"]).round(2).to_string())
        trades.insert(1, "name", trades.code.map(names))
        out = os.path.join(BASE_DIR, "strategy_v2_trades.csv")
        trades.round(2).to_csv(out, index=False, encoding="utf-8-sig")


if __name__ == "__main__":
    main()
