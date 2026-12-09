"""가치투자 일단위 수집 배치

1) 키움 ka10099      : 코스피·코스닥 종목 목록, 업종명            → vi_stock_master
2) 키움 ka10001      : 종가, 시가총액, 상장주식수, PER, PBR, EPS, BPS, ROE
   한투 FHKST03010100: 일봉·월봉으로 1개월·1년·3년 수익률         → vi_stock_daily
3) 한투 재무 API     : 최근 5년 손익·재무상태·재무비율(연간)       → vi_fin_annual
4) DART 사업보고서   : 영업현금흐름, CAPEX, FCF, 주당배당금         → vi_fin_annual
   (3·4는 이미 받은 연도는 다시 받지 않으므로 첫 실행 이후에는 빠릅니다)

장 마감 후(18시 이후) 실행하세요. 사용법 (value 폴더에서):
  .venv/bin/python -m batch.collect                          # 전체
  .venv/bin/python -m batch.collect --codes 005930,000660    # 일부 종목만 (테스트)
  .venv/bin/python -m batch.collect --limit 50               # 시가총액 상위 50개만
  .venv/bin/python -m batch.collect --skip-fin --skip-dart   # 시세·지표만
"""
import argparse
import logging
import sys
from collections import Counter
from datetime import date, datetime, timedelta

from common.config import DATA_DIR, LOG_DIR, dart_api_key, load_settings
from common.db import connect, ensure_schema, upsert
from batch.brokers import KisClient, KiwoomClient, num, returns
from batch.dart import QUARTER_REPORT, DartClient, DartLimitReached, owner_ytd, parse_statement

BATCH_NAME = "value_collect"
FINANCIAL_SECTOR_WORDS = ("은행", "보험", "증권", "금융")
EOK = 100_000_000

log = logging.getLogger("value")


def setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    log.setLevel(logging.INFO)
    log.handlers.clear()
    for handler in (logging.FileHandler(LOG_DIR / f"collect_{date.today():%Y%m%d}.log", encoding="utf-8"),
                    logging.StreamHandler(sys.stdout)):
        handler.setFormatter(fmt)
        log.addHandler(handler)


def fiscal_window(settings: dict) -> list[int]:
    n_years = int(settings.get("fin", {}).get("years", 5))
    last_year = date.today().year - 1
    return list(range(last_year, last_year - n_years, -1))


def recent_logs(conn, source: str, statuses: tuple, days: int | None) -> set:
    sql = f"SELECT stock_code, fiscal_year FROM vi_fetch_log WHERE source=%s AND status IN ({','.join(['%s'] * len(statuses))})"
    params = [source, *statuses]
    if days is not None:
        sql += " AND fetched_at >= %s"
        params.append(datetime.now() - timedelta(days=days))
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return {(r["stock_code"], r["fiscal_year"]) for r in cur.fetchall()}


def fetch_log(conn, source: str, code: str, year: int, status: str, message: str | None = None) -> None:
    upsert(conn, "vi_fetch_log", [{"source": source, "stock_code": code, "fiscal_year": year, "status": status,
                                   "message": (message or "")[:250] or None, "fetched_at": datetime.now()}],
           ["source", "stock_code", "fiscal_year"])
    conn.commit()


# ---------------------------------------------------------------------- 1) 종목 목록
def build_universe(kiwoom: KiwoomClient, settings: dict, codes: list[str] | None, limit: int | None) -> list[dict]:
    uni = settings.get("universe", {})
    exclude = uni.get("exclude_keywords", [])
    stocks = []
    for market in uni.get("markets", ["KOSPI", "KOSDAQ"]):
        items = kiwoom.stock_list(market)
        kept = 0
        for it in items:
            code, name = str(it.get("code", "")).strip(), str(it.get("name", "")).strip()
            if len(code) != 6 or not code.isdigit():
                continue
            if not uni.get("include_preferred", False) and not code.endswith("0"):
                continue
            if any(k in name for k in exclude):
                continue
            sector = (it.get("upName") or "").strip() or None
            price, shares = num(it.get("lastPrice")), num(it.get("listCount"))
            stocks.append({
                "code": code, "name": name, "market": market, "sector": sector,
                "is_financial": int(any(w in (sector or "") for w in FINANCIAL_SECTOR_WORDS)),
                "cap_est": (price or 0) * (shares or 0),
            })
            kept += 1
        log.info(f"{market}: 전체 {len(items)}종목 중 {kept}종목 대상")
    stocks.sort(key=lambda s: s["cap_est"], reverse=True)

    if codes:
        return [s for s in stocks if s["code"] in codes]
    min_cap = (uni.get("min_market_cap_eok") or 0) * EOK
    stocks = [s for s in stocks if s["cap_est"] >= min_cap]
    limit = limit or uni.get("limit")
    return stocks[:limit] if limit else stocks


