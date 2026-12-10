"""버핏식 종목 평가 규칙 (추천 배치와 추천 화면이 같이 사용)

1) compute_metrics(): 최근 일별 지표 + 최근 5년 연간 재무 → 종목별 판단 지표
2) evaluate(): 판단 지표 + 기준값 → 기준별 통과 여부, 0~100점 점수

점수 구성 (100점)
  좋은 회사인가(60): ROE 20, 부채비율 10, FCF 10, 영업이익률 10, EPS 성장 10
  싼 가격인가(40):   PER·PBR 20, 안전마진 20
내재가치는 FCF 를 기준으로 한 단순 할인 계산(DCF) 추정치이며 두 가지로 계산합니다.
  기본: 기준 FCF 를 성장률(EPS·매출·FCF 성장률 중 최저, 0~5%, 최근 1년 EPS 감소 시 0%)로 10년 성장
  보수: 같은 기준 FCF 에 성장률 0%
  기준 FCF = min(최근 3년 평균 FCF, 최근 1년 FCF)
두 값 모두 최근 사업연도 순현금(현금성자산+단기금융자산 − 차입금·사채·리스부채)을 더해 주당으로 나눕니다
(재무상태표 7개 항목이 모두 비어 있으면 미수집으로 보고 순현금 0).
안전마진 판정은 보수 값 기준이고, 기본 내재가치가 주가의 3배를 넘으면 '실적 꺾임 위험' 경고를 붙입니다.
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
    "max_growth": 0.05,         # 1~10년차 성장률 상한
    "years": 10,
    "oe_years": 3,              # FCF 평균을 낼 최근 연수
    "trap_ratio": 3.0,          # 기본 내재가치 / 주가 가 이 값을 넘으면 경고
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
               "revenue_cagr", "fcf_cagr", "oe_avg3", "oe_last", "recent_decline", "owner_earnings", "net_cash", "is_fx"]
CASH_COLS = ["cash_equiv", "short_fin_assets"]
DEBT_COLS = ["short_borrowings", "current_ltd", "long_borrowings", "bonds", "lease_liab"]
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
    roe, opm, fcf, rev = (_num(fin[c]) for c in ("roe", "op_margin", "fcf", "revenue"))
    # 액면분할·병합 뒤에도 맞도록 현재 주식수 기준 EPS(eps_adj) 우선, 없으면 원래 EPS
    eps = _num(fin["eps"])
    if "eps_adj" in fin:
        eps = _num(fin["eps_adj"]).fillna(eps)
    years = fin["fiscal_year"].astype(int)

    eps_valid = fin.assign(eps=eps).dropna(subset=["eps"])
    eps_diff = eps_valid["eps"].diff().dropna()
    rev_valid = fin.assign(revenue=rev).dropna(subset=["revenue"])

    def cagr_of(df: pd.DataFrame, col: str) -> float:
        if len(df) < 2:
            return np.nan
        return _cagr(df[col].iloc[0], df[col].iloc[-1], int(df["fiscal_year"].iloc[-1] - df["fiscal_year"].iloc[0]))

    fcf_valid = fin.assign(fcf=fcf).dropna(subset=["fcf"])
    oe = fcf_valid["fcf"].tail(DCF["oe_years"])
    oe_avg3 = oe.mean() if len(oe) else np.nan
    oe_last = oe.iloc[-1] if len(oe) else np.nan
    # 최근 1년 이익 감소: EPS 가 전년보다 줄었으면 성장률 0% 로 봄 (FCF 는 해마다 변동이 커서 제외)
    eps_drop = len(eps_valid) >= 2 and eps_valid["eps"].iloc[-1] < eps_valid["eps"].iloc[-2]
    # 순현금: 최근 사업연도 기말. 계정이 없으면(NULL) 0, 7개 모두 NULL 이면 미수집(NaN)
    last = fin.iloc[-1]
    # 최근 사업연도 재무제표 통화가 원화가 아니면(외화 재무제표) 금액 비교가 안 되므로 평가 제외
    cur = last.get("currency")
    is_fx = isinstance(cur, str) and cur.strip() != "" and cur.strip().upper() != "KRW"
    bs = {c: pd.to_numeric(last.get(c), errors="coerce") for c in CASH_COLS + DEBT_COLS}
    if all(pd.isna(v) for v in bs.values()):
        net_cash = np.nan
    else:
        net_cash = sum(0 if pd.isna(bs[c]) else bs[c] for c in CASH_COLS) \
            - sum(0 if pd.isna(bs[c]) else bs[c] for c in DEBT_COLS)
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
        "fcf_cagr": cagr_of(fcf_valid, "fcf"),
        "oe_avg3": oe_avg3,
        "oe_last": oe_last,
        "recent_decline": bool(eps_drop),
        "owner_earnings": np.nanmin([oe_avg3, oe_last]) if len(oe) else np.nan,
        "net_cash": net_cash,
        "is_fx": bool(is_fx),
    }


def intrinsic_value_per_share(owner_earnings: float, growth_pct: float, shares: float,
                              net_cash: float = 0.0) -> float:
    """기준 FCF 를 10년간 growth 로 늘리고 할인율로 깎은 값 + 영구가치 + 순현금, 주당 환산
    (FCF 가 0 이하이면 현금만으로 가치를 매기지 않고 NaN)"""
    if not (owner_earnings and owner_earnings > 0 and shares and shares > 0):
        return np.nan
    r, tg, n = DCF["discount_rate"], DCF["terminal_growth"], DCF["years"]
    g = 0.0 if pd.isna(growth_pct) else min(max(growth_pct / 100, 0.0), DCF["max_growth"])
    pv = sum(owner_earnings * (1 + g) ** t / (1 + r) ** t for t in range(1, n + 1))
    terminal = owner_earnings * (1 + g) ** n * (1 + tg) / (r - tg) / (1 + r) ** n
    nc = 0.0 if pd.isna(net_cash) else net_cash
    return max(pv + terminal + nc, 0.0) / shares  # 순차입금이 더 크면 0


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
    df["is_fx"] = df["is_fx"].fillna(False).astype(bool)

    # 성장률: EPS·매출·FCF CAGR 중 가장 낮은 값, 0~5% 로 제한, 최근 이익 감소면 0%
    growth = df[["eps_cagr", "revenue_cagr", "fcf_cagr"]].min(axis=1, skipna=True)
    growth = growth.clip(lower=0, upper=DCF["max_growth"] * 100)
    df["recent_decline"] = df["recent_decline"].fillna(False).astype(bool)
    df["growth_rate"] = growth.where(~df["recent_decline"], 0.0)
    df["intrinsic_value"] = [  # 기본
        intrinsic_value_per_share(oe, g, sh, nc)
        for oe, g, sh, nc in zip(df["owner_earnings"], df["growth_rate"], df["listed_shares"], df["net_cash"])
    ]
    df["intrinsic_value_cons"] = [  # 보수 (성장 0%)
        intrinsic_value_per_share(oe, 0.0, sh, nc)
        for oe, sh, nc in zip(df["owner_earnings"], df["listed_shares"], df["net_cash"])
    ]
    price = df["close_price"]
    iv, ivc = df["intrinsic_value"], df["intrinsic_value_cons"]
    df["margin_of_safety_base"] = np.where(iv > 0, (1 - price / iv) * 100, np.nan)
    df["margin_of_safety"] = np.where(ivc > 0, (1 - price / ivc) * 100, np.nan)  # 판정용(보수)
    df["value_trap_warn"] = (iv > price * DCF["trap_ratio"]).fillna(False)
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
    reason[df["is_fx"]] = "외화 재무제표"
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
