"""한국투자증권 해외주식 시세 (미국)

기존 KisClient(키·토큰·재시도)를 그대로 쓰고 해외 시세 조회만 더합니다.
- price_detail : 현재가상세 HHDFS76200200  → 종가, 시가총액, 상장주식수, PER, PBR, EPS, BPS
- daily_bars   : 기간별시세 HHDFS76240000  → [(날짜, 종가)] 일/주/월, 수정주가
- index_bars   : 해외지수 기간별 FHKST03030100 (N, SPX 등)
거래소코드: NYS(뉴욕), NAS(나스닥), AMS(아멕스)
"""
from __future__ import annotations

from datetime import date

from batch.brokers import KisClient, num

EXCD_BY_SEC = {"NYSE": "NYS", "Nasdaq": "NAS", "NASDAQ": "NAS", "NYSE American": "AMS", "NYSE Arca": "AMS",
               "CBOE": "AMS", "BATS": "AMS"}
MARKET_BY_EXCD = {"NYS": "NYSE", "NAS": "NASDAQ", "AMS": "AMEX"}


def symbol_variants(ticker: str) -> list[str]:
    """BRK.B 같은 클래스 주식 표기 후보 (한투 표기가 확실하지 않아 차례로 시도)"""
    if "." not in ticker:
        return [ticker]
    return [ticker.replace(".", "/"), ticker, ticker.replace(".", "-"), ticker.replace(".", "")]


def _ymd(s: str | None) -> date | None:
    if not s or len(s) < 8:
        return None
    try:
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    except ValueError:
        return None


class KisOverseasClient(KisClient):
    def price_detail(self, excd: str, symb: str) -> dict:
        data = self.get("/uapi/overseas-price/v1/quotations/price-detail", "HHDFS76200200",
                        {"AUTH": "", "EXCD": excd, "SYMB": symb})
        o = data.get("output") or {}
        last = num(o.get("last")) or num(o.get("base"))
        if not last:
            return {}
        return {
            "close": last,
            "market_cap": num(o.get("tomv")),
            "shares": num(o.get("shar")),
            "per": num(o.get("perx")),
            "pbr": num(o.get("pbrx")),
            "eps": num(o.get("epsx")),
            "bps": num(o.get("bpsx")),
            "currency": o.get("curr"),
        }

    def daily_bars(self, excd: str, symb: str, gubn: str, base: date | None = None) -> list[tuple[date, float]]:
        """gubn: 0 일, 1 주, 2 월. 기준일부터 과거로 최대 100개, 오래된 순"""
        data = self.get("/uapi/overseas-price/v1/quotations/dailyprice", "HHDFS76240000", {
            "AUTH": "", "EXCD": excd, "SYMB": symb, "GUBN": gubn,
            "BYMD": base.strftime("%Y%m%d") if base else "", "MODP": "1",  # 1: 수정주가
        })
        bars = []
        for row in data.get("output2") or []:
            d, close = _ymd(row.get("xymd")), num(row.get("clos"))
            if d and close:
                bars.append((d, close))
        return sorted(bars)

    def index_bars(self, index_code: str, start: date, end: date, period: str) -> list[tuple[date, float]]:
        """해외지수 기간별 시세. index_code: SPX(S&P 500), COMP(나스닥) 등. period: D/W/M"""
        data = self.get("/uapi/overseas-price/v1/quotations/inquire-daily-chartprice", "FHKST03030100", {
            "FID_COND_MRKT_DIV_CODE": "N",
            "FID_INPUT_ISCD": index_code,
            "FID_INPUT_DATE_1": start.strftime("%Y%m%d"),
            "FID_INPUT_DATE_2": end.strftime("%Y%m%d"),
            "FID_PERIOD_DIV_CODE": period,
        })
        bars = []
        for row in data.get("output2") or []:
            d, close = _ymd(row.get("stck_bsop_date")), num(row.get("ovrs_nmix_prpr"))
            if d and close:
                bars.append((d, close))
        return sorted(bars)
