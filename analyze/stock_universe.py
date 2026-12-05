"""
시가총액 상위 종목 목록 조회 (네이버 증권 JSON API)
"""
import time

import requests

API_URL = "https://m.stock.naver.com/api/stocks/marketValue/{market}"
PAGE_SIZE = 100


def fetch_market_stocks(market, limit=None, exclude_keywords=(), include_preferred=False):
    """한 시장의 종목을 시가총액 내림차순으로 조회

    Args:
        market: "KOSPI" 또는 "KOSDAQ"
        limit: 필요한 종목 수 (None이면 전체)
        exclude_keywords: 종목명에 포함되면 제외할 키워드
        include_preferred: 우선주 포함 여부

    Returns:
        list[dict]: code, name, market_cap(원), market

    Raises:
        requests.RequestException, KeyError, ValueError: 조회 또는 응답 형식 오류
    """
    stocks = []
    page = 1
    while limit is None or len(stocks) < limit:
        res = requests.get(
            API_URL.format(market=market),
            params={"page": page, "pageSize": PAGE_SIZE},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=10,
        )
        res.raise_for_status()
        items = res.json()["stocks"]
        if not items:
            break

        for item in items:
            # ETF, ETN 등은 제외
            if item.get("stockEndType") != "stock":
                continue
            # 우선주는 종목코드가 0으로 끝나지 않음
            if not include_preferred and not item["itemCode"].endswith("0"):
                continue
            name = item["stockName"]
            if any(keyword in name for keyword in exclude_keywords):
                continue
            stocks.append({
                "code": item["itemCode"],
                "name": name,
                "market_cap": int(item.get("marketValueRaw") or 0),
                "market": market,
            })

        page += 1
        time.sleep(0.2)

    return stocks[:limit]


def fetch_top_stocks(top_n, exclude_keywords=()):
    """코스피+코스닥 통합 시가총액 상위 top_n개 조회"""
    stocks = []
    for market in ("KOSPI", "KOSDAQ"):
        stocks += fetch_market_stocks(market, top_n, exclude_keywords)
    stocks.sort(key=lambda s: s["market_cap"], reverse=True)
    return stocks[:top_n]
