"""OpenDART API (고유번호, 기업개황, 단일회사 전체 재무제표)"""
import io
import time
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

import requests

BASE = "https://opendart.fss.or.kr/api"
ANNUAL_REPORT = "11011"  # 사업보고서


class DartLimitReached(Exception):
    """오늘 호출 상한 도달"""


class DartClient:
    def __init__(self, api_key: str, sleep_sec: float = 0.1, call_limit: int = 9000):
        self.api_key = api_key
        self.sleep_sec = sleep_sec
        self.call_limit = call_limit
        self.calls = 0
        self.session = requests.Session()

    def _get(self, path: str, params: dict) -> requests.Response:
        if self.calls >= self.call_limit:
            raise DartLimitReached(f"DART 호출 상한 {self.call_limit}회 도달")
        self.calls += 1
        for attempt in range(1, 4):
            try:
                res = self.session.get(f"{BASE}/{path}", params={"crtfc_key": self.api_key, **params}, timeout=30)
                res.raise_for_status()
                time.sleep(self.sleep_sec)
                return res
            except requests.RequestException:
                if attempt >= 3:
                    raise
                time.sleep(attempt * 2)

    def _json(self, path: str, params: dict) -> dict:
        data = self._get(path, params).json()
        status = data.get("status")
        if status == "020":  # 사용한도 초과
            raise DartLimitReached(data.get("message", "DART 사용한도 초과"))
        if status not in ("000", "013"):  # 013 = 조회된 데이터 없음
            raise RuntimeError(f"DART 오류 {status}: {data.get('message')}")
        return data

    # ------------------------------------------------------------------ 고유번호
    def corp_codes(self, cache_path: Path, max_age_days: int = 7) -> dict[str, str]:
        """{종목코드: DART 고유번호}  (zip 파일을 data/ 에 캐시)"""
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        fresh = cache_path.exists() and (
            datetime.now() - datetime.fromtimestamp(cache_path.stat().st_mtime) < timedelta(days=max_age_days)
        )
        if not fresh:
            content = self._get("corpCode.xml", {}).content
            if not content.startswith(b"PK"):
                raise RuntimeError(f"DART 고유번호 파일 다운로드 실패: {content[:200]!r}")
            cache_path.write_bytes(content)

        with zipfile.ZipFile(io.BytesIO(cache_path.read_bytes())) as zf:
            root = ET.fromstring(zf.read(zf.namelist()[0]))
        mapping = {}
        for item in root.iter("list"):
            stock_code = (item.findtext("stock_code") or "").strip()
            if stock_code:
                mapping[stock_code] = item.findtext("corp_code").strip()
        return mapping

    # ------------------------------------------------------------------ 기업개황
    def company(self, corp_code: str) -> dict:
        data = self._json("company.json", {"corp_code": corp_code})
        acc_mt = (data.get("acc_mt") or "").strip()
        return {
            "induty_code": (data.get("induty_code") or "").strip() or None,
            "fiscal_month": int(acc_mt) if acc_mt.isdigit() else None,
        }

    # ------------------------------------------------------------------ 연간 재무
    def annual_statement(self, corp_code: str, year: int) -> tuple[str, list[dict]] | None:
        """사업보고서 전체 재무제표. 연결(CFS) 우선, 없으면 별도(OFS). 없으면 None"""
        for fs_div in ("CFS", "OFS"):
            data = self._json("fnlttSinglAcntAll.json", {
                "corp_code": corp_code,
                "bsns_year": str(year),
                "reprt_code": ANNUAL_REPORT,
                "fs_div": fs_div,
            })
            if data.get("status") == "000" and data.get("list"):
                return fs_div, data["list"]
        return None


    # ------------------------------------------------------------------ 분기 재무 (TTM 용)
    def periodic_statement(self, corp_code: str, year: int, reprt_code: str) -> tuple[str, list[dict]] | None:
        """분기·반기·사업보고서 전체 재무제표. reprt_code: 11013(1분기) 11012(반기) 11014(3분기) 11011(사업)"""
        for fs_div in ("CFS", "OFS"):
            data = self._json("fnlttSinglAcntAll.json", {
                "corp_code": corp_code, "bsns_year": str(year), "reprt_code": reprt_code, "fs_div": fs_div,
            })
            if data.get("status") == "000" and data.get("list"):
                return fs_div, data["list"]
        return None

    # ------------------------------------------------------------------ 배당
    def dividend_per_share(self, corp_code: str, year: int) -> float | None:
        """사업보고서 배당에 관한 사항: 보통주 주당 현금배당금(원)"""
        data = self._json("alotMatter.json", {"corp_code": corp_code, "bsns_year": str(year), "reprt_code": ANNUAL_REPORT})
        for row in data.get("list") or []:
            se = _norm(row.get("se"))
            kind = _norm(row.get("stock_knd"))
            if se.startswith("주당현금배당금") and kind in ("", "보통주", "-"):
                v = _amount(row.get("thstrm"))
                if v is not None:
                    return v
        return None