def save_master(conn, stocks: list[dict], full_run: bool) -> None:
    upsert(conn, "vi_stock_master",
           [{"stock_code": s["code"], "stock_name": s["name"], "market": s["market"], "sector_name": s["sector"],
             "is_financial": s["is_financial"], "is_active": 1} for s in stocks],
           ["stock_code"])
    if full_run and stocks:
        codes = [s["code"] for s in stocks]
        with conn.cursor() as cur:
            cur.execute(f"UPDATE vi_stock_master SET is_active=0 WHERE stock_code NOT IN ({','.join(['%s'] * len(codes))})",
                        codes)
    conn.commit()


# ---------------------------------------------------------------------- 2) 일별 지표
def collect_daily(conn, kiwoom: KiwoomClient, kis: KisClient, stocks: list[dict]) -> tuple[int, int, date | None]:
    today = date.today()
    ok = fail = 0
    batch, base_dates = [], Counter()
    for i, s in enumerate(stocks, 1):
        code = s["code"]
        try:
            info = kiwoom.basic_info(code)
            close = abs(num(info.get("cur_prc")) or 0) or None
            mac = num(info.get("mac"))            # 억원
            shares = num(info.get("flo_stk"))     # 천주
            try:
                daily = kis.price_bars(code, today - timedelta(days=45), today, "D")
                monthly = kis.price_bars(code, today - timedelta(days=365 * 3 + 45), today, "M")
            except Exception as e:  # 수익률만 실패하면 나머지는 저장
                log.warning(f"  {s['name']}({code}) 기간별 시세 실패: {e}")
                daily, monthly = [], []
            base_date = daily[-1][0] if daily else today
            base_dates[base_date] += 1
            batch.append({
                "stock_code": code,
                "base_date": base_date,
                "close_price": int(close) if close else None,
                "market_cap": int(mac * EOK) if mac else None,
                "listed_shares": int(shares * 1000) if shares else None,
                "per": num(info.get("per")), "pbr": num(info.get("pbr")),
                "eps": num(info.get("eps")), "bps": num(info.get("bps")), "roe": num(info.get("roe")),
                **returns(close, daily, monthly, base_date),
            })
            ok += 1
        except Exception as e:
            fail += 1
            log.error(f"  {s['name']}({code}) 지표 조회 실패: {e}")

        if batch and (len(batch) >= 50 or i == len(stocks)):
            upsert(conn, "vi_stock_daily", batch, ["stock_code", "base_date"])
            conn.commit()
            batch = []
        if i % 100 == 0 or i == len(stocks):
            log.info(f"[일별 지표] {i}/{len(stocks)} (성공 {ok}, 실패 {fail})")
    base = base_dates.most_common(1)[0][0] if base_dates else None
    return ok, fail, base


