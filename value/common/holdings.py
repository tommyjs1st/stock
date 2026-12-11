"""13F 보유 종목 조회 (버핏 보유 종목 화면·미국 수집 대상 공용)

한 분기에 원래 보고서(13F-HR)와 정정(13F-HR/A)이 여러 개 있을 수 있어 다음처럼 합칩니다.
- 가장 늦게 낸 원래 보고서 또는 '다시 작성(RESTATEMENT)' 정정을 기준으로 삼고
- 그 뒤에 낸 '보유 종목 추가(NEW HOLDINGS)' 정정의 종목을 더합니다(비공개로 늦게 공개한 종목).
"""
from __future__ import annotations

import pandas as pd

from .db import read_df

BUFFETT_CIK = "0001067983"  # Berkshire Hathaway Inc


def _filings(cik: str) -> pd.DataFrame:
    try:
        return read_df("SELECT * FROM vi_us_13f_filing WHERE cik=%s ORDER BY period_end, filed_date, accession",
                       (str(cik).zfill(10),))
    except Exception as e:  # 테이블이 아직 없으면(1146) 빈 표
        if getattr(e, "args", None) and e.args[0] == 1146:
            return pd.DataFrame()
        raise


def periods(cik: str = BUFFETT_CIK) -> list:
    f = _filings(cik)
    return [] if f.empty else sorted(f["period_end"].unique(), reverse=True)


def _accessions_for(f: pd.DataFrame) -> list[str]:
    """한 분기의 보고서들 중 합쳐서 볼 접수번호들"""
    f = f.sort_values(["filed_date", "accession"])
    base_idx = None
    for i, r in enumerate(f.itertuples()):
        if r.form_type == "13F-HR" or (str(r.amendment_type or "").upper().startswith("RESTATE")):
            base_idx = i
    if base_idx is None:
        return list(f["accession"])
    rows = list(f.itertuples())
    acc = [rows[base_idx].accession]
    acc += [r.accession for r in rows[base_idx + 1:] if "NEW" in str(r.amendment_type or "").upper()]
    return acc


def period_holdings(cik: str = BUFFETT_CIK, period=None) -> tuple[pd.DataFrame, dict]:
    """분기 보유 종목 (CUSIP·풋콜별 합계 + 티커). period 가 없으면 최근 분기.
    반환: (DataFrame[cusip, put_call, issuer_name, title_of_class, share_type, shares, value_usd, stock_code],
           {"period": ..., "filed": ..., "accessions": [...]})"""
    f = _filings(cik)
    cols = ["cusip", "put_call", "issuer_name", "title_of_class", "share_type", "shares", "value_usd", "stock_code"]
    if f.empty:
        return pd.DataFrame(columns=cols), {}
    if period is None:
        period = f["period_end"].max()
    fp = f[f["period_end"] == period]
    if fp.empty:
        return pd.DataFrame(columns=cols), {}
    acc = _accessions_for(fp)
    marks = ",".join(["%s"] * len(acc))
    h = read_df(f"""SELECT h.cusip, h.put_call, MAX(h.issuer_name) AS issuer_name, MAX(h.title_of_class) AS title_of_class,
                           MAX(h.share_type) AS share_type, SUM(h.shares) AS shares, SUM(h.value_usd) AS value_usd,
                           MAX(m.stock_code) AS stock_code
                    FROM vi_us_13f_holding h LEFT JOIN vi_us_cusip_map m ON m.cusip = h.cusip
                    WHERE h.accession IN ({marks})
                    GROUP BY h.cusip, h.put_call""", acc)
    if h.empty:
        h = pd.DataFrame(columns=cols)
    for c in ("shares", "value_usd"):
        h[c] = pd.to_numeric(h[c], errors="coerce")
    meta = {"period": period, "filed": fp[fp["accession"].isin(acc)]["filed_date"].max(), "accessions": acc,
            "filer_name": fp["filer_name"].dropna().iloc[-1] if fp["filer_name"].notna().any() else None}
    return h, meta


def holding_tickers(cik: str = BUFFETT_CIK) -> list[str]:
    """최근 두 분기 보유 종목의 티커 (수집 대상에 넣을 것). 옵션(풋·콜)은 뺌"""
    out: list[str] = []
    for p in periods(cik)[:2]:
        h, _ = period_holdings(cik, p)
        if not h.empty:
            h = h[(h["put_call"].fillna("") == "") & h["stock_code"].notna()]
            out += [t for t in h["stock_code"] if t not in out]
    return out
