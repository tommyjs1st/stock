"""미국 주식 데이터 소스: S&P 1500(500·400·600) 구성 목록(위키백과), SEC EDGAR(거래소·CIK, XBRL 재무)

- index_constituents(): S&P 500/400/600 티커, 회사명, GICS 섹터·하위 산업, CIK (주 1회 data/sp500·400·600.csv 로 캐시)
- SecClient.ticker_exchange(): 티커 → (CIK, 거래소)  (www.sec.gov/files/company_tickers_exchange.json)
- SecClient.company_facts(cik): XBRL companyfacts JSON
- annual_rows(facts): 최근 N개 사업연도 연간 재무 (vi_us_fin_annual 컬럼)
- ttm_row(facts): 최근 4분기 지배주주 순이익 (vi_us_fin_ttm 컬럼)

SEC 는 요청 헤더 User-Agent 에 연락처를 요구합니다 (value/.env 의 SEC_USER_AGENT="이름 이메일").
초당 10회 제한이 있어 호출 사이에 쉬어 갑니다.
"""
from __future__ import annotations

import csv
import json
import os
import time
import zipfile
from email.utils import formatdate
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path

import requests

SP500_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
SEC_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
# 전체 회사 companyfacts 묶음 (SEC 가 매일 밤 갱신, 1GB 이상). 회사별 호출 대신 하루 1번 받아 필요한 CIK 만 읽음
SEC_BULK_URL = "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"
GENERIC_UA = "value-research-batch/1.0"

# GICS 'Financials' 중 금융업(부채비율 판단 제외)으로 보지 않는 하위 산업
NON_FIN_SUBIND = ("Transaction & Payment Processing Services", "Multi-Sector Holdings",
                  "Financial Exchanges & Data")


# ---------------------------------------------------------------------- S&P 1500 목록 (위키백과)
INDEX_PAGES = {  # 지수 이름 → 위키백과 구성 목록 주소, 정상 목록의 최소 행 수
    "S&P 500": (SP500_URL, 400),
    "S&P 400": ("https://en.wikipedia.org/wiki/List_of_S%26P_400_companies", 300),
    "S&P 600": ("https://en.wikipedia.org/wiki/List_of_S%26P_600_companies", 450),
}
INDEX_CACHE = {"S&P 500": "sp500.csv", "S&P 400": "sp400.csv", "S&P 600": "sp600.csv"}


class _TableParser(HTMLParser):
    """문서 안의 모든 표를 행(문자열 목록) 목록으로. 표 안의 표는 따로 모음"""

    def __init__(self):
        super().__init__()
        self.tables: list[dict] = []   # {"id": ..., "rows": [...]}
        self.stack: list[dict] = []    # 열려 있는 표
        self.row: list[str] | None = None
        self.cell: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            t = {"id": dict(attrs).get("id"), "rows": [], "row": None, "cell": None}
            self.stack.append(t)
            self.tables.append(t)
        elif self.stack:
            t = self.stack[-1]
            if tag == "tr":
                t["row"] = []
            elif tag in ("td", "th") and t["row"] is not None:
                t["cell"] = []

    def handle_endtag(self, tag):
        if not self.stack:
            return
        t = self.stack[-1]
        if tag == "table":
            self.stack.pop()
        elif tag in ("td", "th") and t["cell"] is not None and t["row"] is not None:
            t["row"].append(" ".join("".join(t["cell"]).split()))
            t["cell"] = None
        elif tag == "tr" and t["row"]:
            t["rows"].append(t["row"])
            t["row"] = None

    def handle_data(self, data):
        if self.stack and self.stack[-1]["cell"] is not None:
            self.stack[-1]["cell"].append(data)


def _pick_table(tables: list[dict]) -> list[list[str]]:
    """id="constituents" 표, 없으면 머리글에 Symbol·GICS Sector 가 있는 첫 표"""
    for t in tables:
        if t["id"] == "constituents" and t["rows"]:
            return t["rows"]
    for t in tables:
        if t["rows"]:
            head = " | ".join(t["rows"][0]).lower()
            if "symbol" in head and "gics sector" in head:
                return t["rows"]
    return []


