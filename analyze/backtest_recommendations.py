"""
추천 종목 사후 검증: 추천 시점에 샀다면 N거래일 뒤 수익이 났는지 계산

추천 기록: trading_list.json의 git 이력 + 현재 파일 + recommendation_history.jsonl
매수가: 장중(15:30 이전) 추천은 당일 종가, 장 마감 후·휴일 추천은 다음 거래일 시가
매도가: 매수일로부터 N거래일 뒤 종가
비교 대상: 같은 기간의 KODEX 200

실행: python backtest_recommendations.py [--days 5] [--cost 0.23]
"""
import argparse
import json
import os
import subprocess
import time
from datetime import datetime, timedelta

import pandas as pd

from data_fetcher import DataFetcher

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BENCHMARK = "069500"  # KODEX 200
PRICE_URL = "https://openapi.koreainvestment.com:9443/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice"


def git(*args):
    return subprocess.run(["git", "-C", BASE_DIR, *args], capture_output=True, text=True).stdout


def load_recommendations():
    """(추천일, 종목코드)별 추천 기록. 같은 날 여러 번이면 가장 이른 것"""
    texts = [git("show", f"{h}:./trading_list.json")
             for h in git("log", "--format=%h", "--", "trading_list.json").split()]
    items = []
    for text in texts:
        try:
            items += json.loads(text)
        except ValueError:
            pass  # 삭제된 커밋 등

    current = os.path.join(BASE_DIR, "trading_list.json")
    if os.path.exists(current):
        with open(current, encoding="utf-8") as f:
            items += json.load(f)

    history = os.path.join(BASE_DIR, "recommendation_history.jsonl")
    if os.path.exists(history):
        with open(history, encoding="utf-8") as f:
            items += [json.loads(line) for line in f if line.strip()]

    recs = {}
    for item in items:
        stamp = item.get("analysis_date") or item.get("saved_at", "").replace("T", " ")[:19]
        if not stamp or not item.get("code"):
            continue
        key = (stamp[:10], item["code"])
        if key not in recs or stamp < recs[key]["time"]:
            recs[key] = {"time": stamp, "code": item["code"], "name": item.get("name", ""),
                         "score": item.get("score", 0)}
    return sorted(recs.values(), key=lambda r: r["time"])


def fetch_prices(fetcher, code, start, end):
    """수정주가 일봉 (한 번에 100건 제한이 있어 나눠서 조회)"""
    rows = []
    chunk_start = start
    while chunk_start <= end:
        chunk_end = min(chunk_start + timedelta(days=130), end)
        data = fetcher.api_request(PRICE_URL, {
            "fid_cond_mrkt_div_code": "J",
            "fid_input_iscd": code,
            "fid_input_date_1": chunk_start.strftime("%Y%m%d"),
            "fid_input_date_2": chunk_end.strftime("%Y%m%d"),
            "fid_period_div_code": "D",
            "fid_org_adj_prc": "0",
        }, "FHKST03010100")
        rows += [r for r in (data or {}).get("output2", []) if r.get("stck_bsop_date")]
        chunk_start = chunk_end + timedelta(days=1)
        time.sleep(0.1)

    if not rows:
        return None
    df = pd.DataFrame(rows)[["stck_bsop_date", "stck_oprc", "stck_clpr"]]
    df.columns = ["date", "open", "close"]
    df[["open", "close"]] = df[["open", "close"]].apply(pd.to_numeric, errors="coerce")
    return df[(df.open > 0) & (df.close > 0)].drop_duplicates("date").sort_values("date").reset_index(drop=True)


def simulate(rec, prices, days):
    """매수일, 매수가, 매도일, 매도가. 아직 기간이 안 됐으면 None"""
    when = datetime.strptime(rec["time"], "%Y-%m-%d %H:%M:%S")
    day = when.strftime("%Y%m%d")
    after_close = when.strftime("%H:%M") >= "15:30"
    later = prices[prices.date > day] if after_close else prices[prices.date >= day]
    if later.empty:
        return None

    buy = later.index[0]
    bought_same_day = prices.date[buy] == day and not after_close
    buy_price = prices.close[buy] if bought_same_day else prices.open[buy]
    sell = buy + days
    # 오늘 봉은 아직 확정 전
    if sell >= len(prices) or prices.date[sell] >= datetime.now().strftime("%Y%m%d"):
        return None
    return prices.date[buy], buy_price, prices.date[sell], prices.close[sell]


def summarize(label, df):
    print(f"{label:<14} {len(df):>4}건 | 수익 비율 {(df['return'] > 0).mean() * 100:5.1f}% | "
          f"평균 {df['return'].mean():+6.2f}% | 중앙값 {df['return'].median():+6.2f}% | "
          f"시장 대비 {df['excess'].mean():+6.2f}%p")


def main():
    parser = argparse.ArgumentParser(description="추천 종목 사후 검증")
    parser.add_argument("--days", type=int, default=5, help="보유 거래일 수 (기본 5 = 약 1주일)")
    parser.add_argument("--cost", type=float, default=0.23, help="왕복 거래비용 %% (세금+수수료)")
    args = parser.parse_args()

    recs = load_recommendations()
    if not recs:
        print("추천 기록이 없습니다.")
        return

    fetcher = DataFetcher()
    start = datetime.strptime(recs[0]["time"][:10], "%Y-%m-%d")
    codes = sorted({r["code"] for r in recs})
    print(f"추천 기록 {len(recs)}건, 종목 {len(codes)}개의 주가를 조회합니다...")

    prices = {}
    for code in codes + [BENCHMARK]:
        first = min((r["time"] for r in recs if r["code"] == code), default=recs[0]["time"])
        start = datetime.strptime(first[:10], "%Y-%m-%d")
        last = max((r["time"] for r in recs if r["code"] == code), default=recs[-1]["time"])
        end = min(datetime.strptime(last[:10], "%Y-%m-%d") + timedelta(days=args.days * 2 + 20), datetime.now())
        prices[code] = fetch_prices(fetcher, code, start, end)

    bench = prices[BENCHMARK]
    results, skipped = [], 0
    for rec in recs:
        trade = simulate(rec, prices[rec["code"]], args.days) if prices[rec["code"]] is not None else None
        base = simulate(rec, bench, args.days) if bench is not None else None
        if not trade or not base:
            skipped += 1
            continue
        buy_date, buy_price, sell_date, sell_price = trade
        ret = (sell_price / buy_price - 1) * 100 - args.cost
        market = (base[3] / base[1] - 1) * 100
        results.append({**rec, "buy_date": buy_date, "buy_price": buy_price,
                        "sell_date": sell_date, "sell_price": sell_price,
                        "return": round(ret, 2), "market": round(market, 2),
                        "excess": round(ret - market, 2)})

    if not results:
        print("계산할 수 있는 추천이 없습니다.")
        return

    df = pd.DataFrame(results)
    out = os.path.join(BASE_DIR, "backtest_recommendations.csv")
    df.to_csv(out, index=False, encoding="utf-8-sig")

    print(f"\n=== {args.days}거래일 보유 결과 (거래비용 {args.cost}% 차감) ===")
    print(f"계산 {len(df)}건, 제외 {skipped}건 (기간 미도래 또는 주가 없음)\n")
    summarize("전체", df)
    for score, group in df.groupby("score"):
        summarize(f"{score}점", group)
    print()
    for month, group in df.groupby(df["time"].str[:7]):
        summarize(month, group)
    print(f"\n상세 내역: {out}")


if __name__ == "__main__":
    main()
