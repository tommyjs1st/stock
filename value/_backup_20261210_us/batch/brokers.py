"""한국투자증권(KIS)·키움 REST API 래퍼

키와 토큰은 기존 analyze 폴더의 클라이언트와 같은 파일을 사용합니다.
- 키움: analyze/config.yaml 의 kiwoom 키, analyze/kiwoom_token.json (KiwoomAPIClient.get_access_token 로직 그대로)
  ※ 키움은 새 토큰 발급 시 이전 토큰이 무효가 되므로, 저장된 토큰이 서버에서 유효하면 그대로 재사용합니다.
- 한투: analyze/.env 의 KIS_APP_KEY/SECRET, RESTAPI/token.json (KISAPIClient.load_token 로직 그대로)
"""
import os
import sys
import time
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

import requests
import yaml
from dotenv import load_dotenv

from common.config import BASE_DIR

ANALYZE_DIR = (BASE_DIR.parent / "analyze").resolve()
RESTAPI_DIR = BASE_DIR.parent.resolve()


@contextmanager
def _in_analyze_dir():
    """기존 클라이언트는 상대경로(config.yaml, token 파일)를 쓰므로 analyze 폴더에서 실행"""
    prev = os.getcwd()
    os.chdir(ANALYZE_DIR)
    if str(ANALYZE_DIR) not in sys.path:
        sys.path.append(str(ANALYZE_DIR))
    try:
        yield
    finally:
        os.chdir(prev)