def _fetch_index(index_name: str, user_agent: str) -> list[dict]:
    url, min_rows = INDEX_PAGES[index_name]
    res = requests.get(url, headers={"User-Agent": user_agent}, timeout=30)
    res.raise_for_status()
    p = _TableParser()
    p.feed(res.text)
    rows = _pick_table(p.tables)
    if not rows:
        raise RuntimeError(f"{index_name} 구성 종목 표를 찾지 못했습니다")
    head = [h.lower() for h in rows[0]]

    def col(*names, required=True):
        for name in names:
            for i, h in enumerate(head):
                if name in h:
                    return i
        if required:
            raise RuntimeError(f"{index_name} 표에 '{names[0]}' 열이 없습니다: {head}")
        return None

    i_sym, i_name = col("symbol", "ticker"), col("security", "company")
    i_sec, i_sub, i_cik = col("gics sector"), col("sub-industry", "sub industry"), col("cik", required=False)
    need = max(i for i in (i_sym, i_name, i_sec, i_sub) if i is not None)
    out = []
    for r in rows[1:]:
        if len(r) <= need:
            continue
        sym = r[i_sym].strip().upper()
        if not sym or not sym.replace(".", "").isalnum():
            continue
        cik = "".join(ch for ch in r[i_cik] if ch.isdigit()) if i_cik is not None and len(r) > i_cik else ""
        name = r[i_name]
        if "[" in name:  # 각주 표시 [2] 제거
            name = name.split("[")[0].strip()
        out.append({"ticker": sym, "name": name, "sector": r[i_sec], "sub_industry": r[i_sub],
                    "cik": cik.zfill(10) if cik else None, "index_name": index_name})
    if len(out) < min_rows:
        raise RuntimeError(f"{index_name} 목록이 너무 적습니다({len(out)}개)")
    return out


