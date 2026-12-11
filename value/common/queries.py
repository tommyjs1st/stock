"""화면에서 쓰는 조회 함수 (분석·추천 화면 공용)"""
from datetime import date, timedelta

import numpy as np
import pandas as pd

from .db import read_df
from .region import KR, Region, get as get_region


def latest_daily(days_back: int = 14, region: Region | str = KR) -> pd.DataFrame:
    """종목별 가장 최근 일별 지표 + 마스터"""
    r = get_region(region)
    extra = ", d.per_kis, d.pbr_kis, m.index_name" if r.key == "us" else ""  # 미국: 한투 PER·PBR 참고 열, 소속 지수
    since = date.today() - timedelta(days=days_back)
    return read_df(
        f"""
        SELECT m.stock_code, m.stock_name, m.market, m.is_financial, m.sector_name,
               d.base_date, d.close_price, d.market_cap, d.per, d.pbr, d.eps, d.bps, d.div_yield,
               d.ret_1m, d.ret_1y, d.ret_3y{extra}
        FROM {r.master} m
        JOIN {r.daily} d ON d.stock_code = m.stock_code
        JOIN (SELECT stock_code, MAX(base_date) AS bd FROM {r.daily}
              WHERE base_date >= %s GROUP BY stock_code) x
          ON x.stock_code = d.stock_code AND x.bd = d.base_date
        WHERE m.is_active = 1
        """,
        (since,),
    )


def fin_annual(years: int = 5, stock_code: str | None = None, region: Region | str = KR) -> pd.DataFrame:
    first_year = date.today().year - 1 - years
    sql = f"SELECT * FROM {get_region(region).fin} WHERE fiscal_year > %s"
    params = [first_year]
    if stock_code:
        sql += " AND stock_code = %s"
        params.append(stock_code)
    df = read_df(sql + " ORDER BY stock_code, fiscal_year", params)
    if df.empty:  # 재무가 아직 없으면(예: 미국 SEC 수집 전) 컬럼만 있는 빈 표
        return pd.DataFrame(columns=["stock_code", "fiscal_year"])
    return df


def fin_summary(fin: pd.DataFrame) -> pd.DataFrame:
    """종목별 최근 연도 값 + 5년 요약(ROE 평균/최저, FCF 흑자 연수, 매출 CAGR)"""
    if fin.empty:
        return pd.DataFrame(columns=["stock_code"])
    fin = fin.sort_values(["stock_code", "fiscal_year"])
    num_cols = ["roe", "debt_ratio", "op_margin", "operating_cf", "fcf", "revenue", "eps", "net_income_owner"]
    fin[num_cols] = fin[num_cols].apply(pd.to_numeric, errors="coerce")
    # 액면분할·병합 이후에도 맞도록 현재 주식수 기준 EPS 사용 (eps_adj 가 아직 없으면 원래 값)
    eps_adj = pd.to_numeric(fin["eps_adj"], errors="coerce") if "eps_adj" in fin else pd.Series(np.nan, index=fin.index)
    fin["eps_cur"] = eps_adj.fillna(fin["eps"])
    if "currency" not in fin:
        fin["currency"] = None

    latest = fin.groupby("stock_code").tail(1).set_index("stock_code")
    g = fin.groupby("stock_code")
    summary = pd.DataFrame({
        "fin_year": latest["fiscal_year"],
        "roe": latest["roe"],
        "debt_ratio": latest["debt_ratio"],
        "op_margin": latest["op_margin"],
        "operating_cf": latest["operating_cf"],
        "fcf": latest["fcf"],
        "eps_annual": latest["eps_cur"],
        "fin_currency": latest["currency"],
        "ni_annual": latest["net_income_owner"],
        "roe_avg": g["roe"].mean().round(2),
        "roe_min": g["roe"].min(),
        "fcf_plus_years": g["fcf"].apply(lambda s: int((s > 0).sum())),
        "fin_years": g["fiscal_year"].count(),
        "revenue_cagr": g.apply(_cagr, include_groups=False),
    })
    return summary.reset_index()


def _cagr(df: pd.DataFrame):
    rev = df.dropna(subset=["revenue"])
    if len(rev) < 2:
        return np.nan
    first, last = rev.iloc[0], rev.iloc[-1]
    n = int(last["fiscal_year"] - first["fiscal_year"])
    if n <= 0 or first["revenue"] <= 0 or last["revenue"] <= 0:
        return np.nan
    return round(((last["revenue"] / first["revenue"]) ** (1 / n) - 1) * 100, 2)


