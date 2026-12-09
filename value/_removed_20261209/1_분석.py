"""분석 화면: 종목별 가치투자 지표 표"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd
import streamlit as st

from common.queries import analysis_table, fin_annual

st.set_page_config(page_title="분석 | 가치투자", page_icon="📊", layout="wide")
st.title("분석")


@st.cache_data(ttl=600, show_spinner="DB에서 불러오는 중...")
def load() -> pd.DataFrame:
    return analysis_table()


@st.cache_data(ttl=600)
def load_fin(code: str) -> pd.DataFrame:
    return fin_annual(5, code)


try:
    df = load()
except Exception as e:
    st.error(f"DB 조회 실패: {e}")
    st.stop()

if df.empty:
    st.info("데이터가 없습니다. 배치(`./run_batch.sh`)를 먼저 실행해 주세요.")
    st.stop()

base_date = pd.to_datetime(df["base_date"]).max().date()
st.caption(f"시세 기준일 {base_date} · 시세·PER·PBR 키움, 재무 한투, 현금흐름·배당 DART · 금액 단위 억원")

# ---------------------------------------------------------------- 필터
with st.sidebar:
    st.header("필터")
    keyword = st.text_input("종목명/코드 검색")
    markets = st.multiselect("시장", ["KOSPI", "KOSDAQ"], default=["KOSPI", "KOSDAQ"])
    sectors = st.multiselect("업종", sorted(df["sector_name"].dropna().unique()))
    exclude_fin = st.checkbox("금융업 제외", value=False,
                              help="은행·보험·증권은 부채비율, FCF 해석이 달라 따로 보는 것이 좋습니다.")
    min_cap = st.number_input("시가총액 최소(억원)", min_value=0, value=0, step=500)
    per_max = st.number_input("PER 최대 (0이면 제한 없음)", min_value=0.0, value=0.0, step=1.0)
    pbr_max = st.number_input("PBR 최대 (0이면 제한 없음)", min_value=0.0, value=0.0, step=0.1)
    roe_min = st.number_input("최근 ROE 최소(%)", value=-100.0, step=1.0)
    debt_max = st.number_input("부채비율 최대(%) (0이면 제한 없음)", min_value=0.0, value=0.0, step=10.0)
    fcf_plus = st.checkbox("최근 FCF 흑자만", value=False)
    exclude_loss = st.checkbox("PER 음수(적자) 제외", value=False)

view = df[df["market"].isin(markets)]
if keyword:
    view = view[view["stock_name"].str.contains(keyword, case=False, na=False) | view["stock_code"].str.contains(keyword)]
if sectors:
    view = view[view["sector_name"].isin(sectors)]
if exclude_fin:
    view = view[~view["is_financial"]]
if min_cap:
    view = view[view["market_cap_eok"] >= min_cap]
if per_max:
    view = view[view["per"].between(0, per_max, inclusive="right")]
if exclude_loss:
    view = view[view["per"] > 0]
if pbr_max:
    view = view[view["pbr"].between(0, pbr_max, inclusive="right")]
if roe_min > -100:
    view = view[view["roe"] >= roe_min]
if debt_max:
    view = view[view["debt_ratio"] <= debt_max]
if fcf_plus:
    view = view[view["fcf_eok"] > 0]

st.write(f"**{len(view):,}** / {len(df):,} 종목")

# ---------------------------------------------------------------- 표
COLUMNS = {
    "stock_name": st.column_config.TextColumn("종목명", pinned=True),
    "stock_code": st.column_config.TextColumn("코드"),
    "market": st.column_config.TextColumn("시장"),
    "sector_name": st.column_config.TextColumn("업종"),
    "close_price": st.column_config.NumberColumn("종가", format="localized"),
    "market_cap_eok": st.column_config.NumberColumn("시가총액", format="localized"),
    "per": st.column_config.NumberColumn("PER", format="%.1f"),
    "pbr": st.column_config.NumberColumn("PBR", format="%.2f"),
    "roe": st.column_config.NumberColumn("ROE(%)", format="%.1f", help="최근 사업연도, 지배주주 기준"),
    "roe_avg": st.column_config.NumberColumn("ROE 5년평균", format="%.1f"),
    "roe_min": st.column_config.NumberColumn("ROE 5년최저", format="%.1f"),
    "debt_ratio": st.column_config.NumberColumn("부채비율(%)", format="%.0f"),
    "op_margin": st.column_config.NumberColumn("영업이익률(%)", format="%.1f"),
    "operating_cf_eok": st.column_config.NumberColumn("영업CF", format="localized"),
    "fcf_eok": st.column_config.NumberColumn("FCF", format="localized", help="영업활동현금흐름 - 유형자산 취득"),
    "fcf_plus_years": st.column_config.NumberColumn("FCF흑자 연수", help="최근 5년 중 FCF가 플러스인 해"),
    "revenue_cagr": st.column_config.NumberColumn("매출 CAGR(%)", format="%.1f"),
    "div_yield": st.column_config.NumberColumn("배당수익률(%)", format="%.2f"),
    "ret_1m": st.column_config.NumberColumn("1개월(%)", format="%.1f"),
    "ret_1y": st.column_config.NumberColumn("1년(%)", format="%.1f"),
    "ret_3y": st.column_config.NumberColumn("3년(%)", format="%.1f"),
    "fin_year": st.column_config.NumberColumn("재무연도", format="%d"),
    "is_financial": st.column_config.CheckboxColumn("금융업"),
}
table = view[[c for c in COLUMNS if c in view.columns]]
st.dataframe(table, column_config=COLUMNS, hide_index=True, width="stretch", height=560)
st.download_button("CSV로 내려받기", table.to_csv(index=False).encode("utf-8-sig"),
                   file_name=f"value_analysis_{base_date}.csv", mime="text/csv")

# ---------------------------------------------------------------- 종목 상세
st.subheader("종목 상세 (최근 5년)")
options = view["stock_code"] + " " + view["stock_name"]
if options.empty:
    st.stop()
choice = st.selectbox("종목 선택", options.tolist())
code = choice.split(" ")[0]

fin = load_fin(code)
if fin.empty:
    st.info("이 종목의 연간 재무 데이터가 아직 없습니다.")
else:
    eok = ["revenue", "operating_income", "net_income", "total_equity", "total_liabilities", "operating_cf", "capex", "fcf"]
    detail = fin.set_index("fiscal_year")
    for c in eok:
        detail[c] = (pd.to_numeric(detail[c], errors="coerce") / 1e8).round(0)
    labels = {
        "revenue": "매출액(억)", "operating_income": "영업이익(억)", "net_income": "순이익(억)",
        "total_equity": "자본총계(억)", "total_liabilities": "부채총계(억)", "operating_cf": "영업CF(억)",
        "capex": "CAPEX(억)", "fcf": "FCF(억)", "eps": "EPS(원)", "bps": "BPS(원)", "dps": "주당배당금(원)", "roe": "ROE(%)", "debt_ratio": "부채비율(%)",
        "op_margin": "영업이익률(%)", "net_margin": "순이익률(%)",
    }
    fs = ", ".join(f"{y}:{ {'KIS': '한투', 'CFS': 'DART연결', 'OFS': 'DART별도'}.get(d, d) }" for y, d in detail["fs_div"].items())
    detail = detail[list(labels)].rename(columns=labels).T
    detail.columns = [str(c) for c in detail.columns]
    st.dataframe(detail.astype(float), width="stretch")
    st.caption(f"자료 출처 {fs} (현금흐름·배당은 DART)")
