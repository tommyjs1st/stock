"""국내 / 미국 구분 (테이블 이름·통화·화면 표기)

국내(KR)는 기존 vi_ 테이블, 미국(US)은 vi_us_ 테이블을 씁니다. 컬럼 이름은 같고 미국은 금액 단위가 달러입니다.
조회 함수(common.queries), 추천 배치(batch.recommend --region us), 화면(web_build.analysis / recommend)이
region 인자로 이 설정을 받습니다. 인자를 주지 않으면 국내(KR)로 동작해 기존과 같습니다.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Region:
    key: str                  # "kr" / "us"
    label: str                # 탭 이름
    master: str
    daily: str
    fin: str
    ttm: str
    index: str
    score: str
    fetch_log: str
    currency: str             # 재무제표 기본 통화 (이와 다르면 외화 재무제표)
    index_market: str | None  # 모든 종목을 이 지수와 비교 (None 이면 종목의 market 과 같은 지수)
    markets: tuple = ()       # 화면 시장 필터
    suffix: str = ""          # 화면 파일 이름 뒤에 붙는 글자 (analysis{suffix}.html)
    # 화면 표기
    money_div: float = 1e8    # 큰 금액 표시 단위
    money_unit: str = "억"    # 표 제목에 붙는 단위
    money_word: str = "억원"  # 문장 속 단위
    price_unit: str = "원"
    price_digits: int = 0     # 주가·주당 값 소수 자리
    sector_note: str = "키움 업종 분류"
    criteria: dict = field(default_factory=dict)  # 추천 기본 기준 중 이 지역만 다르게 둘 값 (buffett.DEFAULT_CRITERIA 위에 덮어씀)
    extra: dict = field(default_factory=dict)


KR = Region(
    key="kr", label="국내",
    master="vi_stock_master", daily="vi_stock_daily", fin="vi_fin_annual", ttm="vi_fin_ttm",
    index="vi_index_return", score="vi_recommend_score", fetch_log="vi_fetch_log",
    currency="KRW", index_market=None, markets=("KOSPI", "KOSDAQ"), suffix="",
)

US = Region(
    key="us", label="미국",
    master="vi_us_stock_master", daily="vi_us_stock_daily", fin="vi_us_fin_annual", ttm="vi_us_fin_ttm",
    index="vi_us_index_return", score="vi_us_recommend_score", fetch_log="vi_us_fetch_log",
    currency="USD", index_market="SP500", markets=("NYSE", "NASDAQ"), suffix="_us",
    money_div=1e6, money_unit="$M", money_word="백만 달러", price_unit="달러", price_digits=2,
    sector_note="GICS 섹터 (S&P 1500 구성 목록)",
    extra={"groups": ("S&P 500", "S&P 400", "S&P 600", "기타")},  # 소속 지수(기타 = 지수 밖 버핏 보유 종목)
    # 2026-12-11 사용자 결정: 미국은 가격 기준만 미국 수준으로 (품질 기준은 국내와 같음)
    criteria={"per_max": 25.0, "pbr_max": 6.0, "per_pbr_max": 75.0, "mos_min": 0.0},
)

REGIONS = {"kr": KR, "us": US}

# us_schema.sql 의 테이블에 나중에 추가한 컬럼 (collect_us·recommend --region us 가 시작할 때 붙임)
US_ADDED_COLUMNS = {
    "vi_us_stock_master": [
        ("index_name", "VARCHAR(10) NULL COMMENT '소속 지수 S&P 500 / S&P 400 / S&P 600, 목록 밖 버핏 보유 종목은 기타'"),
    ],
}


def ensure_us_schema(conn) -> None:
    from common.db import add_missing_columns, run_schema_file
    run_schema_file(conn, "us_schema.sql")
    for table, columns in US_ADDED_COLUMNS.items():
        add_missing_columns(conn, table, columns)


def get(key: str | Region | None) -> Region:
    if isinstance(key, Region):
        return key
    return REGIONS[(key or "kr").lower()]