# ---------------------------------------------------------------------- 3) 한투 연간 재무
def _kis_fiscal_rows(kis: KisClient, code: str, years: list[int]) -> dict[int, dict]:
    merged: dict[str, dict] = {}
    for kind in ("income-statement", "balance-sheet", "financial-ratio"):
        for row in kis.finance(code, kind):
            ym = str(row.get("stac_yymm") or "")
            if len(ym) == 6:
                merged.setdefault(ym, {}).update(row)
    if not merged:
        return {}
    # 결산월이 아닌 행(진행 중인 연도의 누적치 등)은 제외: 가장 많이 나오는 월만 사용
    fiscal_mm = Counter(ym[4:] for ym in merged).most_common(1)[0][0]
    result = {}
    for ym, r in merged.items():
        if ym[4:] != fiscal_mm:
            continue
        year = int(ym[:4]) - (1 if int(fiscal_mm) <= 6 else 0)  # 3월 결산 등은 DART 사업연도와 맞춤
        if year not in years:
            continue

        def won(key):
            v = num(r.get(key))
            return int(v * EOK) if v is not None else None

        revenue, op, ni = won("sale_account"), won("bsop_prti"), won("thtr_ntin")
        result[year] = {
            "revenue": revenue, "operating_income": op, "net_income": ni, "net_income_owner": ni,
            "total_assets": won("total_aset"), "total_liabilities": won("total_lblt"),
            "total_equity": won("total_cptl"), "equity_owner": won("total_cptl"),
            "eps": num(r.get("eps")), "bps": num(r.get("bps")),
            "roe": num(r.get("roe_val")), "debt_ratio": num(r.get("lblt_rate")),
            "op_margin": round(op / revenue * 100, 2) if op is not None and revenue else None,
            "net_margin": round(ni / revenue * 100, 2) if ni is not None and revenue else None,
        }
    return result


def collect_kis_fin(conn, kis: KisClient, stocks: list[dict], settings: dict) -> tuple[int, int]:
    years = fiscal_window(settings)
    retry_days = int(settings.get("fin", {}).get("nodata_retry_days", 7))
    with conn.cursor() as cur:
        cur.execute("SELECT stock_code FROM vi_fin_annual WHERE fs_div='KIS' AND fiscal_year=%s", (years[0],))
        have_latest = {r["stock_code"] for r in cur.fetchall()}
    recent = recent_logs(conn, "KIS_FIN", ("ok", "nodata"), retry_days)

    saved = errors = streak = 0
    for i, s in enumerate(stocks, 1):
        code = s["code"]
        if code in have_latest or (code, years[0]) in recent:
            continue
        if streak >= 5:  # API 자체가 안 되는 경우(OPSQ0001 등) 전체 종목을 헛호출하지 않음
            log.warning("[한투 재무] 연속 5회 실패로 중단합니다. 재무는 DART 값으로 채웁니다.")
            break
        try:
            rows = _kis_fiscal_rows(kis, code, years)
            if rows:
                upsert(conn, "vi_fin_annual",
                       [{"stock_code": code, "fiscal_year": y, "fs_div": "KIS", **v} for y, v in rows.items()],
                       ["stock_code", "fiscal_year"])
                saved += len(rows)
            streak = 0
            fetch_log(conn, "KIS_FIN", code, years[0], "ok" if years[0] in rows else "nodata")
        except Exception as e:
            errors += 1
            streak += 1
            fetch_log(conn, "KIS_FIN", code, years[0], "error", str(e))
            log.warning(f"  {s['name']}({code}) 한투 재무 실패: {e}")
        if i % 100 == 0:
            log.info(f"[한투 재무] {i}/{len(stocks)} (저장 {saved}행, 오류 {errors})")
    log.info(f"[한투 재무] 완료: 저장 {saved}행, 오류 {errors}")
    return saved, errors