def num(text) -> float | None:
    """"+70,000", "-1.5", "" 같은 문자열을 숫자로"""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    s = str(text).replace(",", "").strip()
    if s in ("", "-", "+"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


# ====================================================================== 키움
class KiwoomClient:
    def __init__(self, sleep_sec: float = 0.25):
        with _in_analyze_dir():
            from kiwoom_api_client import KiwoomAPIClient  # analyze/kiwoom_api_client.py
            self._client = KiwoomAPIClient("config.yaml")
            self._token = self._client.get_access_token()
        self.base_url = self._client.base_url
        self.sleep_sec = sleep_sec
        self.session = requests.Session()

    def _refresh_token(self):
        with _in_analyze_dir():
            self._client.access_token = None
            self._client.last_token_time = None
            self._token = self._client.get_access_token()

    def request(self, path: str, api_id: str, body: dict, cont_key: str | None = None) -> tuple[dict, dict]:
        """(응답 JSON, 응답 헤더)"""
        for attempt in range(1, 4):
            headers = {
                "Content-Type": "application/json;charset=UTF-8",
                "authorization": f"Bearer {self._token}",
                "api-id": api_id,
            }
            if cont_key:
                headers.update({"cont-yn": "Y", "next-key": cont_key})
            try:
                res = self.session.post(f"{self.base_url}{path}", headers=headers, json=body, timeout=30)
                time.sleep(self.sleep_sec)
                if res.status_code == 429:  # 호출 제한
                    time.sleep(2 * attempt)
                    continue
                res.raise_for_status()
                data = res.json()
                msg = str(data.get("return_msg", ""))
                if "8005" in msg or "Token이 유효하지" in msg:
                    self._refresh_token()
                    continue
                if data.get("return_code") not in (0, None):
                    raise RuntimeError(f"키움 {api_id} 오류: {data.get('return_code')} {msg}")
                return data, res.headers
            except requests.RequestException:
                if attempt >= 3:
                    raise
                time.sleep(attempt)
        raise RuntimeError(f"키움 {api_id} 요청 실패")

    def stock_list(self, market: str) -> list[dict]:
        """ka10099 종목정보 리스트. market: KOSPI(0) / KOSDAQ(10)"""
        mrkt_tp = {"KOSPI": "0", "KOSDAQ": "10"}[market]
        items, cont = [], None
        while True:
            data, headers = self.request("/api/dostk/stkinfo", "ka10099", {"mrkt_tp": mrkt_tp}, cont)
            items += data.get("list") or []
            if headers.get("cont-yn") == "Y" and headers.get("next-key"):
                cont = headers["next-key"]
            else:
                break
        return items

    def basic_info(self, code: str) -> dict:
        """ka10001 주식기본정보"""
        data, _ = self.request("/api/dostk/stkinfo", "ka10001", {"stk_cd": code})
        return data


# ====================================================================== 한국투자증권
class KisClient:
    def __init__(self, sleep_sec: float = 0.1):
        load_dotenv(ANALYZE_DIR / ".env")
        load_dotenv(RESTAPI_DIR / ".env")
        with open(ANALYZE_DIR / "config.yaml", encoding="utf-8") as f:
            kis_cfg = (yaml.safe_load(f) or {}).get("kis", {})
        self.base_url = kis_cfg.get("base_url") or os.getenv("KIS_ACCESS_URL") or "https://openapi.koreainvestment.com:9443"
        self.custtype = os.getenv("KIS_CUSTTYPE") or "P"
        with _in_analyze_dir():
            from kis_api_client import KISAPIClient  # analyze/kis_api_client.py
            self._client = KISAPIClient()
            self._client.token_file = str(RESTAPI_DIR / "token.json")
            self._client.load_keys()
        self.sleep_sec = sleep_sec
        self.session = requests.Session()

    def get(self, path: str, tr_id: str, params: dict) -> dict:
        for attempt in range(1, 4):
            headers = {
                "Content-Type": "application/json",
                "authorization": f"Bearer {self._client.load_token()}",
                "appkey": self._client.app_key,
                "appsecret": self._client.app_secret,
                "tr_id": tr_id,
                "custtype": self.custtype,
            }
            try:
                res = self.session.get(f"{self.base_url}{path}", headers=headers, params=params, timeout=15)
                time.sleep(self.sleep_sec)
                if res.status_code >= 500 and attempt < 3:  # 초당 호출 초과 등
                    time.sleep(attempt)
                    continue
                res.raise_for_status()
                data = res.json()
                if data.get("rt_cd") != "0":
                    msg = data.get("msg1", "")
                    if "초당" in msg and attempt < 3:
                        time.sleep(1)
                        continue
                    raise RuntimeError(f"한투 {tr_id} 오류: {data.get('msg_cd')} {msg}")
                return data
            except requests.RequestException:
                if attempt >= 3:
                    raise
                time.sleep(attempt)
        raise RuntimeError(f"한투 {tr_id} 요청 실패")

    def price_bars(self, code: str, start: date, end: date, period: str) -> list[tuple[date, float]]:
        """기간별 시세(FHKST03010100, 수정주가). period: D/W/M. [(날짜, 종가)] 오래된 순, 최대 100개"""
        data = self.get("/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice", "FHKST03010100", {
            "fid_cond_mrkt_div_code": "J",
            "fid_input_iscd": code,
            "fid_input_date_1": start.strftime("%Y%m%d"),
            "fid_input_date_2": end.strftime("%Y%m%d"),
            "fid_period_div_code": period,
            "fid_org_adj_prc": "0",  # 0: 수정주가
        })
        bars = []
        for row in data.get("output2") or []:
            d, close = row.get("stck_bsop_date"), num(row.get("stck_clpr"))
            if d and close:
                bars.append((date(int(d[:4]), int(d[4:6]), int(d[6:8])), close))
        return sorted(bars)

    def index_bars(self, index_code: str, start: date, end: date, period: str) -> list[tuple[date, float]]:
        """업종지수 기간별 시세(FHKUP03500100). index_code: 0001 코스피, 1001 코스닥. [(날짜, 지수)] 오래된 순"""
        data = self.get("/uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice", "FHKUP03500100", {
            "FID_COND_MRKT_DIV_CODE": "U",
            "FID_INPUT_ISCD": index_code,
            "FID_INPUT_DATE_1": start.strftime("%Y%m%d"),
            "FID_INPUT_DATE_2": end.strftime("%Y%m%d"),
            "FID_PERIOD_DIV_CODE": period,
        })
        bars = []
        for row in data.get("output2") or []:
            d = row.get("stck_bsop_date")
            close = num(row.get("bstp_nmix_prpr"))
            if d and close:
                bars.append((date(int(d[:4]), int(d[4:6]), int(d[6:8])), close))
        if not bars and data.get("output2"):
            raise RuntimeError(f"지수 응답 형식 확인 필요: {list(data['output2'][0].keys())}")
        return sorted(bars)

    def finance(self, code: str, kind: str) -> list[dict]:
        """연간 재무 (kind: balance-sheet / income-statement / financial-ratio). 최근 결산이 앞쪽"""
        tr = {"balance-sheet": "FHKST66430100", "income-statement": "FHKST66430200",
              "financial-ratio": "FHKST66430300"}[kind]
        data = self.get(f"/uapi/domestic-stock/v1/finance/{kind}", tr, {
            "FID_DIV_CLS_CODE": "0",  # 0: 연간, 1: 분기
            "fid_cond_mrkt_div_code": "J",
            "fid_input_iscd": code,
        })
        return data.get("output") or []


def returns(last_close: float | None, daily: list[tuple[date, float]], monthly: list[tuple[date, float]], today: date) -> dict:
    """1개월(일봉), 1년·3년(월봉) 수익률(%)"""
    def ret(bars, target, tolerance_days):
        past = [c for d, c in bars if d <= target]
        if not last_close or not past or bars[0][0] > target + timedelta(days=tolerance_days):
            return None
        return round((last_close / past[-1] - 1) * 100, 2)

    return {
        "ret_1m": ret(daily, today - timedelta(days=30), 7),
        "ret_1y": ret(monthly, today - timedelta(days=365), 31),
        "ret_3y": ret(monthly, today - timedelta(days=365 * 3), 31),
    }
