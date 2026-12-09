"""네이버 증권 API (종목 목록, 현재 지표, 과거 종가)

analyze/stock_universe.py, analyze/fundamental_collector.py 에서 쓰던 엔드포인트를 그대로 사용합니다.
"""
import ast
import re
import time
from datetime import date, datetime, timedelta

import requests

HEADERS = {"User-Agent": "Mozilla/5.0"}
LIST_URL = "https://m.stock.naver.com/api/stocks/marketValue/{market}"
STOCK_URL = "https://m.stock.naver.com/api/stock/{code}/{path}"
CHART_URL = "https://api.finance.naver.com/siseJson.naver"


class NaverClient:
    def __init__(self, sleep_sec: float = 0.15, retry: int = 3):
        self.sleep_sec = sleep_sec
        self.retry = retry
        self.session = requests.Session()
        self.session.headers.update(HEADERS)

    def _get(self, url: str, params=None) -> requests.Response:
        for attempt in range(1, self.retry + 1):
            try:
                res = self.session.get(url, params=params, timeout=10)
                res.raise_for_status()
                time.sleep(self.sleep_sec)
                return res
            except requests.RequestException:
                if attempt >= self.retry:
                    raise
                time.sleep(attempt)

    # ------------------------------------------------------------------ 종목 목록
    def list_stocks(self, market: str, exclude_keywords=(), include_preferred=False) -> list[dict]:
        """시가총액 내림차순 전 종목 (ETF/ETN 제외)"""
        stocks, page = [], 1
        while True:
            items = self._get(LIST_URL.format(market=market), {"page": page, "pageSize": 100}).json().get("stocks") or []
            if not items:
                break
            for item in items:
                if item.get("stockEndType") != "stock":
                    continue
                code = item["itemCode"]
                if not include_preferred and not code.endswith("0"):
                    continue
                name = item["stockName"]
                if any(k in name for k in exclude_keywords):
                    continue
                stocks.append({
                    "code": code,
                    "name": name,
                    "market": market,
                    "market_cap": int(item.get("marketValueRaw") or 0),
                    "close_price": to_float(item.get("closePrice")),
                })
            page += 1
        return stocks

    # ------------------------------------------------------------------ 현재 지표
    def current_metrics(self, code: str) -> dict:
        """PER, PBR, EPS, BPS, 배당수익률, 최근 종가와 거래일"""
        data = self._get(STOCK_URL.format(code=code, path="integration")).json()
        infos = {i.get("code"): i.get("value") for i in data.get("totalInfos") or []}
        deals = data.get("dealTrendInfos") or []
        latest = deals[0] if deals else {}
        return {
            "per": to_float(infos.get("per")),
            "pbr": to_float(infos.get("pbr")),
            "eps": to_float(infos.get("eps")),
            "bps": to_float(infos.get("bps")),
            "div_yield": to_float(infos.get("dividendYieldRatio")),
            "close_price": to_float(latest.get("closePrice")),
            "base_date": parse_date(latest.get("bizdate")),
        }

    # ------------------------------------------------------------------ 과거 종가
    def close_history(self, code: str, start: date, end: date) -> list[tuple[date, float]]:
        """[(날짜, 수정종가)] 오래된 순"""
        params = {
            "symbol": code,
            "requestType": 1,
            "startTime": start.strftime("%Y%m%d"),
            "endTime": end.strftime("%Y%m%d"),
            "timeframe": "day",
        }
        text = self._get(CHART_URL, params).text.strip()
        rows = ast.literal_eval(text.replace("\n", "").replace("\t", ""))
        result = []
        for row in rows[1:]:  # 첫 줄은 헤더
            d = parse_date(str(row[0]).strip())
            if d and row[4]:
                result.append((d, float(row[4])))
        return result


def returns_from_history(history: list[tuple[date, float]]) -> dict:
    """최근 종가 대비 1개월/1년/3년 수익률(%)"""
    if not history:
        return {"ret_1m": None, "ret_1y": None, "ret_3y": None}
    last_date, last_close = history[-1]

    def ret(days: int):
        target = last_date - timedelta(days=days)
        past = [c for d, c in history if d <= target]
        if not past or history[0][0] > target + timedelta(days=7):
            return None  # 상장 기간이 짧아 비교 불가
        return round((last_close / past[-1] - 1) * 100, 2)

    return {"ret_1m": ret(30), "ret_1y": ret(365), "ret_3y": ret(365 * 3)}


def to_float(text) -> float | None:
    """"1,234.5배", "3.2%" 같은 문자열을 숫자로 (없으면 None)"""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    cleaned = re.sub(r"[,%배원\s]", "", str(text))
    if cleaned in ("", "-", "N/A"):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_date(text) -> date | None:
    if not text:
        return None
    digits = re.sub(r"\D", "", str(text))[:8]
    try:
        return datetime.strptime(digits, "%Y%m%d").date()
    except ValueError:
        return None