# ---------------------------------------------------------------------- 4) DART 현금흐름·배당
def collect_dart(conn, dart: DartClient, stocks: list[dict], settings: dict) -> tuple[int, int, str]:
    years = fiscal_window(settings)
    retry_days = int(settings.get("fin", {}).get("nodata_retry_days", 7))
    corp_map = dart.corp_codes(DATA_DIR / "corpCode.zip")
    done = recent_logs(conn, "DART", ("ok",), None) | recent_logs(conn, "DART", ("nodata",), retry_days)
    with conn.cursor() as cur:
        cur.execute("SELECT stock_code, fiscal_year FROM vi_fin_annual WHERE fs_div='KIS'")
        existing = {(r["stock_code"], r["fiscal_year"]) for r in cur.fetchall()}  # 한투 값이 있는 연도

    saved = errors = 0
    note = ""
    try:
        for i, s in enumerate(stocks, 1):
            code = s["code"]
            corp_code = corp_map.get(code)
            if not corp_code:
                continue
            if any((code, y) not in done for y in years):
                with conn.cursor() as cur:
                    cur.execute("UPDATE vi_stock_master SET corp_code=%s WHERE stock_code=%s", (corp_code, code))
            for year in years:
                if (code, year) in done:
                    continue
                try:
                    result = dart.annual_statement(corp_code, year)
                    if result is None:
                        fetch_log(conn, "DART", code, year, "nodata")
                        continue
                    fs_div, rows = result
                    parsed = parse_statement(rows)
                    if (code, year) in existing:  # 한투 값이 있으면 현금흐름만 채움
                        row = {k: parsed[k] for k in ("operating_cf", "capex", "fcf", "rcept_no")}
                    else:                         # 한투 값이 없으면 DART 값 전체 사용
                        row = {"fs_div": fs_div, **parsed}
                    row["dps"] = dart.dividend_per_share(corp_code, year)
                    upsert(conn, "vi_fin_annual", [{"stock_code": code, "fiscal_year": year, **row}],
                           ["stock_code", "fiscal_year"])
                    fetch_log(conn, "DART", code, year, "ok")
                    saved += 1
                except DartLimitReached:
                    raise
                except Exception as e:
                    errors += 1
                    fetch_log(conn, "DART", code, year, "error", str(e))
                    log.warning(f"  {s['name']}({code}) {year} DART 실패: {e}")
            if i % 100 == 0:
                log.info(f"[DART] {i}/{len(stocks)} (저장 {saved}, 오류 {errors}, 호출 {dart.calls})")
    except DartLimitReached as e:
        note = f"{e}. 남은 종목은 다음 배치에서 이어서 수집합니다."
        log.warning(note)
    conn.commit()
    log.info(f"[DART] 완료: 저장 {saved}, 오류 {errors}, 호출 {dart.calls}")
    return saved, errors, note


# ---------------------------------------------------------------------- 5) 지수 수익률
INDEX_CODES = {"KOSPI": "0001", "KOSDAQ": "1001"}


def collect_index_returns(conn, kis: KisClient) -> None:
    """코스피·코스닥 지수의 1개월(일봉)·1년·3년(월봉) 수익률"""
    today = date.today()
    rows = []
    for market, code in INDEX_CODES.items():
        try:
            daily = kis.index_bars(code, today - timedelta(days=45), today, "D")
            monthly = kis.index_bars(code, today - timedelta(days=365 * 3 + 45), today, "M")
            if not daily:
                raise RuntimeError("일봉 없음")
            base_date, last = daily[-1]
            rows.append({"market": market, "base_date": base_date, "close_value": last,
                         **returns(last, daily, monthly, base_date)})
        except Exception as e:
            log.warning(f"[지수] {market} 수익률 조회 실패: {e}")
    if rows:
        upsert(conn, "vi_index_return", rows, ["market", "base_date"])
        conn.commit()
        log.info(f"[지수] " + ", ".join(f"{r['market']} 1년 {r['ret_1y']}%" for r in rows))


# ---------------------------------------------------------------------- 6) TTM 순이익
def latest_quarter(today: date) -> tuple[int, int]:
    """오늘 기준 공시가 끝났을 가장 최근 보고서 (사업연도, 분기). 4 = 사업보고서
    공시 기한: 1분기 5/15, 반기 8/14, 3분기 11/14, 사업보고서 3/31 (12월 결산 기준)"""
    y = today.year
    if today >= date(y, 11, 20):
        return y, 3
    if today >= date(y, 8, 20):
        return y, 2
    if today >= date(y, 5, 20):
        return y, 1
    if today >= date(y, 4, 5):
        return y - 1, 4
    return y - 1, 3


def _prev_quarter(year: int, q: int) -> tuple[int, int]:
    return (year, q - 1) if q > 1 else (year - 1, 4)


