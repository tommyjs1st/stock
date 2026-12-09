"""버핏식 종목 평가 규칙 (추천 배치와 추천 화면이 같이 사용)

1) compute_metrics(): 최근 일별 지표 + 최근 5년 연간 재무 → 종목별 판단 지표
2) evaluate(): 판단 지표 + 기준값 → 기준별 통과 여부, 0~100점 점수

점수 구성 (100점)
  좋은 회사인가(60): ROE 20, 부채비율 10, FCF 10, 영업이익률 10, EPS 성장 10
  싼 가격인가(40):   PER·PBR 20, 안전마진 20
내재가치는 최근 3년 평균 FCF 를 기준으로 한 단순 할인 계산(DCF) 추정치입니다.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

DEFAULT_CRITERIA: dict = {
    "roe_avg_min": 15.0,        # ROE 5년 평균 하한(%)
    "roe_each_min": 10.0,       # ROE 매년 하한(%)
    "debt_ratio_max": 100.0,    # 부채비율 상한(%)
    "fcf_plus_all": True,       # FCF 가 모든 해에 플러스
    "op_margin_min": 10.0,      # 영업이익률 평균 하한(%), 매년 하한은 이 값의 절반
    "eps_up_ratio_min": 0.6,    # EPS 가 전년보다 늘어난 해의 비율 하한
    "per_max": 15.0,
    "pbr_max": 1.5,
    "per_pbr_max": 22.5,        # PER·PBR 둘 중 하나를 넘어도 곱이 이 값 이하이면 통과
    "mos_min": 25.0,            # 안전마진 하한(%)
    "min_fin_years": 3,         # 판단에 필요한 최소 재무 연수
    "exclude_financial": True,  # 금융업 제외
}

DCF = {
    "discount_rate": 0.10,      # 할인율
    "terminal_growth": 0.025,   # 11년차 이후 영구 성장률
    "max_growth": 0.08,         # 1~10년차 성장률 상한
    "years": 10,
    "oe_years": 3,              # FCF 평균을 낼 최근 연수
}

CRITERIA_LABELS = {
    "pass_roe": "ROE",
    "pass_debt": "부채비율",
    "pass_fcf": "FCF",
    "pass_margin": "영업이익률",
    "pass_eps": "EPS 성장",
    "pass_price": "PER·PBR",
    "pass_mos": "안전마진",
}
METRIC_COLS = ["fin_years", "fin_last_year", "roe_avg", "roe_min", "debt_ratio", "fcf_plus_years",
               "fcf_years", "op_margin_avg", "op_margin_min", "eps_cagr", "eps_up_ratio",
               "revenue_cagr", "owner_earnings"]
QUALITY_KEYS = ["pass_roe", "pass_debt", "pass_fcf", "pass_margin", "pass_eps"]
VALUE_KEYS = ["pass_price", "pass_mos"]


# ---------------------------------------------------------------------- 지표 계산
def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


def _cagr(first: float, last: float, years: int) -> float:
    if years <= 0 or not (first > 0 and last > 0):
        return np.nan
    return ((last / first) ** (1 / years) - 1) * 100


def _stock_metrics(fin: pd.DataFrame) -> dict:
    fin = fin.sort_values("fiscal_year")
    roe, opm, fcf, eps, rev = (_num(fin[c]) for c in ("roe", "op_margin", "fcf", "eps", "revenue"))
    years = fin["fiscal_year"].astype(int)

    eps_valid = fin.assign(eps=eps).dropna(subset=["eps"])
    eps_diff = eps_valid["eps"].diff().dropna()
    rev_valid = fin.assign(revenue=rev).dropna(subset=["revenue"])

    def cagr_of(df: pd.DataFrame, col: str) -> float:
        if len(df) < 2:
            return np.nan
        return _cagr(df[col].iloc[0], df[col].iloc[-1], int(df["fiscal_year"].iloc[-1] - df["fiscal_year"].iloc[0]))

    oe = fcf.dropna().tail(DCF["oe_years"])
    return {
        "fin_years": int(years.nunique()),
        "fin_last_year": int(years.max()),
        "roe_avg": roe.mean(),
        "roe_min": roe.min(),
        "debt_ratio": _num(fin["debt_ratio"]).iloc[-1],
        "fcf_plus_years": int((fcf > 0).sum()),
        "fcf_years": int(fcf.notna().sum()),
        "op_margin_avg": opm.mean(),
        "op_margin_min": opm.min(),
        "eps_cagr": cagr_of(eps_valid, "eps"),
        "eps_up_ratio": (eps_diff > 0).mean() if len(eps_diff) else np.nan,
        "revenue_cagr": cagr_of(rev_valid, "revenue"),
        "owner_earnings": oe.mean() if len(oe) else np.nan,
    }


def intrinsic_value_per_share(owner_earnings: float, growth_pct: float, shares: float) -> float:
    """최근 평균 FCF 를 10년간 growth 로 늘리고 할인율로 깎은 값 + 영구가치, 주당 환산"""
    if not (owner_earnings and owner_earnings > 0 and shares and shares > 0):
        return np.nan
    r, tg, n = DCF["discount_rate"], DCF["terminal_growth"], DCF["years"]
    g = 0.0 if pd.isna(growth_pct) else min(max(growth_pct / 100, 0.0), DCF["max_growth"])
    pv = sum(owner_earnings * (1 + g) ** t / (1 + r) ** t for t in range(1, n + 1))
    terminal = owner_earnings * (1 + g) ** n * (1 + tg) / (r - tg) / (1 + r) ** n
    return (pv + terminal) / shares


def compute_metrics(daily: pd.DataFrame, fin: pd.DataFrame) -> pd.DataFrame:
    """daily: queries.latest_daily() 결과(+ listed_shares), fin: queries.fin_annual() 결과"""
    rows = [{"stock_code": code, **_stock_metrics(g)} for code, g in fin.groupby("stock_code")]
    m = pd.DataFrame(rows) if rows else pd.DataFrame(columns=["stock_code", *METRIC_COLS])

    cols = ["stock_code", "stock_name", "market", "is_financial", "base_date",
            "close_price", "market_cap", "listed_shares", "per", "pbr"]
    d = daily[[c for c in cols if c in daily.columns]].copy()
    for c in ("close_price", "market_cap", "listed_shares", "per", "pbr"):
        if c in d:
            d[c] = _num(d[c])
    if "listed_shares" not in d or d["listed_shares"].isna().all():
        d["listed_shares"] = d["market_cap"] / d["close_price"]

    df = d.merge(m, on="stock_code", how="left")
    df["is_financial"] = df["is_financial"].fillna(0).astype(int).astype(bool)

    # 성장률은 EPS·매출 CAGR 중 낮은 값(보수적), 0~8% 로 제한
    growth = df[["eps_cagr", "revenue_cagr"]].min(axis=1, skipna=True)
    df["growth_rate"] = growth.clip(lower=0, upper=DCF["max_growth"] * 100)
    df["intrinsic_value"] = [
        intrinsic_value_per_share(oe, g, sh)
        for oe, g, sh in zip(df["owner_earnings"], df["growth_rate"], df["listed_shares"])
    ]
    iv = df["intrinsic_value"]
    df["margin_of_safety"] = np.where(iv > 0, (1 - df["close_price"] / iv) * 100, np.nan)
    df["per_pbr"] = np.where((df["per"] > 0) & (df["pbr"] > 0), df["per"] * df["pbr"], np.nan)
    return df


# ---------------------------------------------------------------------- 평가
def _lin(x: pd.Series, lo: float, hi: float) -> pd.Series:
    """lo 이하 0, hi 이상 1, 사이는 직선 (hi < lo 이면 반대 방향)"""
    if hi == lo:
        return (x >= hi).astype(float)
    return ((x - lo) / (hi - lo)).clip(0, 1).fillna(0)


def evaluate(metrics: pd.DataFrame, criteria: dict | None = None) -> pd.DataFrame:
    c = {**DEFAULT_CRITERIA, **(criteria or {})}
    df = metrics.copy()

    # 제외 사유
    reason = pd.Series("", index=df.index)
    reason[df["fin_years"].fillna(0) < c["min_fin_years"]] = f"재무 {c['min_fin_years']}년 미만"
    if c["exclude_financial"]:
        reason[df["is_financial"]] = "금융업"
    df["excluded_reason"] = reason.where(reason != "", None)

    # 기준별 통과
    margin_each = c["op_margin_min"] / 2
    df["pass_roe"] = (df["roe_avg"] >= c["roe_avg_min"]) & (df["roe_min"] >= c["roe_each_min"])
    df["pass_debt"] = df["debt_ratio"] <= c["debt_ratio_max"]
    if c["fcf_plus_all"]:
        df["pass_fcf"] = (df["fcf_years"] > 0) & (df["fcf_plus_years"] == df["fcf_years"])
    else:
        df["pass_fcf"] = df["fcf_plus_years"] >= df["fcf_years"] - 1
    df["pass_margin"] = (df["op_margin_avg"] >= c["op_margin_min"]) & (df["op_margin_min"] >= margin_each)
    df["pass_eps"] = (df["eps_up_ratio"] >= c["eps_up_ratio_min"]) & (df["eps_cagr"] > 0)
    per_ok = df["per"].between(0, c["per_max"], inclusive="right")
    pbr_ok = df["pbr"].between(0, c["pbr_max"], inclusive="right")
    df["pass_price"] = (per_ok & pbr_ok) | (df["per_pbr"] <= c["per_pbr_max"])
    df["pass_mos"] = df["margin_of_safety"] >= c["mos_min"]
    for k in CRITERIA_LABELS:
        df[k] = df[k].fillna(False).astype(bool)

    # 부분 점수 (기준 근처면 일부 점수)
    s_roe = 0.7 * _lin(df["roe_avg"], 5, c["roe_avg_min"]) + 0.3 * _lin(df["roe_min"], 0, c["roe_each_min"])
    s_debt = _lin(df["debt_ratio"], c["debt_ratio_max"] * 2, c["debt_ratio_max"])
    s_fcf = (df["fcf_plus_years"] / df["fcf_years"].replace(0, np.nan)).fillna(0)
    s_margin = 0.7 * _lin(df["op_margin_avg"], 0, c["op_margin_min"]) + 0.3 * _lin(df["op_margin_min"], 0, margin_each)
    s_eps = 0.5 * df["eps_up_ratio"].fillna(0) + 0.5 * _lin(df["eps_cagr"], 0, 10)
    s_price = _lin(df["per_pbr"], c["per_pbr_max"] * 2, c["per_pbr_max"])
    s_mos = _lin(df["margin_of_safety"], 0, c["mos_min"] * 2)

    df["quality_score"] = (20 * s_roe + 10 * s_debt + 10 * s_fcf + 10 * s_margin + 10 * s_eps).round(1)
    df["value_score"] = (20 * s_price + 20 * s_mos).round(1)
    df["total_score"] = (df["quality_score"] + df["value_score"]).round(1)
    df["pass_count"] = df[list(CRITERIA_LABELS)].sum(axis=1).astype(int)
    df["is_recommended"] = df[list(CRITERIA_LABELS)].all(axis=1) & df["excluded_reason"].isna()

    excluded = df["excluded_reason"].notna()
    df.loc[excluded, ["quality_score", "value_score", "total_score"]] = np.nan
    return df