# ---------------------------------------------------------------------- 계정 추출
# (재무제표 구분, IFRS 계정 ID 후보, 계정명 후보)
ACCOUNTS = {
    "revenue": (("IS", "CIS"), ["ifrs-full_Revenue", "ifrs_Revenue"], ["매출액", "수익(매출액)", "영업수익", "매출"]),
    "operating_income": (("IS", "CIS"), ["dart_OperatingIncomeLoss"], ["영업이익", "영업이익(손실)"]),
    "net_income": (("IS", "CIS"), ["ifrs-full_ProfitLoss", "ifrs_ProfitLoss"], ["당기순이익", "당기순이익(손실)", "연결당기순이익"]),
    "net_income_owner": (("IS", "CIS"), ["ifrs-full_ProfitLossAttributableToOwnersOfParent"], []),
    "total_assets": (("BS",), ["ifrs-full_Assets", "ifrs_Assets"], ["자산총계"]),
    "total_liabilities": (("BS",), ["ifrs-full_Liabilities", "ifrs_Liabilities"], ["부채총계"]),
    "total_equity": (("BS",), ["ifrs-full_Equity", "ifrs_Equity"], ["자본총계"]),
    "equity_owner": (("BS",), ["ifrs-full_EquityAttributableToOwnersOfParent"], []),
    "operating_cf": (("CF",), ["ifrs-full_CashFlowsFromUsedInOperatingActivities"], ["영업활동현금흐름", "영업활동으로인한현금흐름"]),
    "capex": (("CF",), ["ifrs-full_PurchaseOfPropertyPlantAndEquipment"], ["유형자산의취득", "유형자산취득"]),
    # 기본주당이익이 없고 계속영업 기본주당이익만 있는 회사(예: NAVER 2021~2023)는 그 값 사용
    "eps": (("IS", "CIS"), ["ifrs-full_BasicEarningsLossPerShare", "ifrs-full_BasicEarningsLossPerShareFromContinuingOperations"],
            ["기본주당이익", "기본주당이익(손실)", "기본주당순이익"]),
}


# 재무상태표 현금·차입금 (순현금 계산용, 원 단위 기말 잔액). (IFRS 계정 ID 후보, 계정명 후보)
BS_ITEMS = {
    "cash_equiv": (["ifrs-full_CashAndCashEquivalents", "ifrs_CashAndCashEquivalents"], ["현금및현금성자산", "현금및현금등가물"]),
    "short_fin_assets": (["dart_ShortTermDepositsNotClassifiedAsCashEquivalents",
                          "ifrs-full_ShorttermDepositsNotClassifiedAsCashEquivalents"],
                         ["단기금융상품", "단기금융자산", "단기투자자산"]),
    # 유동 '차입금'을 한 줄로 쓰는 회사(예: SK하이닉스)는 CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings
    "short_borrowings": (["ifrs-full_ShorttermBorrowings", "ifrs_ShorttermBorrowings",
                          "ifrs-full_CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings"], ["단기차입금"]),
    "long_borrowings": (["ifrs-full_LongtermBorrowings", "dart_LongTermBorrowingsGross",
                         "ifrs-full_NoncurrentPortionOfNoncurrentLoansReceived"], ["장기차입금"]),
    "bonds": (["dart_BondsIssued", "ifrs-full_BondsIssued", "ifrs-full_NoncurrentPortionOfNoncurrentBondsIssued"], ["사채"]),
}
# 여러 줄을 더하는 항목: 각 묶음에서 하나씩 찾아 합계 (모두 없으면 NULL)
BS_SUMS = {
    "current_ltd": [
        (["ifrs-full_CurrentPortionOfLongtermBorrowings", "dart_CurrentPortionOfLongTermBorrowings"],
         ["유동성장기부채", "유동성장기차입금"]),
        (["dart_CurrentPortionOfBonds", "ifrs-full_CurrentPortionOfNoncurrentBondsIssued"], ["유동성사채"]),
    ],
    "lease_liab": [
        (["ifrs-full_CurrentLeaseLiabilities"], ["유동리스부채", "단기리스부채"]),
        (["ifrs-full_NoncurrentLeaseLiabilities"], ["비유동리스부채", "장기리스부채"]),
    ],
}
BS_COLUMNS = [*BS_ITEMS, *BS_SUMS]


def _amount(text) -> float | None:
    if text is None:
        return None
    s = str(text).replace(",", "").strip()
    if s in ("", "-"):
        return None
    negative = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if negative else v


def _norm(name: str) -> str:
    return "".join((name or "").split())