def collect_dart_ttm(conn, dart: DartClient, stocks: list[dict], settings: dict) -> tuple[int, int, str]:
    """최근 4분기 지배주주 순이익. 이미 최신 분기로 계산된 종목은 건너뜀"""
    retry_days = int(settings.get("fin", {}).get("nodata_retry_days", 7))
    target = latest_quarter(date.today())
    corp_map = dart.corp_codes(DATA_DIR / "corpCode.zip")
    with conn.cursor() as cur:
        cur.execute("SELECT stock_code, bsns_year, quarter FROM vi_fin_ttm")
        have = {r["stock_code"]: (r["bsns_year"], r["quarter"]) for r in cur.fetchall()}
        cur.execute("SELECT stock_code, fiscal_year, net_income_owner FROM vi_fin_annual WHERE net_income_owner IS NOT NULL")
        annual = {(r["stock_code"], r["fiscal_year"]): r["net_income_owner"] for r in cur.fetchall()}
    tried = recent_logs(conn, "DART_Q", ("nodata", "error"), retry_days)

    saved = errors = 0
    note = ""
    try:
        for i, s in enumerate(stocks, 1):
            code = s["code"]
            corp_code = corp_map.get(code)
            if not corp_code or have.get(code, (0, 0)) >= target:
                continue
            year, q = target
            for _ in range(2):  # 최신 보고서가 없으면 한 분기 전 보고서까지
                key = year * 10 + q
                if have.get(code, (0, 0)) >= (year, q):
                    break
                if (code, key) in tried:
                    year, q = _prev_quarter(year, q)
                    continue
                try:
                    if q == 4:  # 사업보고서: TTM = 연간
                        ni = annual.get((code, year))
                        if ni is None:
                            break  # 연간 재무가 들어온 뒤 다음 배치에서 계산
                        row = {"fs_div": None, "ytd_cur": ni, "ytd_prev": None, "annual_prev": None, "ni_ttm": ni}
                    else:
                        if annual.get((code, year - 1)) is None:
                            break  # 직전 연간 순이익이 아직 없으면 DART 호출 없이 다음 배치로
                        result = dart.periodic_statement(corp_code, year, QUARTER_REPORT[q])
                        if result is None:
                            fetch_log(conn, "DART_Q", code, key, "nodata")
                            year, q = _prev_quarter(year, q)
                            continue
                        fs_div, rows = result
                        cur_ytd, prev_ytd = owner_ytd(rows)
                        annual_prev = annual.get((code, year - 1))
                        if cur_ytd is None or prev_ytd is None or annual_prev is None:
                            raise LookupError(f"계산 불가(누적 {cur_ytd}, 전년누적 {prev_ytd}, 전년연간 {annual_prev})")
                        row = {"fs_div": fs_div, "ytd_cur": int(cur_ytd), "ytd_prev": int(prev_ytd),
                               "annual_prev": int(annual_prev), "ni_ttm": int(cur_ytd + annual_prev - prev_ytd)}
                    upsert(conn, "vi_fin_ttm", [{"stock_code": code, "bsns_year": year, "quarter": q, **row}],
                           ["stock_code"])
                    fetch_log(conn, "DART_Q", code, key, "ok")
                    saved += 1
                    break
                except DartLimitReached:
                    raise
                except LookupError as e:
                    fetch_log(conn, "DART_Q", code, key, "nodata", str(e))
                    break
                except Exception as e:
                    errors += 1
                    fetch_log(conn, "DART_Q", code, key, "error", str(e))
                    log.warning(f"  {s['name']}({code}) TTM 실패: {e}")
                    break
            if i % 200 == 0:
                log.info(f"[DART TTM] {i}/{len(stocks)} (저장 {saved}, 오류 {errors}, 호출 {dart.calls})")
    except DartLimitReached as e:
        note = f"TTM: {e}. 남은 종목은 다음 배치에서 이어서 수집합니다."
        log.warning(note)
    conn.commit()
    log.info(f"[DART TTM] 완료: 기준 {target[0]}년 {target[1]}분기, 저장 {saved}, 오류 {errors}, 호출 {dart.calls}")
    return saved, errors, note


