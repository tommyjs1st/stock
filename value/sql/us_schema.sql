-- 미국 주식(S&P 1500 + 버핏 보유 종목) 가치투자 테이블 (DB: stock_trading, 접두어 vi_us_)
-- batch/collect_us.py, batch/recommend.py --region us 가 실행될 때 자동으로 CREATE TABLE IF NOT EXISTS 됩니다.
-- 컬럼 이름은 국내 vi_ 테이블과 같고, 금액은 달러(USD), 주가·주당 값은 소수 4자리까지 저장합니다.

-- 종목 마스터 (S&P 500 구성 목록 + SEC 거래소·CIK)
CREATE TABLE IF NOT EXISTS vi_us_stock_master (
    stock_code    VARCHAR(10)  NOT NULL COMMENT '티커 (예: AAPL, BRK.B)',
    stock_name    VARCHAR(150) NOT NULL COMMENT '회사명',
    market        VARCHAR(10)  NOT NULL COMMENT 'NYSE / NASDAQ',
    excd          VARCHAR(4)   NULL     COMMENT '한투 해외 거래소코드 NYS / NAS / AMS',
    kis_symbol    VARCHAR(12)  NULL     COMMENT '한투 조회에 성공한 종목코드 표기',
    cik           VARCHAR(10)  NULL     COMMENT 'SEC CIK (10자리)',
    sector_name   VARCHAR(50)  NULL     COMMENT 'GICS 섹터',
    sub_industry  VARCHAR(100) NULL     COMMENT 'GICS 하위 산업',
    index_name    VARCHAR(10)  NULL     COMMENT '소속 지수 S&P 500 / S&P 400 / S&P 600, 목록 밖 버핏 보유 종목은 기타',
    is_financial  TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '금융업 여부(은행·보험·증권 등, 결제·지주·거래소는 0)',
    fiscal_month  TINYINT      NULL     COMMENT '결산월',
    is_active     TINYINT(1)   NOT NULL DEFAULT 1 COMMENT '최근 배치 대상 여부',
    updated_at    DATETIME     DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (stock_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='미국 가치투자 종목 마스터';

-- 일별 시세 (한투 해외주식 현재가상세 HHDFS76200200, 기간별시세 HHDFS76240000)
CREATE TABLE IF NOT EXISTS vi_us_stock_daily (
    stock_code    VARCHAR(10)   NOT NULL,
    base_date     DATE          NOT NULL COMMENT '기준일(미국 거래일)',
    close_price   DECIMAL(14,4) NULL COMMENT '종가(달러)',
    market_cap    BIGINT        NULL COMMENT '시가총액(달러)',
    listed_shares BIGINT        NULL COMMENT '상장주식수',
    per           DECIMAL(12,2) NULL COMMENT 'PER(배) = 종가 / 최근 연간 EPS(SEC). 계산 전에는 한투 값',
    pbr           DECIMAL(12,2) NULL COMMENT 'PBR(배) = 종가 / 최근 BPS(SEC). 계산 전에는 한투 값',
    eps           DECIMAL(16,4) NULL COMMENT 'EPS(달러, 한투 참고)',
    bps           DECIMAL(16,4) NULL COMMENT 'BPS(달러, 한투 참고)',
    per_kis       DECIMAL(12,2) NULL COMMENT 'PER(한투 현재가상세)',
    pbr_kis       DECIMAL(12,2) NULL COMMENT 'PBR(한투 현재가상세)',
    roe           DECIMAL(10,2) NULL COMMENT 'ROE(%, 최근 사업연도 SEC)',
    div_yield     DECIMAL(8,2)  NULL COMMENT '배당수익률(%) = 최근 사업연도 주당배당금 / 종가',
    ret_1m        DECIMAL(10,2) NULL,
    ret_1y        DECIMAL(10,2) NULL,
    ret_3y        DECIMAL(10,2) NULL,
    created_at    DATETIME      DEFAULT CURRENT_TIMESTAMP,
    updated_at    DATETIME      DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (stock_code, base_date),
    INDEX idx_vi_us_daily_date (base_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='미국 가치투자 일별 지표';

-- 연간 재무 (SEC EDGAR XBRL companyfacts, 10-K). 금액 달러
CREATE TABLE IF NOT EXISTS vi_us_fin_annual (
    stock_code        VARCHAR(10) NOT NULL,
    fiscal_year       SMALLINT    NOT NULL COMMENT '사업연도(결산일 기준, 1월·2월 초 결산은 전년도)',
    fs_div            CHAR(3)     NOT NULL DEFAULT 'SEC' COMMENT 'SEC',
    period_end        DATE        NULL COMMENT '결산일',
    revenue           BIGINT      NULL,
    operating_income  BIGINT      NULL,
    net_income        BIGINT      NULL COMMENT '당기순이익(비지배 포함)',
    net_income_owner  BIGINT      NULL COMMENT '지배주주 순이익',
    total_assets      BIGINT      NULL,
    total_liabilities BIGINT      NULL,
    total_equity      BIGINT      NULL,
    equity_owner      BIGINT      NULL,
    operating_cf      BIGINT      NULL,
    capex             BIGINT      NULL COMMENT '유형자산 취득(양수)',
    fcf               BIGINT      NULL COMMENT '영업CF - CAPEX',
    eps               DECIMAL(16,4) NULL COMMENT '희석 EPS(달러)',
    bps               DECIMAL(16,4) NULL COMMENT '지배주주 자본 / 주식수',
    dps               DECIMAL(16,4) NULL COMMENT '주당 배당금(선언 기준)',
    roe               DECIMAL(10,2) NULL,
    debt_ratio        DECIMAL(10,2) NULL,
    op_margin         DECIMAL(10,2) NULL,
    net_margin        DECIMAL(10,2) NULL,
    rcept_no          VARCHAR(25) NULL COMMENT 'SEC 접수번호(accession)',
    cash_equiv        BIGINT      NULL,
    short_fin_assets  BIGINT      NULL COMMENT '단기투자자산',
    short_borrowings  BIGINT      NULL COMMENT '단기차입금·CP',
    current_ltd       BIGINT      NULL COMMENT '유동성 장기부채',
    long_borrowings   BIGINT      NULL COMMENT '장기부채(비유동)',
    bonds             BIGINT      NULL COMMENT '미국은 장기부채에 포함되어 비움',
    lease_liab        BIGINT      NULL COMMENT '운용리스 부채',
    shares            BIGINT      NULL COMMENT '주식수(10-K 표지 기준, 없으면 희석 가중평균)',
    currency          CHAR(3)     NULL DEFAULT 'USD',
    share_factor      DECIMAL(12,6) NULL,
    eps_adj           DECIMAL(16,4) NULL,
    bps_adj           DECIMAL(16,4) NULL,
    dps_adj           DECIMAL(16,4) NULL,
    created_at        DATETIME    DEFAULT CURRENT_TIMESTAMP,
    updated_at        DATETIME    DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (stock_code, fiscal_year)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='미국 가치투자 연간 재무';

-- 최근 4분기(TTM) 지배주주 순이익 (SEC 10-Q 누적값)
CREATE TABLE IF NOT EXISTS vi_us_fin_ttm (
    stock_code   VARCHAR(10) NOT NULL,
    bsns_year    SMALLINT    NOT NULL COMMENT '기준 분기의 사업연도',
    quarter      TINYINT     NOT NULL COMMENT '1~3: 분기, 4: 연간',
    fs_div       CHAR(3)     NULL,
    ytd_cur      BIGINT      NULL,
    ytd_prev     BIGINT      NULL,
    annual_prev  BIGINT      NULL,
    ni_ttm       BIGINT      NULL,
    updated_at   DATETIME    DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (stock_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='미국 가치투자 TTM 순이익';

-- 지수 수익률 (한투 해외지수 FHKST03030100: SPX)
CREATE TABLE IF NOT EXISTS vi_us_index_return (
    market      VARCHAR(10)   NOT NULL COMMENT 'SP500',
    base_date   DATE          NOT NULL,
    close_value DECIMAL(12,2) NULL,
    ret_1m      DECIMAL(10,2) NULL,
    ret_1y      DECIMAL(10,2) NULL,
    ret_3y      DECIMAL(10,2) NULL,
    PRIMARY KEY (market, base_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='미국 지수 수익률';

-- SEC 조회 이력 (같은 회사를 매일 다시 받지 않기 위함, fiscal_year=0)
CREATE TABLE IF NOT EXISTS vi_us_fetch_log (
    source      VARCHAR(10) NOT NULL COMMENT 'SEC',
    stock_code  VARCHAR(10) NOT NULL,
    fiscal_year SMALLINT    NOT NULL,
    status      VARCHAR(10) NOT NULL COMMENT 'ok / nodata / error',
    message     VARCHAR(255) NULL,
    fetched_at  DATETIME    NOT NULL,
    PRIMARY KEY (source, stock_code, fiscal_year)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='미국 외부 API 조회 이력';

-- 버핏식 추천 결과 (vi_recommend_score 와 같은 컬럼, 금액 달러)
CREATE TABLE IF NOT EXISTS vi_us_recommend_score (
    stock_code       VARCHAR(10)   NOT NULL,
    base_date        DATE          NOT NULL,
    close_price      DECIMAL(14,4) NULL,
    per              DECIMAL(12,2) NULL,
    pbr              DECIMAL(12,2) NULL,
    per_pbr          DECIMAL(12,2) NULL,
    fin_years        TINYINT       NULL,
    fin_last_year    SMALLINT      NULL,
    roe_avg          DECIMAL(10,2) NULL,
    roe_min          DECIMAL(10,2) NULL,
    debt_ratio       DECIMAL(10,2) NULL,
    fcf_plus_years   TINYINT       NULL,
    fcf_years        TINYINT       NULL,
    op_margin_avg    DECIMAL(10,2) NULL,
    op_margin_min    DECIMAL(10,2) NULL,
    eps_cagr         DECIMAL(10,2) NULL,
    eps_up_ratio     DECIMAL(6,3)  NULL,
    revenue_cagr     DECIMAL(10,2) NULL,
    fcf_cagr         DECIMAL(10,2) NULL,
    oe_avg3          BIGINT        NULL,
    oe_last          BIGINT        NULL,
    recent_decline   TINYINT(1)    NOT NULL DEFAULT 0,
    owner_earnings   BIGINT        NULL,
    net_cash         BIGINT        NULL,
    growth_rate      DECIMAL(10,2) NULL,
    intrinsic_value  DECIMAL(14,2) NULL,
    intrinsic_value_cons DECIMAL(14,2) NULL,
    margin_of_safety DECIMAL(10,2) NULL,
    margin_of_safety_base DECIMAL(10,2) NULL,
    value_trap_warn  TINYINT(1)    NOT NULL DEFAULT 0,
    is_fx            TINYINT(1)    NOT NULL DEFAULT 0,
    pass_roe         TINYINT(1)    NOT NULL DEFAULT 0,
    pass_debt        TINYINT(1)    NOT NULL DEFAULT 0,
    pass_fcf         TINYINT(1)    NOT NULL DEFAULT 0,
    pass_margin      TINYINT(1)    NOT NULL DEFAULT 0,
    pass_eps         TINYINT(1)    NOT NULL DEFAULT 0,
    pass_price       TINYINT(1)    NOT NULL DEFAULT 0,
    pass_mos         TINYINT(1)    NOT NULL DEFAULT 0,
    pass_count       TINYINT       NOT NULL DEFAULT 0,
    quality_score    DECIMAL(5,1)  NULL,
    value_score      DECIMAL(5,1)  NULL,
    total_score      DECIMAL(5,1)  NULL,
    is_recommended   TINYINT(1)    NOT NULL DEFAULT 0,
    excluded_reason  VARCHAR(50)   NULL,
    created_at       DATETIME      DEFAULT CURRENT_TIMESTAMP,
    updated_at       DATETIME      DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (stock_code, base_date),
    INDEX idx_vi_us_reco_date_score (base_date, total_score)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='미국 버핏식 추천 결과';

-- 기관 보유 종목 보고서 (SEC Form 13F). 버크셔 해서웨이(CIK 1067983) + config us.f13_extra_ciks (브리지워터 등)
CREATE TABLE IF NOT EXISTS vi_us_13f_filing (
    accession       VARCHAR(25)  NOT NULL COMMENT 'SEC 접수번호',
    cik             VARCHAR(10)  NOT NULL COMMENT '제출 기관 CIK',
    filer_name      VARCHAR(150) NULL,
    form_type       VARCHAR(10)  NOT NULL COMMENT '13F-HR / 13F-HR/A',
    amendment_type  VARCHAR(20)  NULL COMMENT '정정 종류 RESTATEMENT / NEW HOLDINGS',
    period_end      DATE         NOT NULL COMMENT '기준 분기 말',
    filed_date      DATE         NULL COMMENT '공시일(보관소 폴더 기준)',
    holdings_cnt    INT          NULL,
    total_value     BIGINT       NULL COMMENT '보유 총액(달러, 분기 말 기준)',
    created_at      DATETIME     DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (accession),
    INDEX idx_vi_us_13f_cik_period (cik, period_end)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='13F 보고서 목록';

CREATE TABLE IF NOT EXISTS vi_us_13f_holding (
    accession       VARCHAR(25)  NOT NULL,
    cusip           CHAR(9)      NOT NULL,
    put_call        VARCHAR(4)   NOT NULL DEFAULT '' COMMENT '옵션이면 PUT / CALL',
    issuer_name     VARCHAR(150) NULL,
    title_of_class  VARCHAR(80)  NULL,
    share_type      VARCHAR(4)   NULL COMMENT 'SH 주식 / PRN 채권',
    shares          BIGINT       NULL,
    value_usd       BIGINT       NULL COMMENT '평가액(달러, 분기 말 기준)',
    PRIMARY KEY (accession, cusip, put_call)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='13F 보유 종목';

CREATE TABLE IF NOT EXISTS vi_us_cusip_map (
    cusip       CHAR(9)     NOT NULL,
    stock_code  VARCHAR(10) NULL COMMENT '티커 (못 찾으면 NULL)',
    source      VARCHAR(10) NULL COMMENT 'config / openfigi / name',
    updated_at  DATETIME    DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (cusip)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='CUSIP → 티커';

-- ETF 분기 스냅샷 (지금은 SSGA 의 브리지워터 올웨더 ETF ALLW). batch/etf_holdings.py 가 분기에 한 번 저장
CREATE TABLE IF NOT EXISTS vi_us_etf_snapshot (
    fund             VARCHAR(10)  NOT NULL COMMENT 'ETF 티커 (예 ALLW)',
    as_of            DATE         NOT NULL COMMENT '보유 내역 파일 기준일',
    quarter          VARCHAR(7)   NULL COMMENT '스냅샷 분기 (직전 분기말이 속한 분기, 예 2026Q3). 분기 규칙 밖에서 받은 것은 NULL',
    fund_name        VARCHAR(150) NULL,
    exposure_json    TEXT         NULL COMMENT '자산군 노출 [{"asset_class":..,"pct":..}] (명목, 합계 100% 초과 가능)',
    exposure_as_of   DATE         NULL COMMENT '노출 기준일',
    exposure_source  VARCHAR(10)  NULL COMMENT 'page: 운용사 펀드 페이지 / holdings: 보유 내역 분류 합계로 대신함',
    holdings_cnt     INT          NULL,
    total_value      DECIMAL(20,2) NULL COMMENT '평가액 합계(달러)',
    fetched_at       DATETIME     DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (fund, as_of),
    INDEX idx_vi_us_etf_snap_q (fund, quarter)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='ETF 분기 스냅샷';

CREATE TABLE IF NOT EXISTS vi_us_etf_holding (
    fund             VARCHAR(10)  NOT NULL,
    as_of            DATE         NOT NULL,
    row_no           INT          NOT NULL COMMENT '파일의 행 순서',
    name             VARCHAR(150) NULL,
    ticker           VARCHAR(20)  NULL,
    identifier       VARCHAR(20)  NULL COMMENT 'CUSIP/ISIN/SEDOL 중 파일에 있는 것',
    asset_group      VARCHAR(20)  NULL COMMENT '주식 ETF / 물가연동채 / 국채·단기채 / 회사채 / 현금·MMF / 선물 / 통화 / 스왑·기타',
    weight_pct       DECIMAL(12,6) NULL COMMENT '비중(%), 선물·스왑은 평가손익 기준',
    market_value     DECIMAL(20,2) NULL COMMENT '평가액(달러)',
    notional_value   DECIMAL(20,2) NULL COMMENT '명목가치(달러, 선물·스왑)',
    shares_or_par    DECIMAL(24,4) NULL COMMENT '주식수 또는 액면',
    PRIMARY KEY (fund, as_of, row_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='ETF 보유 내역';