def index_constituents(index_name: str, cache: Path, user_agent: str, max_age_days: int = 7) -> list[dict]:
    """지수 구성 종목. 캐시가 max_age_days 보다 오래됐으면 다시 받고, 받기에 실패하면 캐시 사용"""
    fresh = cache.exists() and datetime.fromtimestamp(cache.stat().st_mtime) > datetime.now() - timedelta(days=max_age_days)
    if not fresh:
        try:
            rows = _fetch_index(index_name, user_agent)
            cache.parent.mkdir(parents=True, exist_ok=True)
            with open(cache, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                w.writeheader()
                w.writerows(rows)
            return rows
        except Exception:
            if not cache.exists():
                raise
    with open(cache, encoding="utf-8") as f:
        rows = [dict(r) for r in csv.DictReader(f)]
    for r in rows:  # 예전(S&P 500만 받던) 캐시에는 index_name 열이 없음
        r["index_name"] = r.get("index_name") or index_name
    return rows


def sp500_constituents(cache: Path, user_agent: str, max_age_days: int = 7) -> list[dict]:
    return index_constituents("S&P 500", cache, user_agent, max_age_days)


def is_financial(sector: str | None, sub_industry: str | None) -> int:
    return int((sector or "") == "Financials" and (sub_industry or "") not in NON_FIN_SUBIND)


# ---------------------------------------------------------------------- SEC
class SecClient:
    def __init__(self, user_agent: str | None = None, sleep_sec: float = 0.15):
        self.user_agent = user_agent or os.getenv("SEC_USER_AGENT") or ""
        if "@" not in self.user_agent:
            raise RuntimeError("value/.env 에 SEC_USER_AGENT=\"이름 이메일\" 을 적어 주세요 (SEC 요청 헤더 필수)")
        self.sleep_sec = sleep_sec
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": self.user_agent, "Accept-Encoding": "gzip, deflate"})
        self.calls = 0
        self.ticker_names: dict[str, str] = {}

    def get_json(self, url: str):
        for attempt in range(1, 4):
            res = self.session.get(url, timeout=60)
            self.calls += 1
            time.sleep(self.sleep_sec)
            if res.status_code == 404:
                return None
            if res.status_code in (429, 503) and attempt < 3:
                time.sleep(5 * attempt)
                continue
            res.raise_for_status()
            return res.json()
        return None

    def ticker_exchange(self) -> dict[str, tuple[str, str]]:
        """티커(점 표기, 예: BRK.B) → (CIK 10자리, 거래소 Nasdaq/NYSE/...)"""
        data = self.get_json(SEC_TICKERS_URL) or {}
        fields = data.get("fields") or []
        out = {}
        self.ticker_names = {}  # 티커 → SEC 등록 회사명 (13F 보유 종목처럼 목록 밖 종목의 이름용)
        for row in data.get("data") or []:
            r = dict(zip(fields, row))
            t = str(r.get("ticker") or "").upper().replace("-", ".")
            if t and t not in out:
                out[t] = (str(r.get("cik")).zfill(10), r.get("exchange") or "")
                self.ticker_names[t] = r.get("name") or t
        return out

    def get_bytes(self, url: str) -> bytes | None:
        """www.sec.gov/Archives 의 파일(공시 원문 XML 등). 404 면 None"""
        for attempt in range(1, 4):
            res = self.session.get(url, timeout=60)
            self.calls += 1
            time.sleep(self.sleep_sec)
            if res.status_code == 404:
                return None
            if res.status_code in (429, 503) and attempt < 3:
                time.sleep(5 * attempt)
                continue
            res.raise_for_status()
            return res.content
        return None

    def company_facts(self, cik: str) -> dict | None:
        return self.get_json(SEC_FACTS_URL.format(cik=str(cik).zfill(10)))


    def download_bulk(self, path: Path, max_age_hours: float = 20) -> str:
        """companyfacts.zip 을 path 에 내려받음 (요청 1번). 받은 지 max_age_hours 안이면 받지 않고,
        서버 파일이 바뀌지 않았으면(304) 그대로 씀. 받는 중에는 .part 파일에 쓰고 다 받은 뒤 바꿔치기"""
        if path.exists() and time.time() - path.stat().st_mtime < max_age_hours * 3600:
            return "최근에 받은 파일 사용"
        path.parent.mkdir(parents=True, exist_ok=True)
        headers = {"If-Modified-Since": formatdate(path.stat().st_mtime, usegmt=True)} if path.exists() else {}
        tmp = path.with_name(path.name + ".part")
        try:
            with self.session.get(SEC_BULK_URL, headers=headers, stream=True, timeout=(30, 600)) as res:
                self.calls += 1
                if res.status_code == 304:
                    os.utime(path)
                    return "SEC 묶음 변경 없음"
                res.raise_for_status()
                with open(tmp, "wb") as f:
                    for chunk in res.iter_content(chunk_size=1 << 20):
                        f.write(chunk)
            with zipfile.ZipFile(tmp) as z:  # 목차가 읽히는지(다 받았는지) 확인
                n = len(z.namelist())
            os.replace(tmp, path)
            return f"SEC 묶음 새로 받음 ({path.stat().st_size / 1e9:.2f}GB, {n:,}개 회사)"
        finally:
            if tmp.exists():
                tmp.unlink()


class BulkFacts:
    """내려받은 companyfacts.zip 에서 회사 하나씩 읽기 (전체를 풀지 않음)"""

    def __init__(self, path: Path):
        self.zip = zipfile.ZipFile(path)
        self.names = set(self.zip.namelist())

    def get(self, cik: str) -> dict | None:
        name = f"CIK{str(cik).zfill(10)}.json"
        if name not in self.names:
            return None
        return json.loads(self.zip.read(name))

    def close(self) -> None:
        self.zip.close()


# ---------------------------------------------------------------------- XBRL → 연간 재무
# 항목별 후보 태그 (앞쪽 우선, 해마다 태그가 바뀌는 회사가 있어 연도별로 첫 번째 값 사용)
FLOW_TAGS = {
    "revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet", "SalesRevenueGoodsNet",
                "RevenuesNetOfInterestExpense", "TotalRevenuesAndOtherIncome"],
    "operating_income": ["OperatingIncomeLoss"],
    "net_income": ["ProfitLoss", "NetIncomeLoss"],
    "net_income_owner": ["NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic", "ProfitLoss"],
    "operating_cf": ["NetCashProvidedByUsedInOperatingActivities",
                     "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
              "PaymentsForCapitalImprovements"],
}
PER_SHARE_TAGS = {
    "eps": ["EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted", "EarningsPerShareBasic"],
    "dps": ["CommonStockDividendsPerShareDeclared", "CommonStockDividendsPerShareCashPaid"],
}
INSTANT_TAGS = {
    "total_assets": ["Assets"],
    "total_liabilities": ["Liabilities"],
    "total_equity": ["StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "StockholdersEquity"],
    "equity_owner": ["StockholdersEquity"],
    "cash_equiv": ["CashAndCashEquivalentsAtCarryingValue", "CashAndDueFromBanks",
                   "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"],
    "short_fin_assets": ["ShortTermInvestments", "MarketableSecuritiesCurrent",
                         "AvailableForSaleSecuritiesDebtSecuritiesCurrent"],
    "short_borrowings": ["ShortTermBorrowings", "CommercialPaper", "DebtCurrent"],
    "current_ltd": ["LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"],
    "long_borrowings": ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations", "LongTermDebt"],
    "lease_liab": ["OperatingLeaseLiability"],
    "liab_and_equity": ["LiabilitiesAndStockholdersEquity"],
}
LEASE_PARTS = ["OperatingLeaseLiabilityCurrent", "OperatingLeaseLiabilityNoncurrent"]
SHARE_TAGS_DEI = ["EntityCommonStockSharesOutstanding"]
SHARE_TAGS_GAAP = ["WeightedAverageNumberOfDilutedSharesOutstanding", "WeightedAverageNumberOfSharesOutstandingBasic"]
ANNUAL_FORMS = ("10-K", "10-K/A", "10-KT", "20-F", "40-F")


def _d(s: str | None) -> date | None:
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def fiscal_year_of(end: date) -> int:
    """결산일 → 사업연도. 1월이나 2월 초(52·53주 결산 소매업 등)에 끝나면 전년도"""
    if end.month == 1 or (end.month == 2 and end.day <= 10):
        return end.year - 1
    return end.year


def _units(facts: dict, tag: str, taxonomy: str = "us-gaap") -> list[dict]:
    node = (facts.get("facts", {}).get(taxonomy, {}) or {}).get(tag)
    if not node:
        return []
    units = node.get("units", {})
    for u in ("USD", "USD/shares", "shares"):
        if u in units:
            return units[u]
    return []


def _latest_by_key(items, key) -> dict:
    """같은 기간의 값이 여러 번 보고되면 가장 늦게 제출된(정정·재작성 반영) 값"""
    out: dict = {}
    for it in items:
        k = key(it)
        if k is None:
            continue
        if k not in out or (it.get("filed") or "") > (out[k].get("filed") or ""):
            out[k] = it
    return out


def _annual_flows(facts: dict, tag: str) -> dict[date, dict]:
    """10-K 연간(약 1년 기간) 값, 결산일별"""
    def key(it):
        s, e = _d(it.get("start")), _d(it.get("end"))
        if not s or not e or it.get("form") not in ANNUAL_FORMS:
            return None
        return e if 340 <= (e - s).days <= 390 else None
    return _latest_by_key(_units(facts, tag), key)


def _instants(facts: dict, tag: str, taxonomy: str = "us-gaap") -> dict[date, dict]:
    def key(it):
        return _d(it.get("end")) if not it.get("start") else None
    return _latest_by_key(_units(facts, tag, taxonomy), key)


def _near(values: dict[date, dict], end: date, days: int = 7):
    """결산일과 며칠 차이 나는 값까지 허용 (52·53주 결산)"""
    if end in values:
        return values[end]
    best = None
    for d, it in values.items():
        diff = abs((d - end).days)
        if diff <= days and (best is None or diff < best[0]):
            best = (diff, it)
    return best[1] if best else None


def _pick(facts: dict, tags: list[str], end: date, kind: str, cache: dict):
    for tag in tags:
        ck = (kind, tag)
        if ck not in cache:
            cache[ck] = _annual_flows(facts, tag) if kind == "flow" else _instants(facts, tag)
        it = _near(cache[ck], end)
        if it is not None and it.get("val") is not None:
            return it
    return None


def _pct(a, b):
    if a is None or b in (None, 0) or b < 0:
        return None
    v = round(a / b * 100, 2)
    return v if abs(v) < 1e6 else None  # 분모(자본·매출)가 아주 작아 비율이 터무니없이 큰 경우는 비움


def annual_rows(facts: dict, years: int = 5) -> list[dict]:
    """최근 years 개 사업연도 연간 재무 (vi_us_fin_annual 컬럼)"""
    cache: dict = {}
    # 결산일: 순이익·매출·영업CF 중 어느 하나라도 연간 값이 있는 날짜
    ends: dict[int, date] = {}
    for tag in FLOW_TAGS["net_income_owner"] + FLOW_TAGS["revenue"][:2] + FLOW_TAGS["operating_cf"][:1]:
        for e in _annual_flows(facts, tag):
            fy = fiscal_year_of(e)
            if fy not in ends or e > ends[fy]:
                ends[fy] = e
    if not ends:
        return []
    dei_shares = _instants(facts, SHARE_TAGS_DEI[0], "dei")
    rows = []
    for fy in sorted(ends)[-years:]:
        end = ends[fy]
        v: dict = {"fiscal_year": fy, "fs_div": "SEC", "period_end": end, "currency": "USD"}
        accn = None
        for col, tags in FLOW_TAGS.items():
            it = _pick(facts, tags, end, "flow", cache)
            v[col] = int(round(it["val"])) if it else None
            if it and col == "net_income_owner":
                accn = it.get("accn")
        for col, tags in PER_SHARE_TAGS.items():
            it = _pick(facts, tags, end, "flow", cache)
            v[col] = round(float(it["val"]), 4) if it else None
        for col, tags in INSTANT_TAGS.items():
            it = _pick(facts, tags, end, "inst", cache)
            v[col] = int(round(it["val"])) if it else None
        if v["lease_liab"] is None:
            parts = [_pick(facts, [t], end, "inst", cache) for t in LEASE_PARTS]
            if any(parts):
                v["lease_liab"] = int(sum(p["val"] for p in parts if p))
        if v["total_liabilities"] is None and v["liab_and_equity"] is not None and v["total_equity"] is not None:
            v["total_liabilities"] = v["liab_and_equity"] - v["total_equity"]
        v.pop("liab_and_equity")
        if v["equity_owner"] is None:
            v["equity_owner"] = v["total_equity"]
        if v["net_income_owner"] is None:
            v["net_income_owner"] = v["net_income"]
        v["capex"] = abs(v["capex"]) if v["capex"] is not None else None
        v["fcf"] = v["operating_cf"] - (v["capex"] or 0) if v["operating_cf"] is not None else None
        # 주식수: 결산 뒤 첫 10-K 표지의 발행주식수, 없으면 희석 가중평균
        shares = None
        cands = [(d, it) for d, it in dei_shares.items() if end <= d <= end + timedelta(days=120)]
        if cands:
            shares = min(cands)[1]["val"]
        else:
            it = _pick(facts, SHARE_TAGS_GAAP, end, "flow", cache)
            shares = it["val"] if it else None
        v["shares"] = int(shares) if shares else None
        v["bps"] = round(v["equity_owner"] / shares, 4) if v["equity_owner"] is not None and shares else None
        v["roe"] = _pct(v["net_income_owner"], v["equity_owner"])
        v["debt_ratio"] = _pct(v["total_liabilities"], v["total_equity"])
        rev = v["revenue"]
        v["op_margin"] = _pct(v["operating_income"], rev) if rev and rev > 0 else None
        v["net_margin"] = _pct(v["net_income"], rev) if rev and rev > 0 else None
        v["bonds"] = None
        v["rcept_no"] = accn
        rows.append(v)
    return rows


def ttm_row(facts: dict) -> dict | None:
    """최근 4분기 지배주주 순이익 = 직전 연간 + 올해 누적 - 전년 같은 기간 누적 (10-Q 누적값)"""
    tag = next((t for t in ("NetIncomeLoss", "ProfitLoss") if _units(facts, t)), None)
    if not tag:
        return None
    items = _units(facts, tag)
    annual = _annual_flows(facts, tag)
    if not annual:
        return None
    last_end = max(annual)
    last_annual = annual[last_end]["val"]
    # 10-Q 의 연초 누적값 (기간 80~300일, 시작일이 직전 결산 다음 날 근처)
    ytd = _latest_by_key(
        [it for it in items if it.get("form") in ("10-Q", "10-Q/A") and it.get("start")],
        lambda it: (_d(it["start"]), _d(it["end"])))
    best = None
    for (s, e), it in ytd.items():
        if not s or not e or e <= last_end:
            continue
        span = (e - s).days
        if not (80 <= span <= 300) or abs((s - last_end).days - 1) > 7:
            continue
        if best is None or e > best[1]:
            best = (s, e, it, span)
    if best is None:
        return {"bsns_year": fiscal_year_of(last_end), "quarter": 4, "fs_div": "SEC",
                "ytd_cur": None, "ytd_prev": None, "annual_prev": int(last_annual), "ni_ttm": int(last_annual)}
    s, e, it, span = best
    prev = None
    for (ps, pe), pit in ytd.items():
        if ps and pe and abs((e - pe).days - 365) <= 10 and abs((pe - ps).days - span) <= 10:
            prev = pit
            break
    if prev is None:
        return {"bsns_year": fiscal_year_of(last_end), "quarter": 4, "fs_div": "SEC",
                "ytd_cur": None, "ytd_prev": None, "annual_prev": int(last_annual), "ni_ttm": int(last_annual)}
    quarter = max(1, min(3, round(span / 91)))
    ni = last_annual + it["val"] - prev["val"]
    return {"bsns_year": fiscal_year_of(last_end) + 1, "quarter": quarter, "fs_div": "SEC",
            "ytd_cur": int(it["val"]), "ytd_prev": int(prev["val"]), "annual_prev": int(last_annual), "ni_ttm": int(ni)}


def latest_filed(facts: dict) -> str:
    """companyfacts 에 들어 있는 가장 최근 제출일 (새 공시 확인용)"""
    best = ""
    for tag in ("NetIncomeLoss", "Assets"):
        for it in _units(facts, tag):
            best = max(best, it.get("filed") or "")
    return best


def dumps_small(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)[:250]