def update_div_yield(conn, base_date: date) -> None:
    """최근 사업연도 주당배당금 / 종가 (0~100% 밖의 값은 단위 오류로 보고 비움)"""
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE vi_stock_daily d
            JOIN (SELECT f.stock_code, f.dps FROM vi_fin_annual f
                  JOIN (SELECT stock_code, MAX(fiscal_year) AS y FROM vi_fin_annual
                        WHERE dps IS NOT NULL GROUP BY stock_code) x
                    ON x.stock_code = f.stock_code AND x.y = f.fiscal_year) v
              ON v.stock_code = d.stock_code
            SET d.div_yield = CASE WHEN v.dps / d.close_price * 100 BETWEEN 0 AND 100
                                   THEN ROUND(v.dps / d.close_price * 100, 2) END
            WHERE d.base_date = %s AND d.close_price > 0
            """,
            (base_date,))
    conn.commit()


# ---------------------------------------------------------------------- main
def main() -> int:
    parser = argparse.ArgumentParser(description="가치투자 일단위 수집 배치")
    parser.add_argument("--codes", help="쉼표로 구분한 종목코드 (테스트용)")
    parser.add_argument("--limit", type=int, help="시가총액 상위 N개만")
    parser.add_argument("--skip-daily", action="store_true", help="시세·지표 수집 생략")
    parser.add_argument("--skip-fin", action="store_true", help="한투 재무 수집 생략")
    parser.add_argument("--skip-dart", action="store_true", help="DART 현금흐름·배당 수집 생략")
    args = parser.parse_args()

    setup_logging()
    settings = load_settings()
    codes = [c.strip() for c in args.codes.split(",")] if args.codes else None

    conn = connect()
    ensure_schema(conn)
    with conn.cursor() as cur:
        cur.execute("INSERT INTO vi_batch_log (batch_name, started_at, status) VALUES (%s, %s, 'running')",
                    (BATCH_NAME, datetime.now()))
        batch_id = cur.lastrowid
    conn.commit()

    status, notes, total, ok, fail = "failed", [], 0, 0, 0
    try:
        api = settings.get("api", {})
        kiwoom = KiwoomClient(api.get("kiwoom_sleep_sec", 0.25))
        kis = KisClient(api.get("kis_sleep_sec", 0.1))

        stocks = build_universe(kiwoom, settings, codes, args.limit)
        total = len(stocks)
        log.info(f"대상 종목: {total}개")
        save_master(conn, stocks, full_run=not codes and not args.limit)

        base_date = None
        if not args.skip_daily:
            ok, fail, base_date = collect_daily(conn, kiwoom, kis, stocks)
        if not args.skip_daily:
            collect_index_returns(conn, kis)
        if not args.skip_fin:
            saved, errors = collect_kis_fin(conn, kis, stocks, settings)
            notes.append(f"한투 재무 {saved}행(오류 {errors})")
        if not args.skip_dart:
            key = dart_api_key()
            if key:
                dcfg = settings.get("dart", {})
                total_limit = int(dcfg.get("daily_call_limit", 18000))
                ttm_limit = min(int(dcfg.get("ttm_call_limit", 6000)), total_limit)
                # TTM 을 먼저 일부 한도로 받고, 남은 한도로 연간 재무(현금흐름·배당)를 받음
                dart_q = DartClient(key, dcfg.get("sleep_sec", 0.1), ttm_limit)
                saved, errors, note = collect_dart_ttm(conn, dart_q, stocks, settings)
                notes.append(f"DART TTM {saved}건(오류 {errors}, 호출 {dart_q.calls})")
                if note:
                    notes.append(note)
                dart = DartClient(key, dcfg.get("sleep_sec", 0.1), max(total_limit - dart_q.calls, 1))
                saved, errors, note = collect_dart(conn, dart, stocks, settings)
                notes.append(f"DART {saved}건(오류 {errors}, 호출 {dart.calls})")
                if note:
                    notes.append(note)
            else:
                notes.append("DART_API_KEY 없음: 현금흐름 수집 생략")
                log.warning("value/.env 에 DART_API_KEY 가 없어 현금흐름·배당 수집을 건너뜁니다.")
        if base_date:
            update_div_yield(conn, base_date)
        status = "done"
    except Exception as e:
        notes.append(f"{type(e).__name__}: {e}")
        log.exception("배치 실패")
    finally:
        message = " / ".join(notes)
        try:
            conn.rollback()
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE vi_batch_log SET finished_at=%s, status=%s, total_cnt=%s, success_cnt=%s, fail_cnt=%s, "
                    "message=%s WHERE id=%s",
                    (datetime.now(), status, total, ok, fail, message[:2000], batch_id))
            conn.commit()
        finally:
            conn.close()
    log.info(f"배치 종료: {status} {message}")
    return 0 if status == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
