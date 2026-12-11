-- 가치투자 분석용 테이블 (DB: stock_trading, 접두어 vi_)
-- 배치(batch/collect.py)가 실행될 때 자동으로 CREATE TABLE IF NOT EXISTS 됩니다.
-- 추천 화면용 테이블(vi_recommend_score 등)은 이 파일 아래쪽에 추가해 주세요.

-- 종목 마스터
CREATE TABLE IF NOT EXISTS vi_stock_master (
    stock_code    VARCHAR(6)   NOT NULL COMMENT '종목코드',
    stock_name    VARCHAR(100) NOT NULL COMMENT '종목명',
    market        VARCHAR(10)  NOT NULL COMMENT 'KOSPI / KOSDAQ',
    corp_code     VARCHAR(8)   NULL     COMMENT 'DART 고유번호',
    sector_name   VARCHAR(50)  NULL     COMMENT '업종명(키움 ka10099 upName)',
    is_financial  TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '금융업 여부(업종명 기준, 금융 업종 중 일반 지주회사는 0)',
    induty_code   VARCHAR(10)  NULL     COMMENT 'DART 업종코드(표준산업분류, 금융 업종만)',
    fiscal_month  TINYINT      NULL     COMMENT '결산월',
    is_active     TINYINT(1)   NOT NULL DEFAULT 1 COMMENT '최근 배치 대상 여부',
    updated_at    DATETIME     DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (stock_code),
    INDEX idx_vi_master_market (market)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='가치투자 종목 마스터';

-- 일별 시세·밸류에이션 (키움 ka10001, 수익률은 한투 기간별시세)
CREATE TABLE IF NOT EXISTS vi_stock_daily (
    stock_code    VARCHAR(6)    NOT NULL COMMENT '종목코드',
    base_date     DATE          NOT NULL COMMENT '기준일(거래일)',
    close_price   BIGINT        NULL COMMENT '종가',
    market_cap    BIGINT        NULL COMMENT '시가총액(원)',
    listed_shares BIGINT        NULL COMMENT '상장주식수(시가총액/종가 역산)',
    per           DECIMAL(12,2) NULL COMMENT 'PER(배)',
    pbr           DECIMAL(12,2) NULL COMMENT 'PBR(배)',
    eps           DECIMAL(16,2) NULL COMMENT 'EPS(원, 키움 ka10001)',
    bps           DECIMAL(16,2) NULL COMMENT 'BPS(원, 키움 ka10001)',
    roe           DECIMAL(10,2) NULL COMMENT 'ROE(%, 키움 ka10001)',
    div_yield     DECIMAL(8,2)  NULL COMMENT '배당수익률(%) = 최근 사업연도 주당배당금 / 종가',
    ret_1m        DECIMAL(10,2) NULL COMMENT '1개월 수익률(%)',
    ret_1y        DECIMAL(10,2) NULL COMMENT '1년 수익률(%)',
    ret_3y        DECIMAL(10,2) NULL COMMENT '3년 수익률(%)',
    created_at    DATETIME      DEFAULT CURRENT_TIMESTAMP,
    updated_at    DATETIME      DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (stock_code, base_date),
    INDEX idx_vi_daily_date (base_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='가치투자 일별 지표';

-- 연간 재무: 손익·재무상태·비율은 한투 재무 API(fs_div='KIS'), 현금흐름·배당은 DART 사업보고서
-- 한투 자료가 없는 연도는 DART 값으로 채움(fs_div='CFS' 연결 / 'OFS' 별도)
CREATE TABLE IF NOT EXISTS vi_fin_annual (
    stock_code        VARCHAR(6)  NOT NULL COMMENT '종목코드',
    fiscal_year       SMALLINT    NOT NULL COMMENT '사업연도',
    fs_div            CHAR(3)     NOT NULL COMMENT 'KIS(한투) / CFS(DART 연결) / OFS(DART 별도)',
    revenue           BIGINT      NULL COMMENT '매출액(원)',
    operating_income  BIGINT      NULL COMMENT '영업이익(원)',
    net_income        BIGINT      NULL COMMENT '당기순이익(원)',
    net_income_owner  BIGINT      NULL COMMENT '지배주주 순이익(원, 없으면 당기순이익)',
    total_assets      BIGINT      NULL COMMENT '자산총계(원)',
    total_liabilities BIGINT      NULL COMMENT '부채총계(원)',
    total_equity      BIGINT      NULL COMMENT '자본총계(원)',
    equity_owner      BIGINT      NULL COMMENT '지배주주 자본(원, 없으면 자본총계)',
    operating_cf      BIGINT      NULL COMMENT '영업활동현금흐름(원)',
    capex             BIGINT      NULL COMMENT '유형자산 취득(원, 양수)',
    fcf               BIGINT      NULL COMMENT '잉여현금흐름 = 영업CF - CAPEX(원)',
    eps               DECIMAL(16,2) NULL COMMENT '주당순이익(원)',
    bps               DECIMAL(16,2) NULL COMMENT '주당순자산(원)',
    dps               DECIMAL(16,2) NULL COMMENT '보통주 주당 현금배당금(원, DART)',
    roe               DECIMAL(10,2) NULL COMMENT 'ROE(%)',
    debt_ratio        DECIMAL(10,2) NULL COMMENT '부채비율(%) = 부채 / 자본',
    op_margin         DECIMAL(10,2) NULL COMMENT '영업이익률(%)',
    net_margin        DECIMAL(10,2) NULL COMMENT '순이익률(%)',
    rcept_no          VARCHAR(14) NULL COMMENT 'DART 접수번호',
    cash_equiv        BIGINT      NULL COMMENT '현금및현금성자산(원, 기말, DART)',
    short_fin_assets  BIGINT      NULL COMMENT '단기금융상품/단기금융자산(원)',
    short_borrowings  BIGINT      NULL COMMENT '단기차입금(원)',
    current_ltd       BIGINT      NULL COMMENT '유동성장기부채 + 유동성사채(원)',
    long_borrowings   BIGINT      NULL COMMENT '장기차입금(원)',
    bonds             BIGINT      NULL COMMENT '사채(원)',
    lease_liab        BIGINT      NULL COMMENT '리스부채 유동+비유동(원)',
    currency          CHAR(3)     NULL COMMENT 'DART 재무제표 통화(KRW 외에는 외화 재무)',
    share_factor      DECIMAL(12,6) NULL COMMENT '현재 상장주식수 / 그 해 주식수(분할·병합·무상증자 비율, 아니면 1)',
    eps_adj           DECIMAL(16,2) NULL COMMENT '현재 주식수 기준 EPS = eps / share_factor',
    bps_adj           DECIMAL(16,2) NULL COMMENT '현재 주식수 기준 BPS',
    dps_adj           DECIMAL(16,2) NULL COMMENT '현재 주식수 기준 주당배당금',
    created_at        DATETIME    DEFAULT CURRENT_TIMESTAMP,
    updated_at        DATETIME    DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (stock_code, fiscal_year)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='가치투자 연간 재무';

-- 외부 API 조회 이력 (자료 없는 연도를 매일 다시 조회하지 않기 위함)
CREATE TABLE IF NOT EXISTS vi_fetch_log (
    source      VARCHAR(10) NOT NULL COMMENT 'KIS_FIN / DART',
    stock_code  VARCHAR(6)  NOT NULL,
    fiscal_year SMALLINT    NOT NULL,
    status      VARCHAR(10) NOT NULL COMMENT 'ok / nodata / error',
    message     VARCHAR(255) NULL,
    fetched_at  DATETIME    NOT NULL,
    PRIMARY KEY (source, stock_code, fiscal_year)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='외부 API 조회 이력';

-- 배치 실행 이력
CREATE TABLE IF NOT EXISTS vi_batch_log (
    id          INT AUTO_INCREMENT PRIMARY KEY,
    batch_name  VARCHAR(50) NOT NULL,
    started_at  DATETIME    NOT NULL,
    finished_at DATETIME    NULL,
    status      VARCHAR(10) NOT NULL COMMENT 'running / done / failed',
    total_cnt   INT NULL,
    success_cnt INT NULL,
    fail_cnt    INT NULL,
    message     TEXT NULL,
    INDEX idx_vi_batch_name (batch_name, started_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='가치투자 배치 이력';

-- 최근 4분기(TTM) 지배주주 순이익 (DART 분기·반기·사업보고서)
-- TTM = 올해 누적(ytd_cur) + 직전 연간(annual_prev) - 전년 같은 기간 누적(ytd_prev)
CREATE TABLE IF NOT EXISTS vi_fin_ttm (
    stock_code   VARCHAR(6)  NOT NULL,
    bsns_year    SMALLINT    NOT NULL COMMENT '기준 보고서 사업연도',
    quarter      TINYINT     NOT NULL COMMENT '1: 1분기, 2: 반기, 3: 3분기, 4: 사업보고서(연간)',
    fs_div       CHAR(3)     NULL COMMENT 'CFS / OFS',
    ytd_cur      BIGINT      NULL COMMENT '올해 누적 지배주주 순이익(원)',
    ytd_prev     BIGINT      NULL COMMENT '전년 같은 기간 누적(원)',
    annual_prev  BIGINT      NULL COMMENT '직전 사업연도 연간(원)',
    ni_ttm       BIGINT      NULL COMMENT '최근 4분기 지배주주 순이익(원)',
    updated_at   DATETIME    DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (stock_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='가치투자 TTM 순이익';

-- 시장 지수 수익률 (한투 업종지수 기간별 시세: 0001 코스피, 1001 코스닥)
CREATE TABLE IF NOT EXISTS vi_index_return (
    market      VARCHAR(10)   NOT NULL COMMENT 'KOSPI / KOSDAQ',
    base_date   DATE          NOT NULL,
    close_value DECIMAL(12,2) NULL COMMENT '지수',
    ret_1m      DECIMAL(10,2) NULL,
    ret_1y      DECIMAL(10,2) NULL,
    ret_3y      DECIMAL(10,2) NULL,
    PRIMARY KEY (market, base_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='가치투자 지수 수익률';
