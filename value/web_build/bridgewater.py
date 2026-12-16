"""브리지워터 13F 보유 종목 화면 (web_private/bridgewater.html, web/bridgewater.php 가 출력)

브리지워터 어소시에이츠(CIK 1350694, config us.f13_extra_ciks.bridgewater)의 최근 13F 를 버핏 보유 화면과 같은 틀
(web_build.buffett.build_13f_page)로 보여 줍니다. 종목이 많아 비중 상위 100개만 먼저 보이고 '전체 보기'로 모두 표시합니다.
수집 대상(S&P 1500 + 버핏 보유) 종목만 재무 지표·기준 통과 수가 있고, 나머지는 빈칸입니다.
"""
from __future__ import annotations

from pathlib import Path

from common.config import load_settings
from web_build.buffett import build_13f_page

BRIDGEWATER_CIK = "0001350694"  # Bridgewater Associates, LP
TOP_N = 100


def build() -> Path:
    cik = str(((load_settings().get("us") or {}).get("f13_extra_ciks") or {}).get("bridgewater", BRIDGEWATER_CIK))
    return build_13f_page(
        cik, "bridgewater.html", "브리지워터 보유 종목", "브리지워터 어소시에이츠", "bridgewater", top_n=TOP_N,
        scope_note="미국 상장 주식·ETF·옵션만 담깁니다(채권·선물·해외 주식·올웨더 ETF 의 채권 비중 등은 없음)",
        extra_note="S&P 1500·버핏 보유 밖 종목은 재무·기준 칸이 비어 있습니다 · ")


if __name__ == "__main__":
    print(build())
