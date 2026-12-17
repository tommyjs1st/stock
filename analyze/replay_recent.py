"""
현재 추천 로직으로 최근 N거래일의 추천을 다시 만들고 수익을 확인

- 각 추천일(18:20 실행 가정)까지의 데이터만 사용
- 매수: 다음 거래일 시가 / 평가: 가장 최근 종가(장중이면 현재가)
- Discord 전송, trading_list.json 저장 없음

실행: python replay_recent.py [--days 5] [--cost 0.23]
      python replay_recent.py --start 20261029 --end 20261118 --hold 5   (기간 지정, N거래일 보유)
"""
import argparse
import logging
import os
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pandas as pd

from backtest_recommendations import BENCHMARK, fetch_prices
from main import EnhancedStockAnalyzer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


class Replay:
    """DataFetcher의 조회 함수를 '특정 날짜 시점' 조회로 바꿔치기"""

    def __init__(self, analyzer):
        self.fetcher = analyzer.data_fetcher
        self.db = analyzer.db_manager
        self.api_daily = self.fetcher.get_period_price_data
        self.api_foreign = self.fetcher.api_request
        self.rows, self.daily_cache, self.foreign_cache = {}, {}, {}
        self.day = None
        self.api_used = set()
        self.fetcher.get_daily_data_from_db = self.daily_from_db
        self.fetcher.get_daily_price_data_with_realtime = self.daily_from_api
        self.fetcher.get_foreign_netbuy_trend_from_db = self.foreign_from_db
        self.fetcher.get_foreign_netbuy_trend = self.foreign_from_api
        if self.db is not None:
            # main.py의 쌍끌이 판정도 재현 날짜 이전 데이터만 보게 함
            analyzer.db_manager = SimpleNamespace(get_daily_prices=self.investor_from_db)

    def investor_from_db(self, code, days=15):
        # 18:20에는 당일 수급이 아직 DB에 없음 (수집은 21:00)
        return [r for r in self.window(code, days) if r["stck_bsop_date"] < self.day]

    def db_rows(self, code):
        if code not in self.rows:
            self.rows[code] = self.db.get_daily_prices(code, 150) or []
        return self.rows[code]

    def window(self, code, calendar_days):
        start = (datetime.strptime(self.day, "%Y%m%d") - timedelta(days=calendar_days)).strftime("%Y%m%d")
        return [r for r in self.db_rows(code) if start <= r["stck_bsop_date"] <= self.day]

    def daily_from_db(self, code, days=90):
        rows = self.window(code, days)
        # 실제 프로그램과 같은 기준: 부족하면 API 사용
        if len(rows) < 35 or rows[-1]["stck_bsop_date"] != self.day:
            return None
        df = pd.DataFrame(rows)
        cols = ["stck_clpr", "stck_hgpr", "stck_lwpr", "acml_vol"]
        df[cols] = df[cols].apply(pd.to_numeric, errors="coerce")
        return df

    def daily_from_api(self, code, days=90):
        if code not in self.daily_cache:
            self.daily_cache[code] = self.api_daily(code, 100)
        df = self.daily_cache[code]
        if df is None:
            return None
        df = df[df.stck_bsop_date <= self.day].tail(days).reset_index(drop=True)
        return df if len(df) and df.stck_bsop_date.iloc[-1] == self.day else None

    def foreign_from_db(self, code, days=5):
        # 18:20에는 당일 데이터가 아직 DB에 없음 (수집은 21:00)
        rows = [r for r in self.window(code, days) if r["stck_bsop_date"] < self.day]
        values = [int(r["foreign_net_qty"]) for r in reversed(rows) if r["foreign_net_qty"] is not None]
        return (values, self.trend(values)) if len(values) >= 3 else ([], "unknown")

    def foreign_from_api(self, code, days=5):
        if code not in self.foreign_cache:
            data = self.api_foreign(
                "https://openapi.koreainvestment.com:9443/uapi/domestic-stock/v1/quotations/inquire-investor",
                {"fid_cond_mrkt_div_code": "J", "fid_input_iscd": code}, "FHKST01010900")
            self.foreign_cache[code] = (data or {}).get("output", [])
        self.api_used.add(code)
        values = [int(r["frgn_ntby_qty"]) for r in self.foreign_cache[code]
                  if r["stck_bsop_date"] <= self.day and r.get("frgn_ntby_qty")][:days]
        return values, self.trend(values)

    @staticmethod
    def trend(values):
        if len(values) < 3:
            return "unknown"
        ratio = sum(v > 0 for v in values) / len(values)
        return "steady_buying" if ratio == 1 else "accumulating" if ratio >= 0.6 else "mixed"