def _find(rows: list[dict], sj_divs, ids, names) -> float | None:
    for sj in sj_divs:
        candidates = [r for r in rows if r.get("sj_div") == sj]
        for acc_id in ids:  # 1순위: IFRS 계정 ID (목록 순서대로)
            for r in candidates:
                if r.get("account_id") == acc_id:
                    v = _amount(r.get("thstrm_amount"))
                    if v is not None:
                        return v
        norm_names = [_norm(n) for n in names]
        for r in candidates:  # 2순위: 계정명
            if _norm(r.get("account_nm")) in norm_names:
                v = _amount(r.get("thstrm_amount"))
                if v is not None:
                    return v
    return None


def _sum_named(rows: list[dict], ids, names) -> float | None:
    """재무상태표에서 계정 ID 또는 계정명이 맞는 줄을 모두 더함 (유동·비유동에 같은 이름이 있는 경우)"""
    norm_names = {_norm(n) for n in names}
    vals = [_amount(r.get("thstrm_amount")) for r in rows
            if r.get("sj_div") == "BS" and (r.get("account_id") in ids or _norm(r.get("account_nm")) in norm_names)]
    vals = [v for v in vals if v is not None]
    return sum(vals) if vals else None


def parse_balance(rows: list[dict]) -> dict:
    """재무상태표 현금·차입금 항목 (원, 정수). 없으면 None"""
    v = {key: _find(rows, ("BS",), ids, names) for key, (ids, names) in BS_ITEMS.items()}
    for key, parts in BS_SUMS.items():
        found = [_find(rows, ("BS",), ids, names) for ids, names in parts]
        found = [x for x in found if x is not None]
        v[key] = sum(found) if found else None
    if v["lease_liab"] is None:  # 유동/비유동 구분 없이 '리스부채'로만 표시한 회사
        v["lease_liab"] = _sum_named(rows, ["ifrs-full_LeaseLiabilities"], ["리스부채"])
    return {k: (int(x) if x is not None else None) for k, x in v.items()}


def _pct(num, den) -> float | None:
    if num is None or not den:
        return None
    return round(num / den * 100, 2)


def parse_statement(rows: list[dict]) -> dict:
    """DART 재무제표 행 목록 → 지표 dict"""
    v = {key: _find(rows, *spec) for key, spec in ACCOUNTS.items()}
    if v["net_income_owner"] is None:
        v["net_income_owner"] = v["net_income"]
    if v["equity_owner"] is None:
        v["equity_owner"] = v["total_equity"]
    if v["capex"] is not None:
        v["capex"] = abs(v["capex"])
    v["fcf"] = v["operating_cf"] - (v["capex"] or 0) if v["operating_cf"] is not None else None

    equity_owner = v["equity_owner"] if v["equity_owner"] and v["equity_owner"] > 0 else None
    equity = v["total_equity"] if v["total_equity"] and v["total_equity"] > 0 else None
    v["roe"] = _pct(v["net_income_owner"], equity_owner)
    v["debt_ratio"] = _pct(v["total_liabilities"], equity)
    v["op_margin"] = _pct(v["operating_income"], v["revenue"])
    v["net_margin"] = _pct(v["net_income"], v["revenue"])

    for key in ("revenue", "operating_income", "net_income", "net_income_owner", "total_assets",
                "total_liabilities", "total_equity", "equity_owner", "operating_cf", "capex", "fcf"):
        if v[key] is not None:
            v[key] = int(v[key])
    v.update(parse_balance(rows))
    v["currency"] = ((rows[0].get("currency") or "").strip().upper() or None) if rows else None
    v["rcept_no"] = rows[0].get("rcept_no") if rows else None
    return v


QUARTER_REPORT = {1: "11013", 2: "11012", 3: "11014"}


def owner_ytd(rows: list[dict]) -> tuple[float | None, float | None]:
    """분기 보고서에서 (올해 누적, 전년 같은 기간 누적) 지배주주 순이익. 없으면 당기순이익"""
    def pick(ids):
        for sj in ("IS", "CIS"):
            for r in rows:
                if r.get("sj_div") == sj and r.get("account_id") in ids:
                    cur = _amount(r.get("thstrm_add_amount")) if r.get("thstrm_add_amount") not in (None, "") else None
                    if cur is None:
                        cur = _amount(r.get("thstrm_amount"))
                    prev = _amount(r.get("frmtrm_add_amount")) if r.get("frmtrm_add_amount") not in (None, "") else None
                    if prev is None:
                        prev = _amount(r.get("frmtrm_amount"))
                    if cur is not None:
                        return cur, prev
        return None
    found = pick(["ifrs-full_ProfitLossAttributableToOwnersOfParent"]) or pick(["ifrs-full_ProfitLoss", "ifrs_ProfitLoss"])
    return found if found else (None, None)