def analysis_table(region: Region | str = KR) -> pd.DataFrame:
    r = get_region(region)
    daily = latest_daily(region=r)
    if daily.empty:
        return daily
    df = daily.merge(fin_summary(fin_annual(region=r)), on="stock_code", how="left")
    # *_eok 열: 국내는 억원, 미국은 백만 달러 (region.money_div)
    for col in ["close_price", "market_cap", "per", "pbr", "div_yield", "ret_1m", "ret_1y", "ret_3y",
                *[c for c in ("per_kis", "pbr_kis") if c in df]]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["market_cap_eok"] = (df["market_cap"] / r.money_div).round(0)
    df["operating_cf_eok"] = (pd.to_numeric(df.get("operating_cf"), errors="coerce") / r.money_div).round(0)
    df["fcf_eok"] = (pd.to_numeric(df.get("fcf"), errors="coerce") / r.money_div).round(0)
    df["is_financial"] = df["is_financial"].fillna(0).astype(bool)
    # 외화(USD·CNY 등) 재무제표 회사: 원화 금액·EPS 가 아니므로 금액 지표는 비우고 PER 은 키움 값 사용
    cur = df["fin_currency"] if "fin_currency" in df else pd.Series(None, index=df.index)
    df["is_fx"] = cur.notna() & (cur.astype(str).str.upper() != r.currency)
    fx_blank = ["operating_cf", "fcf", "operating_cf_eok", "fcf_eok", "ni_annual", "eps_annual"]
    df.loc[df["is_fx"], [c for c in fx_blank if c in df]] = np.nan
    df = add_valuation(df, region=r)
    fx = df["is_fx"]
    df.loc[fx, "per_annual"] = df.loc[fx, "per"]
    df.loc[fx, "per_ttm"] = np.nan
    df.loc[fx, "per_vs_sector"] = ((_safe_div(df["per_annual"], df["sector_per"]) - 1) * 100).where(
        df["per_annual"] > 0).round(1)[fx]
    return df.sort_values("market_cap", ascending=False)


def fin_ttm(region: Region | str = KR) -> pd.DataFrame:
    df = read_df(f"SELECT stock_code, bsns_year AS ttm_year, quarter AS ttm_quarter, ni_ttm FROM {get_region(region).ttm}")
    return df if not df.empty else pd.DataFrame(columns=["stock_code", "ttm_year", "ttm_quarter", "ni_ttm"])


def index_returns(region: Region | str = KR) -> pd.DataFrame:
    """시장별 가장 최근 지수 수익률"""
    t = get_region(region).index
    return read_df(
        f"""
        SELECT i.market, i.base_date, i.ret_1m, i.ret_1y, i.ret_3y FROM {t} i
        JOIN (SELECT market, MAX(base_date) AS bd FROM {t} GROUP BY market) x
          ON x.market = i.market AND x.bd = i.base_date
        """
    )


def _safe_div(a: pd.Series, b: pd.Series) -> pd.Series:
    b = b.where(b != 0)
    return a / b


def add_valuation(df: pd.DataFrame, min_peers: int = 3, region: Region | str = KR) -> pd.DataFrame:
    """PER(연결)·PER(TTM)·업종 PER·시장/업종 대비 상대수익률

    - per_annual  : 종가 / 최근 사업연도 연결 EPS
    - per_ttm     : 시가총액 / 최근 4분기 지배주주 순이익
    - sector_per  : 업종 시가총액 합 / 업종 지배주주 순이익 합 (최근 사업연도, 흑자 기업만, 흑자 기업 3곳 이상인 업종)
    - per_vs_sector: (per_annual / sector_per - 1) * 100 (%, 음수면 업종보다 저평가)
    - rel_mkt_*   : 종목 수익률 - 소속 시장 지수 수익률 (%p, 미국은 모두 S&P 500 지수와 비교)
    - rel_sec_*   : 종목 수익률 - 같은 업종 종목 수익률 중앙값 (%p, 업종 종목 3곳 이상)
    """
    r = get_region(region)
    for c in ("eps_annual", "ni_annual"):
        df[c] = pd.to_numeric(df.get(c), errors="coerce")
    df["per_annual"] = _safe_div(df["close_price"], df["eps_annual"]).round(2)

    try:
        ttm = fin_ttm(r)
    except Exception:  # 테이블이 아직 없을 때
        ttm = pd.DataFrame(columns=["stock_code", "ttm_year", "ttm_quarter", "ni_ttm"])
    df = df.merge(ttm, on="stock_code", how="left")
    df["ni_ttm"] = pd.to_numeric(df["ni_ttm"], errors="coerce")
    df["per_ttm"] = _safe_div(df["market_cap"], df["ni_ttm"]).round(2)

    prof = df[(df["ni_annual"] > 0) & df["market_cap"].notna() & df["sector_name"].notna()]
    g = prof.groupby("sector_name").agg(cap=("market_cap", "sum"), ni=("ni_annual", "sum"), n=("stock_code", "count"))
    g = g[g["n"] >= min_peers]
    sector_per = (g["cap"] / g["ni"]).round(2)
    df["sector_per"] = df["sector_name"].map(sector_per)
    df["per_vs_sector"] = ((_safe_div(df["per_annual"], df["sector_per"]) - 1) * 100).where(df["per_annual"] > 0).round(1)

    try:
        idx = index_returns(r).set_index("market")
    except Exception:
        idx = pd.DataFrame()
    mkt_key = df["market"] if r.index_market is None else pd.Series(r.index_market, index=df.index)
    for p in ("1m", "1y", "3y"):
        col = f"ret_{p}"
        mkt = mkt_key.map(pd.to_numeric(idx[col], errors="coerce")) if col in idx else np.nan
        df[f"rel_mkt_{p}"] = (df[col] - mkt).round(2)
        peers = df.groupby("sector_name")[col]
        med = peers.transform("median").where(peers.transform("count") >= min_peers)
        df[f"rel_sec_{p}"] = (df[col] - med).round(2)
    return df


def batch_history(limit: int = 10) -> pd.DataFrame:
    return read_df(
        "SELECT batch_name, started_at, finished_at, status, total_cnt, success_cnt, fail_cnt, message "
        "FROM vi_batch_log ORDER BY id DESC LIMIT %s",
        (limit,),
    )