def main():
    parser = argparse.ArgumentParser(description="최근 추천 재현 및 검증")
    parser.add_argument("--days", type=int, default=5)
    parser.add_argument("--cost", type=float, default=0.23, help="왕복 거래비용 %%")
    parser.add_argument("--start", help="추천 시작일 YYYYMMDD")
    parser.add_argument("--end", help="추천 종료일 YYYYMMDD")
    parser.add_argument("--hold", type=int, help="보유 거래일 수 (생략하면 최근 종가까지)")
    args = parser.parse_args()

    analyzer = EnhancedStockAnalyzer()
    for handler in analyzer.logger.handlers[:]:  # 운영 로그에 섞이지 않게 함
        if isinstance(handler, logging.FileHandler):
            analyzer.logger.removeHandler(handler)
    logging.getLogger().setLevel(logging.WARNING)
    analyzer.logger.setLevel(logging.WARNING)

    fetcher = analyzer.data_fetcher
    today = datetime.now().strftime("%Y%m%d")
    first = datetime.strptime(args.start, "%Y%m%d") if args.start else datetime.now() - timedelta(days=args.days * 2 + 20)
    bench = fetch_prices(fetcher, BENCHMARK, first, datetime.now())
    past = bench.date[bench.date < today]
    if args.start:
        rec_days = list(past[(past >= args.start) & (past <= (args.end or today))])
    else:
        rec_days = list(past)[-args.days:]

    stocks = fetcher.get_top_200_stocks(top_n=300)  # main.py와 같은 대상
    replay = Replay(analyzer)

    picks, errors = [], 0
    for day in rec_days:
        replay.day = day
        analyzer.backtest_candidates = []
        for name, code in stocks.items():
            if not analyzer.analyze_stock(name, code):
                errors += 1
            time.sleep(0.01)
        ranked = sorted(analyzer.backtest_candidates, key=lambda c: c["score"], reverse=True)
        print(f"{day}: 조건 통과 후보 {len(ranked)}개", flush=True)
        for rank, c in enumerate(ranked, 1):
            picks.append({"date": day, "rank": rank, "code": c["code"], "name": c["name"],
                          "score": int(c["score"])})

    def trade(df, day):
        """다음 거래일 시가 매수 -> hold일째(또는 최근) 종가"""
        after = df[(df.date > day) & (df.open > 0)] if df is not None else []
        if len(after) < (args.hold or 1):
            return None
        if args.hold:
            after = after.head(args.hold)
        return after.date.iloc[0], after.open.iloc[0], after.date.iloc[-1], after.close.iloc[-1], len(after)

    # 비교용으로 대상 전 종목의 주가 조회
    start = datetime.strptime(rec_days[0], "%Y%m%d")
    prices = {code: fetch_prices(fetcher, code, start, datetime.now())
              for code in set(stocks.values()) | {p["code"] for p in picks}}

    average = {}  # 추천일별 대상 전 종목 평균 수익률 (거래비용 차감)
    for day in rec_days:
        trades = [trade(prices[code], day) for code in stocks.values()]
        returns = [(t[3] / t[1] - 1) * 100 - args.cost for t in trades if t]
        average[day] = sum(returns) / len(returns) if returns else float("nan")

    results = []
    for p in picks:
        mine, base = trade(prices[p["code"]], p["date"]), trade(bench, p["date"])
        if not mine or not base:
            continue
        ret = (mine[3] / mine[1] - 1) * 100 - args.cost
        market = (base[3] / base[1] - 1) * 100
        results.append({**p, "buy_date": mine[0], "buy": mine[1], "last_date": mine[2],
                        "last": mine[3], "held": mine[4], "return": round(ret, 2),
                        "market": round(market, 2), "excess": round(ret - market, 2),
                        "universe": round(average[p["date"]], 2)})

    print(f"\n분석 대상 {len(stocks)}종목, 분석 오류 {errors}건, 외국인 API 사용 {len(replay.api_used)}종목")
    if not results:
        print("평가할 추천이 없습니다.")
        return
    result = pd.DataFrame(results)
    result.to_csv(os.path.join(BASE_DIR, f"replay_{rec_days[0]}_{rec_days[-1]}.csv"), index=False, encoding="utf-8-sig")

    pd.set_option("display.unicode.east_asian_width", True)
    for label, group in (("저장 대상(일별 상위 5개)", result[result["rank"] <= 5]), ("조건 통과 전체", result)):
        print(f"\n=== {label} ===")
        for day, g in group.groupby("date"):
            print(f"{day} {len(g):>2}건 | 보유 {g.held.iloc[0]}일 | 수익 {(g['return'] > 0).sum()}건 | "
                  f"평균 {g['return'].mean():+.2f}% | 전종목 {g.universe.iloc[0]:+.2f}% | KODEX200 {g.market.mean():+.2f}%")
        print(f"합계 {len(group)}건 | 수익 비율 {(group['return'] > 0).mean() * 100:.1f}% | "
              f"평균 {group['return'].mean():+.2f}% | KODEX200 대비 {group.excess.mean():+.2f}%p | "
              f"전종목 평균 대비 {(group['return'] - group.universe).mean():+.2f}%p")
    if not args.start:
        print()
        print(result[result["rank"] <= 5][["date", "name", "code", "score", "buy", "last", "held", "return"]]
              .to_string(index=False))


if __name__ == "__main__":
    main()
