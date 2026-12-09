"""추천 화면: 버핏식 기준으로 걸러낸 종목"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd
import streamlit as st

from common.buffett import CRITERIA_LABELS, DCF, DEFAULT_CRITERIA, evaluate
from common.db import read_df
from common.queries import fin_annual

st.set_page_config(page_title="추천 | 가치투자", page_icon="⭐", layout="wide")
st.title("추천")

NUM_COLS = ["close_price", "per", "pbr", "per_pbr", "fin_years", "fin_last_year", "roe_avg", "roe_min",
            "debt_ratio", "fcf_plus_years", "fcf_years", "op_margin_avg", "op_margin_min", "eps_cagr",
            "eps_up_ratio", "revenue_cagr", "owner_earnings", "growth_rate", "intrinsic_value",
            "margin_of_safety"]


@st.cache_data(ttl=600, show_spinner="DB에서 불러오는 중...")
def load() -> pd.DataFrame:
    df = read_df(
        """
        SELECT m.stock_name, m.market, m.is_financial, r.*
        FROM vi_recommend_score r
        JOIN vi_stock_master m ON m.stock_code = r.stock_code
        WHERE r.base_date = (SELECT MAX(base_date) FROM vi_recommend_score)
        """
    )
    if not df.empty:
        df[NUM_COLS] = df[NUM_COLS].apply(pd.to_numeric, errors="coerce")
        df["is_financial"] = df["is_financial"].fillna(0).astype(int).astype(bool)
    return df


@st.cache_data(ttl=600)
def load_fin(code: str) -> pd.DataFrame:
    return fin_annual(5, code)


try:
    stored = load()
except Exception as e:
    st.error(f"DB 조회 실패: {e}")
    st.stop()

if stored.empty:
    st.info("추천 결과가 없습니다. 수집 배치 후 `./run_recommend.sh` 를 실행해 주세요.")
    st.stop()

base_date = pd.to_datetime(stored["base_date"]).max().date()

# ---------------------------------------------------------------- 기준 조정
d = DEFAULT_CRITERIA
with st.sidebar:
    st.header("선정 기준")
    st.caption("배치는 기본값으로 저장하고, 여기서 바꾸면 화면에서 바로 다시 계산합니다.")
    st.subheader("좋은 회사인가")
    roe_avg_min = st.slider("ROE 5년 평균 최소(%)", 0.0, 30.0, d["roe_avg_min"], 1.0)
    roe_each_min = st.slider("ROE 매년 최소(%)", 0.0, 20.0, d["roe_each_min"], 1.0)
    debt_ratio_max = st.slider("부채비율 최대(%)", 20.0, 300.0, d["debt_ratio_max"], 10.0)
    fcf_plus_all = st.checkbox("FCF 모든 해 플러스", d["fcf_plus_all"],
                               help="끄면 한 해까지 마이너스를 허용합니다.")
    op_margin_min = st.slider("영업이익률 평균 최소(%)", 0.0, 30.0, d["op_margin_min"], 1.0,
                              help="매년 최저는 이 값의 절반 이상이어야 '안정적'으로 봅니다.")
    eps_up_ratio_min = st.slider("EPS 증가한 해 비율 최소", 0.0, 1.0, d["eps_up_ratio_min"], 0.05)
    st.subheader("싼 가격인가")
    per_max = st.slider("PER 최대", 3.0, 40.0, d["per_max"], 1.0)
    pbr_max = st.slider("PBR 최대", 0.3, 5.0, d["pbr_max"], 0.1)
    per_pbr_max = st.slider("PER×PBR 최대", 5.0, 60.0, d["per_pbr_max"], 0.5)
    mos_min = st.slider("안전마진 최소(%)", -50.0, 70.0, d["mos_min"], 5.0)
    st.subheader("대상")
    markets = st.multiselect("시장", ["KOSPI", "KOSDAQ"], default=["KOSPI", "KOSDAQ"])
    exclude_financial = st.checkbox("금융업 제외", d["exclude_financial"])
    min_fin_years = st.slider("최소 재무 연수", 2, 5, d["min_fin_years"])

criteria = dict(roe_avg_min=roe_avg_min, roe_each_min=roe_each_min, debt_ratio_max=debt_ratio_max,
                fcf_plus_all=fcf_plus_all, op_margin_min=op_margin_min, eps_up_ratio_min=eps_up_ratio_min,
                per_max=per_max, pbr_max=pbr_max, per_pbr_max=per_pbr_max, mos_min=mos_min,
                min_fin_years=min_fin_years, exclude_financial=exclude_financial)
df = evaluate(stored, criteria)
df = df[df["market"].isin(markets) & df["excluded_reason"].isna()]

st.caption(f"시세 기준일 {base_date} · 재무는 DART 사업보고서 최근 5년 · 내재가치와 안전마진은 추정치입니다")

# ---------------------------------------------------------------- 요약
c1, c2, c3, c4 = st.columns(4)
c1.metric("평가 종목", f"{len(df):,}")
c2.metric("모든 기준 통과", f"{int(df['is_recommended'].sum()):,}")
c3.metric("좋은 회사 기준 통과", f"{int(df[['pass_roe', 'pass_debt', 'pass_fcf', 'pass_margin', 'pass_eps']].all(axis=1).sum()):,}")
c4.metric("가격 기준 통과", f"{int(df[['pass_price', 'pass_mos']].all(axis=1).sum()):,}")

mode = st.radio("보기", ["모든 기준 통과", "점수 상위 50", "좋은 회사(가격 무관)"], horizontal=True)
if mode == "모든 기준 통과":
    view = df[df["is_recommended"]]
elif mode == "점수 상위 50":
    view = df.nlargest(50, "total_score")
else:
    view = df[df[["pass_roe", "pass_debt", "pass_fcf", "pass_margin", "pass_eps"]].all(axis=1)]
view = view.sort_values("total_score", ascending=False).reset_index(drop=True)

if view.empty:
    st.info("조건에 맞는 종목이 없습니다. 왼쪽 기준을 조금 완화해 보세요.")
    st.stop()

# ---------------------------------------------------------------- 표
table = view.copy()
for k in CRITERIA_LABELS:
    table[k] = table[k].map({True: "✅", False: "❌"})
COLUMNS = {
    "stock_name": st.column_config.TextColumn("종목명", pinned=True),
    "stock_code": st.column_config.TextColumn("코드"),
    "market": st.column_config.TextColumn("시장"),
    "total_score": st.column_config.ProgressColumn("총점", format="%.0f", min_value=0, max_value=100),
    "quality_score": st.column_config.NumberColumn("회사(60)", format="%.0f"),
    "value_score": st.column_config.NumberColumn("가격(40)", format="%.0f"),
    "pass_count": st.column_config.NumberColumn("통과(7)"),
    **{k: st.column_config.TextColumn(v) for k, v in CRITERIA_LABELS.items()},
    "close_price": st.column_config.NumberColumn("종가", format="localized"),
    "intrinsic_value": st.column_config.NumberColumn("내재가치(추정)", format="localized"),
    "margin_of_safety": st.column_config.NumberColumn("안전마진(%)", format="%.0f"),
    "per": st.column_config.NumberColumn("PER", format="%.1f"),
    "pbr": st.column_config.NumberColumn("PBR", format="%.2f"),
    "roe_avg": st.column_config.NumberColumn("ROE 평균", format="%.1f"),
    "debt_ratio": st.column_config.NumberColumn("부채비율", format="%.0f"),
    "op_margin_avg": st.column_config.NumberColumn("영업이익률 평균", format="%.1f"),
}
event = st.dataframe(table[list(COLUMNS)], column_config=COLUMNS, hide_index=True,
                     use_container_width=True, height=480, on_select="rerun", selection_mode="single-row")
st.download_button("CSV로 내려받기", table[list(COLUMNS)].to_csv(index=False).encode("utf-8-sig"),
                   file_name=f"value_recommend_{base_date}.csv", mime="text/csv")

# ---------------------------------------------------------------- 종목 상세
st.subheader("선정 근거")
rows = event.selection.rows if event and event.selection else []
idx = rows[0] if rows else 0
if not rows:
    st.caption("표에서 행을 누르면 그 종목의 근거를 보여줍니다. 지금은 1위 종목입니다.")
r = view.iloc[idx]
st.markdown(f"### {r['stock_name']} ({r['stock_code']}) · 총점 {r['total_score']:.0f}점")


def fmt(v, f="{:.1f}"):
    return "-" if pd.isna(v) else f.format(v)


c = criteria
reasons = pd.DataFrame([
    ["ROE", f"평균 {fmt(r['roe_avg'])}%, 최저 {fmt(r['roe_min'])}%", f"평균 ≥ {c['roe_avg_min']:.0f}%, 매년 ≥ {c['roe_each_min']:.0f}%", r["pass_roe"]],
    ["부채비율", f"{fmt(r['debt_ratio'], '{:.0f}')}%", f"≤ {c['debt_ratio_max']:.0f}%", r["pass_debt"]],
    ["FCF", f"{fmt(r['fcf_years'], '{:.0f}')}년 중 {fmt(r['fcf_plus_years'], '{:.0f}')}년 플러스", "모든 해 플러스" if c["fcf_plus_all"] else "한 해까지 마이너스 허용", r["pass_fcf"]],
    ["영업이익률", f"평균 {fmt(r['op_margin_avg'])}%, 최저 {fmt(r['op_margin_min'])}%", f"평균 ≥ {c['op_margin_min']:.0f}%, 매년 ≥ {c['op_margin_min'] / 2:.0f}%", r["pass_margin"]],
    ["EPS 성장", f"연평균 {fmt(r['eps_cagr'])}%, 증가한 해 {fmt(r['eps_up_ratio'] * 100 if pd.notna(r['eps_up_ratio']) else None, '{:.0f}')}%", f"증가한 해 ≥ {c['eps_up_ratio_min'] * 100:.0f}%, 연평균 > 0", r["pass_eps"]],
    ["PER·PBR", f"PER {fmt(r['per'])}, PBR {fmt(r['pbr'], '{:.2f}')}, 곱 {fmt(r['per_pbr'])}", f"PER ≤ {c['per_max']:.0f} 그리고 PBR ≤ {c['pbr_max']:.1f}, 또는 곱 ≤ {c['per_pbr_max']}", r["pass_price"]],
    ["안전마진", f"종가 {fmt(r['close_price'], '{:,.0f}')}원 / 내재가치 {fmt(r['intrinsic_value'], '{:,.0f}')}원 → {fmt(r['margin_of_safety'], '{:.0f}')}%", f"≥ {c['mos_min']:.0f}%", r["pass_mos"]],
], columns=["기준", "이 종목", "기준값", "통과"])
reasons["통과"] = reasons["통과"].map({True: "✅", False: "❌"})
st.dataframe(reasons, hide_index=True, use_container_width=True)
st.caption(
    f"내재가치(추정): 최근 {DCF['oe_years']}년 평균 FCF {fmt(r['owner_earnings'] / 1e8 if pd.notna(r['owner_earnings']) else None, '{:,.0f}')}억원을 "
    f"성장률 {fmt(r['growth_rate'])}%(EPS·매출 성장률 중 낮은 값, 0~{DCF['max_growth'] * 100:.0f}%)로 {DCF['years']}년간 늘리고 "
    f"할인율 {DCF['discount_rate'] * 100:.0f}%, 이후 영구성장률 {DCF['terminal_growth'] * 100:.1f}%로 계산한 값입니다. "
    "가정에 따라 크게 달라지므로 참고용으로만 보세요."
)

fin = load_fin(r["stock_code"])
if not fin.empty:
    labels = {"revenue": "매출액(억)", "operating_income": "영업이익(억)", "net_income": "순이익(억)",
              "operating_cf": "영업CF(억)", "capex": "CAPEX(억)", "fcf": "FCF(억)", "eps": "EPS(원)",
              "roe": "ROE(%)", "debt_ratio": "부채비율(%)", "op_margin": "영업이익률(%)"}
    detail = fin.set_index("fiscal_year")
    for col in ["revenue", "operating_income", "net_income", "operating_cf", "capex", "fcf"]:
        detail[col] = (pd.to_numeric(detail[col], errors="coerce") / 1e8).round(0)
    detail = detail[list(labels)].rename(columns=labels).T
    detail.columns = [str(x) for x in detail.columns]
    st.dataframe(detail.apply(pd.to_numeric, errors="coerce"), use_container_width=True)
