"""가치투자 종목 발굴 - 웹 화면 진입점

실행: ./run_web.sh  (또는 .venv/bin/streamlit run app.py)
왼쪽 메뉴의 pages/ 아래 화면(분석, 추천)으로 이동합니다.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import streamlit as st

from common.queries import batch_history

st.set_page_config(page_title="가치투자 종목 발굴", page_icon="📈", layout="wide")

st.title("가치투자 종목 발굴")
st.write("워런 버핏식 가치투자 관점으로 국내 주식(코스피·코스닥)을 살펴봅니다. 왼쪽 메뉴에서 화면을 고르세요.")
st.markdown(
    "- **분석**: 종목별 PER, PBR, ROE, 부채비율, 현금흐름, 수익률 표\n"
    "- **추천**: 버핏식 기준으로 걸러낸 종목 (준비 중)"
)

st.subheader("최근 배치 실행")
try:
    hist = batch_history()
    if hist.empty:
        st.info("아직 배치 실행 기록이 없습니다. `./run_batch.sh` 를 먼저 실행해 주세요.")
    else:
        hist.columns = ["배치", "시작", "종료", "상태", "대상", "성공", "실패", "메모"]
        st.dataframe(hist, hide_index=True, width="stretch")
except Exception as e:
    st.error(f"DB 조회 실패: {e}")
