"""미국 주식(S&P 1500 + 버핏 보유 종목) 일단위 수집 배치

0) 버크셔 해서웨이 13F(분기 보유 종목, 새 보고서가 있을 때만) → vi_us_13f_filing, vi_us_13f_holding, vi_us_cusip_map
   + config us.f13_extra_ciks 의 기관(브리지워터 등) 13F: 화면용으로만 저장, 수집 대상 종목에는 넣지 않음
1) 위키백과 S&P 500·400·600 목록 + 버핏 보유 종목 + SEC 거래소·CIK → vi_us_stock_master
2) 한투 해외 현재가상세·기간별시세                    → vi_us_stock_daily (종가, 시총, 수익률)
   한투 해외지수(SPX)                                 → vi_us_index_return
3) SEC companyfacts.zip 전체 묶음(주 1회) 중 대상 회사    → vi_us_fin_annual, vi_us_fin_ttm
4) 분할 조정, PER·PBR·ROE·배당수익률 계산             → vi_us_stock_daily

국내 배치(batch.collect)와 테이블이 완전히 분리되어 있어, 실패해도 국내 결과에는 영향이 없습니다.
사용법 (value 폴더에서):
  .venv/bin/python -m batch.collect_us                       # 전체
  .venv/bin/python -m batch.collect_us --tickers AAPL,KO,BRK.B   # 일부 종목만 (테스트)
  .venv/bin/python -m batch.collect_us --limit 20 --skip-sec
  .venv/bin/python -m batch.collect_us --only-13f bridgewater    # 13F 만 (all / buffett / 기관 이름 / CIK)
"""
from __future__ import annotations

import argparse
import hashlib
import logging
import math
import sys
from datetime import date, datetime, timedelta

from batch.brokers import returns
from batch.kis_overseas import EXCD_BY_SEC, MARKET_BY_EXCD, KisOverseasClient, symbol_variants
from batch import sec13f
from batch.us_sources import (GENERIC_UA, INDEX_CACHE, BulkFacts, SecClient, annual_rows, index_constituents,
                              is_financial, ttm_row)
from common.config import DATA_DIR, LOG_DIR, load_settings
from common.db import connect, read_df, upsert
from common.holdings import BUFFETT_CIK, holding_tickers
from common.region import US, ensure_us_schema

BATCH_NAME = "value_collect_us"
INDEX_CODES = {"SP500": "SPX"}
DEFAULT_INDEXES = ["S&P 500", "S&P 400", "S&P 600"]
OTHER_INDEX = "기타"  # 지수 목록에 없는 버핏 보유 종목
SPLIT_RATIOS = (2, 3, 4, 5, 6, 7, 8, 9, 10, 15, 20, 25, 50, 100)
SPLIT_TOLERANCE = 0.06
SPLIT_LATEST_TOLERANCE = 0.15  # 최근 사업연도 → 현재: 매입·증자 몫까지 허용(한투 PER 로 확인)

log = logging.getLogger("value.us")


def setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    log.setLevel(logging.INFO)
    log.handlers.clear()
    for handler in (logging.FileHandler(LOG_DIR / f"collect_us_{date.today():%Y%m%d}.log", encoding="utf-8"),
                    logging.StreamHandler(sys.stdout)):
        handler.setFormatter(fmt)
        log.addHandler(handler)


def refresh_home() -> None:
    try:
        from web_build.index import refresh
        refresh()
    except Exception as e:  # noqa: BLE001
        log.warning(f"첫 화면 갱신 실패: {e}")


# ---------------------------------------------------------------------- 1) 종목 목록
def build_universe(conn, sec: SecClient | None, exch: dict, cfg: dict, tickers: list[str] | None,
                   limit: int | None) -> list[dict]:
    ua = sec.user_agent if sec else GENERIC_UA
    max_age = int(cfg.get("list_refresh_days", 7))
    rows, seen = [], set()
    for name in cfg.get("indexes") or DEFAULT_INDEXES:
        try:
            got = index_constituents(name, DATA_DIR / INDEX_CACHE[name], ua, max_age)
        except Exception as e:  # noqa: BLE001
            if name == "S&P 500":
                raise
            log.warning(f"{name} 목록 받기 실패(이번에는 빼고 진행): {e}")
            continue
        added = [r for r in got if r["ticker"] not in seen]  # 두 지수에 걸친 종목은 앞(큰 지수) 기준
        seen.update(r["ticker"] for r in added)
        rows += added
        log.info(f"[목록] {name} {len(added)}개")
    # 지수 목록 밖의 버핏 보유 종목 (최근 두 분기 13F)
    extra = []
    try:
        for t in holding_tickers(str(cfg.get("buffett_cik", BUFFETT_CIK))):
            if t not in seen:
                seen.add(t)
                cik = exch.get(t, (None, ""))[0]
                extra.append({"ticker": t, "name": (sec.ticker_names.get(t) if sec else None) or t, "sector": None,
                              "sub_industry": None, "cik": cik, "index_name": OTHER_INDEX})
    except Exception as e:  # noqa: BLE001
        log.warning(f"버핏 보유 종목 목록 읽기 실패: {e}")
    if extra:
        log.info(f"[목록] 지수 밖 버핏 보유 {len(extra)}개: {', '.join(r['ticker'] for r in extra)}")
    rows += extra
    with conn.cursor() as cur:
        cur.execute(f"SELECT stock_code, excd, kis_symbol FROM {US.master}")
        known = {r["stock_code"]: r for r in cur.fetchall()}
    stocks = []
    for r in rows:
        t = r["ticker"]
        cik, ex = exch.get(t, (r.get("cik"), ""))
        k = known.get(t) or {}
        excd = k.get("excd") or EXCD_BY_SEC.get(ex)
        stocks.append({"code": t, "name": r["name"], "sector": r.get("sector") or None,
                       "sub_industry": r.get("sub_industry") or None, "cik": r.get("cik") or cik,
                       "excd": excd, "kis_symbol": k.get("kis_symbol"), "index_name": r.get("index_name"),
                       "is_financial": is_financial(r.get("sector"), r.get("sub_industry"))})
    if tickers:
        want = {t.upper() for t in tickers}
        stocks = [s for s in stocks if s["code"] in want]
        missing = want - {s["code"] for s in stocks}
        if missing:
            log.warning(f"대상 목록에 없는 티커: {sorted(missing)}")
    limit = limit or cfg.get("limit")
    return stocks[:limit] if limit else stocks


def save_master(conn, stocks: list[dict], full_run: bool) -> None:
    rows = [{"stock_code": s["code"], "stock_name": s["name"][:150],
             "market": MARKET_BY_EXCD.get(s["excd"] or "", "NYSE"),
             "excd": s["excd"], "kis_symbol": s["kis_symbol"], "cik": s["cik"], "sector_name": s["sector"],
             "sub_industry": s["sub_industry"], "index_name": s.get("index_name"),
             "is_financial": s["is_financial"], "is_active": 1} for s in stocks]
    with conn.cursor() as cur:
        if full_run:
            cur.execute(f"UPDATE {US.master} SET is_active = 0")
    upsert(conn, US.master, rows, ["stock_code"])
    conn.commit()


# ---------------------------------------------------------------------- 2) 시세
def _quote(kis: KisOverseasClient, s: dict) -> tuple[str, str, dict] | None:
    """저장된 거래소·표기부터 시도하고, 실패하면 다른 거래소·표기로 찾음"""
    exchanges = [e for e in [s.get("excd"), "NYS", "NAS", "AMS"] if e]
    symbols = [x for x in [s.get("kis_symbol"), *symbol_variants(s["code"])] if x]
    tried = set()
    for ex in dict.fromkeys(exchanges):
        for sym in dict.fromkeys(symbols):
            if (ex, sym) in tried:
                continue
            tried.add((ex, sym))
            try:
                q = kis.price_detail(ex, sym)
            except Exception as e:  # noqa: BLE001
                log.debug(f"{s['code']} {ex}/{sym}: {e}")
                q = {}
            if q:
                return ex, sym, q
    return None


def collect_daily(conn, kis: KisOverseasClient, stocks: list[dict]) -> tuple[int, int, date | None]:
    ok = fail = 0
    latest = None
    for i, s in enumerate(stocks, 1):
        try:
            found = _quote(kis, s)
            if not found:
                raise RuntimeError("한투 시세 없음(거래소·표기 확인 필요)")
            excd, sym, q = found
            if excd != s.get("excd") or sym != s.get("kis_symbol"):
                s["excd"], s["kis_symbol"] = excd, sym
                with conn.cursor() as cur:
                    cur.execute(f"UPDATE {US.master} SET excd=%s, kis_symbol=%s, market=%s WHERE stock_code=%s",
                                (excd, sym, MARKET_BY_EXCD.get(excd, excd), s["code"]))
            daily = kis.daily_bars(excd, sym, "0")
            monthly = kis.daily_bars(excd, sym, "2")
            if not daily:
                raise RuntimeError("일봉 없음")
            base_date, last_close = daily[-1]
            shares = q.get("shares")
            mcap = last_close * shares if shares else q.get("market_cap")
            row = {"stock_code": s["code"], "base_date": base_date, "close_price": round(last_close, 4),
                   "market_cap": int(mcap) if mcap else None, "listed_shares": int(shares) if shares else None,
                   "per": q.get("per"), "pbr": q.get("pbr"), "per_kis": q.get("per"), "pbr_kis": q.get("pbr"),
                   "eps": q.get("eps"), "bps": q.get("bps"),
                   **returns(last_close, daily, monthly, base_date)}
            upsert(conn, US.daily, [row], ["stock_code", "base_date"])
            conn.commit()
            latest = max(latest, base_date) if latest else base_date
            ok += 1
        except Exception as e:  # noqa: BLE001
            fail += 1
            log.warning(f"  {s['name']}({s['code']}) 시세 실패: {e}")
        if i % 50 == 0:
            log.info(f"[시세] {i}/{len(stocks)} (성공 {ok}, 실패 {fail})")
    log.info(f"[시세] 완료: 성공 {ok}, 실패 {fail}, 기준일 {latest}")
    return ok, fail, latest


def collect_index_returns(conn, kis: KisOverseasClient) -> None:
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
        except Exception as e:  # noqa: BLE001
            log.warning(f"[지수] {market} 수익률 조회 실패: {e}")
    if rows:
        upsert(conn, US.index, rows, ["market", "base_date"])
        conn.commit()
        log.info("[지수] " + ", ".join(f"{r['market']} 1년 {r['ret_1y']}%" for r in rows))


# ---------------------------------------------------------------------- 3) SEC 재무
def _fetch_log(conn, code: str, status: str, message: str | None = None) -> None:
    upsert(conn, US.fetch_log, [{"source": "SEC", "stock_code": code, "fiscal_year": 0, "status": status,
                                 "message": (message or "")[:250] or None, "fetched_at": datetime.now()}],
           ["source", "stock_code", "fiscal_year"])
    conn.commit()


def _save_company(conn, s: dict, facts: dict | None, years: int) -> bool:
    if not facts:
        _fetch_log(conn, s["code"], "nodata", "companyfacts 없음")
        return False
    rows = annual_rows(facts, years)
    if not rows:
        _fetch_log(conn, s["code"], "nodata", "연간 재무 없음")
        return False
    upsert(conn, US.fin, [{"stock_code": s["code"], **r} for r in rows], ["stock_code", "fiscal_year"])
    ttm = ttm_row(facts)
    if ttm:
        upsert(conn, US.ttm, [{"stock_code": s["code"], **ttm}], ["stock_code"])
    fm = rows[-1]["period_end"].month if rows[-1].get("period_end") else None
    with conn.cursor() as cur:
        cur.execute(f"UPDATE {US.master} SET fiscal_month=%s WHERE stock_code=%s", (fm, s["code"]))
    conn.commit()
    _fetch_log(conn, s["code"], "ok", f"{rows[0]['fiscal_year']}~{rows[-1]['fiscal_year']}")
    return True


def collect_sec_bulk(conn, sec: SecClient, stocks: list[dict], cfg: dict, force: bool = False) -> tuple[int, int, str]:
    """SEC companyfacts.zip 을 주 1회(sec_bulk_max_age_hours) 받아 대상 회사만 읽어 저장.
    같은 묶음을 같은 대상 목록으로 이미 처리했으면 건너뜀(대상이 바뀌면 다시 처리). force 면 바로 다시 받아 처리"""
    years = int(cfg.get("fin_years", 5))
    path = DATA_DIR / "sec" / "companyfacts.zip"
    marker = path.with_name("processed.txt")  # 마지막으로 처리한 묶음의 수정 시각
    try:
        note = sec.download_bulk(path, 0 if force else float(cfg.get("sec_bulk_max_age_hours", 160)))
    except Exception as e:  # noqa: BLE001
        note = f"SEC 묶음 받기 실패({type(e).__name__}: {str(e)[:120]})"
        if path.exists():
            note += ", 이전 파일 사용"
        log.warning(f"[SEC] {note}")
        if not path.exists():
            return 0, len(stocks), note
    log.info(f"[SEC] {note}")
    codes = ",".join(sorted(s["code"] for s in stocks))
    stamp = f"{int(path.stat().st_mtime)}:{hashlib.md5(codes.encode()).hexdigest()[:12]}"
    if not force and marker.exists() and marker.read_text().strip() == stamp:
        log.info("[SEC] 이번 묶음은 이미 처리했습니다. 다음 주기(또는 --force-sec)까지 재무 수집을 건너뜁니다.")
        return 0, 0, "SEC 재무 최신 상태(주 1회 갱신)"
    bulk = BulkFacts(path)
    saved = errors = 0
    try:
        for i, s in enumerate(stocks, 1):
            if not s.get("cik"):
                _fetch_log(conn, s["code"], "nodata", "CIK 없음")
                continue
            try:
                saved += _save_company(conn, s, bulk.get(s["cik"]), years)
            except Exception as e:  # noqa: BLE001
                conn.rollback()
                errors += 1
                _fetch_log(conn, s["code"], "error", f"{type(e).__name__}: {e}")
                log.warning(f"  {s['name']}({s['code']}) SEC 재무 처리 실패: {e}")
            if i % 100 == 0:
                log.info(f"[SEC] {i}/{len(stocks)} (저장 {saved}, 오류 {errors})")
    finally:
        bulk.close()
    if saved:
        marker.write_text(stamp)
    log.info(f"[SEC] 완료: 저장 {saved}, 오류 {errors}, 호출 {sec.calls}")
    return saved, errors, note


def collect_sec(conn, sec: SecClient, stocks: list[dict], cfg: dict, force: bool = False) -> tuple[int, int, str]:
    """회사별 API 방식 (config us.sec_source: api). refresh_days 가 지난 회사만 다시 받음"""
    refresh_days = int(cfg.get("sec_refresh_days", 7))
    years = int(cfg.get("fin_years", 5))
    with conn.cursor() as cur:
        cur.execute(f"SELECT stock_code FROM {US.fetch_log} WHERE source='SEC' AND status IN ('ok','nodata') "
                    f"AND fetched_at >= %s", (datetime.now() - timedelta(days=refresh_days),))
        recent = {r["stock_code"] for r in cur.fetchall()}
    todo = [s for s in stocks if force or s["code"] not in recent]
    todo = todo[:int(cfg.get("sec_daily_limit", 600))]
    log.info(f"[SEC] 대상 {len(todo)}개 (최근 {refresh_days}일 안에 받은 {len(recent)}개 제외)")
    saved = errors = blocked = 0
    for i, s in enumerate(todo, 1):
        if blocked >= 5:  # SEC 가 연속으로 막으면(403) 더 보내지 않음: 계속 보내면 차단이 길어짐
            log.warning("[SEC] 403 이 5번 연속이라 중단합니다. SEC_USER_AGENT 값이나 IP 차단 여부를 확인해 주세요.")
            errors += len(todo) - i + 1
            break
        if not s.get("cik"):
            _fetch_log(conn, s["code"], "nodata", "CIK 없음")
            continue
        try:
            saved += _save_company(conn, s, sec.company_facts(s["cik"]), years)
            blocked = 0
        except Exception as e:  # noqa: BLE001
            conn.rollback()
            errors += 1
            blocked = blocked + 1 if "403" in str(e) else 0
            _fetch_log(conn, s["code"], "error", f"{type(e).__name__}: {e}")
            log.warning(f"  {s['name']}({s['code']}) SEC 실패: {e}")
        if i % 50 == 0:
            log.info(f"[SEC] {i}/{len(todo)} (저장 {saved}, 오류 {errors}, 호출 {sec.calls})")
    log.info(f"[SEC] 완료: 저장 {saved}, 오류 {errors}, 호출 {sec.calls}")
    return saved, errors, ""


# ---------------------------------------------------------------------- 4) 분할 조정·지표
def split_factor(listed_shares, year_shares, tol: float = SPLIT_TOLERANCE) -> float:
    """현재 상장주식수 / 그 해 주식수가 분할·병합 비율에 가까우면 그 비율, 아니면 1"""
    c = split_candidates(listed_shares, year_shares, tol)
    return c[0] if c else 1.0


def split_candidates(cur_shares, past_shares, tol: float) -> list[float]:
    """cur/past 가 tol 안에 드는 분할·병합 비율들(가까운 순). 비율이 1 근처면 빈 목록"""
    try:
        cur, past = float(cur_shares), float(past_shares)
    except (TypeError, ValueError):
        return []
    if cur <= 0 or past <= 0:
        return []
    raw = cur / past
    if abs(raw - 1) <= tol:
        return []
    found = [(abs(raw / c - 1), c) for r in SPLIT_RATIOS for c in (r, 1 / r) if abs(raw / c - 1) <= tol]
    return [c for _, c in sorted(found)]


def fix_multi_class(conn) -> int:
    """GOOGL/GOOG, FOXA/FOX, NWSA/NWS 처럼 한 회사(CIK)가 여러 종류 주식으로 상장된 경우,
    한투 상장주식수는 그 종류 주식만이라 시가총액·주당 내재가치·분할 판단이 틀어짐.
    → 최근 기준일의 상장주식수를 SEC 회사 전체 주식수(최근 사업연도)로 바꾸고 시가총액 = 종가 × 전체 주식수"""
    with conn.cursor() as cur:
        cur.execute(f"""
            UPDATE {US.daily} d
            JOIN {US.master} m ON m.stock_code = d.stock_code
            JOIN (SELECT cik FROM {US.master} WHERE is_active = 1 AND cik IS NOT NULL
                  GROUP BY cik HAVING COUNT(*) > 1) mc ON mc.cik = m.cik
            JOIN (SELECT f.stock_code, f.shares FROM {US.fin} f
                  JOIN (SELECT stock_code, MAX(fiscal_year) y FROM {US.fin} WHERE shares > 0 GROUP BY stock_code) x
                    ON x.stock_code = f.stock_code AND x.y = f.fiscal_year) s ON s.stock_code = d.stock_code
            JOIN (SELECT stock_code, MAX(base_date) bd FROM {US.daily} GROUP BY stock_code) lb
              ON lb.stock_code = d.stock_code AND lb.bd = d.base_date
            SET d.listed_shares = s.shares, d.market_cap = ROUND(d.close_price * s.shares)
        """)
        n = cur.rowcount
    conn.commit()
    if n:
        log.info(f"[여러 종류 주식] {n}종목의 주식수·시가총액을 회사 전체 기준으로 맞춤")
    return n


def latest_split_factor(listed, base_shares, close, eps, per_kis, require_per: bool = False) -> float:
    """최근 사업연도 이후의 분할·병합 비율.
    자사주 매입·증자로 주식수가 함께 변하므로 허용 오차를 SPLIT_LATEST_TOLERANCE 로 넓히되,
    한투 PER 이 있으면 후보 중 (종가 / (EPS/비율)) 이 한투 PER 에 가장 가까운 것만 받아들임(1배 포함).
    한투 PER 이나 흑자 EPS 가 없으면 예전처럼 SPLIT_TOLERANCE 안에 들 때만 인정"""
    try:
        close, eps, per_kis = float(close), float(eps), float(per_kis)
        usable = close > 0 and eps > 0.01 and per_kis > 0
    except (TypeError, ValueError):
        usable = False
    if not usable:
        return 1.0 if require_per else split_factor(listed, base_shares)
    cands = split_candidates(listed, base_shares, SPLIT_LATEST_TOLERANCE)
    if not cands:
        return 1.0
    err = lambda f: abs(math.log(close / (eps / f) / per_kis))  # noqa: E731
    best = min([1.0] + cands, key=err)
    return best


def adjust_per_share(conn) -> int:
    """SEC 재무는 그 해 기준 주당 값이라 이후 분할이 반영되지 않았을 수 있음 → 현재 주식수 기준으로 맞춤.
    1) 최근 사업연도 주식수와 현재 상장주식수로 그 뒤의 분할 비율을 정하고(한투 PER 로 확인)
    2) 이전 연도는 최근 연도와 같은 기준으로 보되, 주당 값에 담긴 주식수가 최근 연도와 분할 비율만큼 다르면 더 조정"""
    with conn.cursor() as cur:
        cur.execute(f"""SELECT f.stock_code, f.fiscal_year, f.eps, f.bps, f.dps, f.shares, f.net_income_owner,
                               d.listed_shares, d.close_price, d.per_kis
                        FROM {US.fin} f
                        LEFT JOIN (SELECT d.stock_code, d.listed_shares, d.close_price, d.per_kis FROM {US.daily} d
                                   JOIN (SELECT stock_code, MAX(base_date) bd FROM {US.daily} GROUP BY stock_code) x
                                     ON x.stock_code = d.stock_code AND x.bd = d.base_date) d
                          ON d.stock_code = f.stock_code
                        ORDER BY f.stock_code, f.fiscal_year DESC""")
        rows = cur.fetchall()
    by_code: dict[str, list[dict]] = {}
    for r in rows:
        r = dict(r)
        implied = None
        if r["net_income_owner"] and r["eps"] and float(r["eps"]) > 0.01 and r["net_income_owner"] > 0:
            implied = float(r["net_income_owner"]) / float(r["eps"])
        r["implied"] = implied
        r["shares_f"] = float(r["shares"]) if r["shares"] and float(r["shares"]) > 0 else None
        by_code.setdefault(r["stock_code"], []).append(r)
    updates, changed = [], 0
    for code, years in by_code.items():
        top = years[0]
        # 최근 사업연도 이후의 분할: 최근 연도가 흑자이고 한투 PER 이 있을 때만 판단
        # (한투 상장주식수는 종류주·오류로 SEC 와 크게 다를 때가 있어, PER 로 확인할 수 없으면 손대지 않음)
        F = 1.0
        if top["implied"] and (top["shares_f"] or top["implied"]):
            F = latest_split_factor(top["listed_shares"], top["shares_f"] or top["implied"], top["close_price"], top["eps"],
                                    top["per_kis"], require_per=True)
        base_imp, base_sh = top["implied"], top["shares_f"]
        for y in years:
            # 이전 연도: 최근 연도와 같은 기준이면(SEC 가 보통 다시 실어 줌) F 그대로,
            # 주당 값에 담긴 주식수가 최근 연도와 분할 비율만큼 다르면 그만큼 더 조정 (흑자·EPS 0.10 이상만 판단)
            f = F
            if y is not top and base_imp and y["implied"] and float(y["eps"]) >= 0.10 and float(top["eps"]) >= 0.10:
                f = F * split_factor(base_imp, y["implied"])
            g = F
            if y is not top and base_sh and y["shares_f"]:
                g = F * split_factor(base_sh, y["shares_f"])
            changed += f != 1.0
            adj = [None if y[k] is None else round(float(y[k]) / f, 4) for k in ("eps", "dps")]
            bps_adj = None if y["bps"] is None else round(float(y["bps"]) / g, 4)
            updates.append((round(f, 6), adj[0], bps_adj, adj[1], code, y["fiscal_year"]))
    with conn.cursor() as cur:
        cur.executemany(f"UPDATE {US.fin} SET share_factor=%s, eps_adj=%s, bps_adj=%s, dps_adj=%s "
                        f"WHERE stock_code=%s AND fiscal_year=%s", updates)
    conn.commit()
    log.info(f"[주당 값 조정] {len(rows)}행 중 분할·병합 조정 {changed}행")
    return changed


def update_valuation(conn, base_date: date) -> None:
    """PER = 종가/최근 연간 EPS, PBR = 종가/최근 BPS, ROE·배당수익률 = 최근 사업연도 (SEC 값이 없으면 한투 값 유지)"""
    with conn.cursor() as cur:
        cur.execute(
            f"""
            UPDATE {US.daily} d
            JOIN (SELECT f.stock_code, COALESCE(f.eps_adj, f.eps) AS eps, COALESCE(f.bps_adj, f.bps) AS bps,
                         COALESCE(f.dps_adj, f.dps) AS dps, f.roe
                  FROM {US.fin} f
                  JOIN (SELECT stock_code, MAX(fiscal_year) AS y FROM {US.fin} GROUP BY stock_code) x
                    ON x.stock_code = f.stock_code AND x.y = f.fiscal_year) v
              ON v.stock_code = d.stock_code
            SET d.per = CASE WHEN v.eps IS NOT NULL AND v.eps <> 0 THEN ROUND(d.close_price / v.eps, 2) ELSE d.per END,
                d.pbr = CASE WHEN v.bps > 0 THEN ROUND(d.close_price / v.bps, 2) ELSE d.pbr END,
                d.roe = v.roe,
                d.div_yield = CASE WHEN v.dps IS NULL THEN NULL
                                   WHEN v.dps / d.close_price * 100 BETWEEN 0 AND 100
                                   THEN ROUND(v.dps / d.close_price * 100, 2) END
            WHERE d.base_date >= %s AND d.close_price > 0
            """,
            (base_date - timedelta(days=7),))
    conn.commit()


# ---------------------------------------------------------------------- 0) 버핏 보유 종목 (13F)
def f13_targets(cfg: dict) -> list[tuple[str, str, bool]]:
    """13F 를 받을 기관 [(이름, CIK, 버핏 여부)]. 버핏(buffett: true 일 때) + config us.f13_extra_ciks"""
    out = []
    if cfg.get("buffett", True):
        out.append(("buffett", str(cfg.get("buffett_cik", BUFFETT_CIK)).zfill(10), True))
    for name, cik in (cfg.get("f13_extra_ciks") or {}).items():
        c = str(cik).zfill(10)
        if c not in {x[1] for x in out}:
            out.append((str(name), c, False))
    return out


def collect_13f(conn, sec: SecClient, exch: dict, cfg: dict, cik: str | None = None, label: str = "buffett",
                main: bool = True, map_tickers: bool = True) -> str:
    """새 13F 보고서가 있으면 저장하고, 티커를 모르는 CUSIP 은 찾아 둠. 실패해도 배치는 계속.
    main=False(추가 기관)이면 최근 f13_extra_scan_limit 개 폴더만 보고, 기준 분기가 f13_extra_keep_days 안인 것만 저장"""
    cik = str(cik or cfg.get("buffett_cik", BUFFETT_CIK)).zfill(10)
    seen_path = DATA_DIR / "sec" / f"13f_seen_{cik}.json"
    seen = sec13f.load_seen(seen_path)
    with conn.cursor() as cur:
        cur.execute("SELECT accession FROM vi_us_13f_filing WHERE cik=%s", (cik,))
        known = {r["accession"] for r in cur.fetchall()}
    scan = int(cfg.get("f13_scan_limit", 150) if main else cfg.get("f13_extra_scan_limit", 40))
    oldest = None if main else date.today() - timedelta(days=int(cfg.get("f13_extra_keep_days", 400)))
    found = sec13f.find_new_filings(sec, cik, seen, scan)
    saved = 0
    for f in sorted(found, key=lambda x: x["filed"] or ""):
        p = f["primary"]
        if f["accession"] in known or not p["period"]:
            continue
        if oldest and p["period"] < oldest:
            continue  # 추가 기관의 오래된 분기는 받지 않음
        try:
            xml = sec.get_bytes(f["info_url"])
            rows = sec13f.parse_infotable(xml, p["period"]) if xml else []
            if not rows:
                raise RuntimeError("보유 표가 비어 있음")
            upsert(conn, "vi_us_13f_filing", [{
                "accession": f["accession"], "cik": cik, "filer_name": (p["filer_name"] or "")[:150] or None,
                "form_type": p["form_type"], "amendment_type": (p["amendment_type"] or "")[:20] or None,
                "period_end": p["period"], "filed_date": f["filed"], "holdings_cnt": len(rows),
                "total_value": sum(r["value_usd"] for r in rows)}], ["accession"])
            with conn.cursor() as cur:
                cur.execute("DELETE FROM vi_us_13f_holding WHERE accession=%s", (f["accession"],))
            upsert(conn, "vi_us_13f_holding", [{
                "accession": f["accession"], "cusip": r["cusip"][:9], "put_call": r["put_call"][:4],
                "issuer_name": (r["issuer_name"] or "")[:150] or None,
                "title_of_class": (r["title_of_class"] or "")[:80] or None, "share_type": (r["share_type"] or "")[:4] or None,
                "shares": r["shares"], "value_usd": r["value_usd"]} for r in rows], ["accession", "cusip", "put_call"])
            conn.commit()
            saved += 1
            log.info(f"[13F] {label} {p['form_type']} {p['period']} 기준 {len(rows)}종목 저장 ({f['accession']})")
        except Exception as e:  # noqa: BLE001
            conn.rollback()
            seen.discard(f["folder"])  # 다음 배치에서 다시 시도
            log.warning(f"[13F] {label} {f['accession']} 저장 실패: {e}")
    sec13f.save_seen(seen_path, seen)
    note = f"13F({label}) 새 보고서 {saved}건"
    if map_tickers:
        note += map_note(conn, sec, exch, cfg)
    return note


def map_note(conn, sec: SecClient, exch: dict, cfg: dict) -> str:
    mapped, unknown = map_cusips(conn, sec, exch, cfg)
    if unknown:
        log.warning(f"[13F] 티커를 찾지 못한 CUSIP {len(unknown)}개(config us.cusip_ticker 에 적어 주세요): "
                    + ", ".join(f"{c} {n}" for c, n in unknown[:40]) + (" ..." if len(unknown) > 40 else ""))
    return f", 티커 미확인 {len(unknown)}개" if unknown else ""


def map_cusips(conn, sec: SecClient, exch: dict, cfg: dict) -> tuple[int, list[tuple[str, str]]]:
    """13F 의 CUSIP → 티커: config(직접 지정) > OpenFIGI > SEC 회사명. 못 찾은 것은 7일 뒤 다시 시도"""
    overrides = {str(k).upper(): str(v).upper() for k, v in (cfg.get("cusip_ticker") or {}).items()}
    hold = read_df("""SELECT h.cusip, MAX(h.issuer_name) AS issuer_name, MAX(h.title_of_class) AS title_of_class
                      FROM vi_us_13f_holding h LEFT JOIN vi_us_cusip_map m ON m.cusip = h.cusip
                      WHERE m.cusip IS NULL OR (m.stock_code IS NULL AND m.updated_at < NOW() - INTERVAL 7 DAY)
                         OR m.source = 'config' OR h.cusip IN %(ov)s
                      GROUP BY h.cusip""", {"ov": tuple(overrides) or ("",)})
    if hold.empty:
        return 0, []
    rows = hold.to_dict("records")
    result: dict[str, tuple[str | None, str]] = {}
    for r in rows:
        if r["cusip"] in overrides:
            result[r["cusip"]] = (overrides[r["cusip"]], "config")
    todo = [r for r in rows if r["cusip"] not in result]
    figi = (sec13f.openfigi_tickers([r["cusip"] for r in todo], sleep_sec=float(cfg.get("openfigi_sleep_sec", 2.6)))
            if todo and cfg.get("use_openfigi", True) else {})
    for c, t in figi.items():
        result[c] = (t, "openfigi")
    todo = [r for r in todo if r["cusip"] not in result]
    if todo and sec and sec.ticker_names:
        for c, t in sec13f.map_by_name(todo, sec.ticker_names, exch).items():
            result[c] = (t, "name")
    unknown = [(r["cusip"], r["issuer_name"]) for r in rows if r["cusip"] not in result]
    upsert(conn, "vi_us_cusip_map",
           [{"cusip": c, "stock_code": t[:10] if t else None, "source": src, "updated_at": datetime.now()}
            for c, (t, src) in result.items()]
           + [{"cusip": c, "stock_code": None, "source": "none", "updated_at": datetime.now()} for c, _ in unknown],
           ["cusip"])
    conn.commit()
    if result:
        log.info(f"[13F] 티커 확인 {len(result)}개 (" + ", ".join(sorted({s for _, s in result.values()})) + ")")
    return len(result), unknown


# ---------------------------------------------------------------------- main
class _Only13FDone(Exception):
    """--only-13f: 13F 만 받고 나머지 단계는 건너뜀"""


def main() -> int:
    parser = argparse.ArgumentParser(description="미국 주식(S&P 1500 + 버핏 보유 종목) 일단위 수집 배치")
    parser.add_argument("--tickers", help="쉼표로 구분한 티커 (테스트용)")
    parser.add_argument("--limit", type=int, help="앞에서 N개만")
    parser.add_argument("--skip-daily", action="store_true", help="한투 시세 생략")
    parser.add_argument("--skip-sec", action="store_true", help="SEC 재무 생략")
    parser.add_argument("--force-sec", action="store_true", help="SEC 재무를 주기와 상관없이 지금 다시 받기")
    parser.add_argument("--only-13f", metavar="WHO", help="13F 만 받고 끝냄: all / buffett / config 기관 이름 / CIK")
    args = parser.parse_args()

    setup_logging()
    settings = load_settings()
    cfg = settings.get("us", {}) or {}
    tickers = [t.strip() for t in args.tickers.split(",")] if args.tickers else None

    conn = connect()
    ensure_us_schema(conn)
    with conn.cursor() as cur:
        cur.execute("INSERT INTO vi_batch_log (batch_name, started_at, status) VALUES (%s, %s, 'running')",
                    (BATCH_NAME + ("_13f" if args.only_13f else ""), datetime.now()))
        batch_id = cur.lastrowid
    conn.commit()
    refresh_home()

    status, notes, total, ok, fail = "failed", [], 0, 0, 0
    try:
        try:
            sec = SecClient(sleep_sec=float(cfg.get("sec_sleep_sec", 0.15)))
        except RuntimeError as e:
            sec = None
            notes.append("SEC_USER_AGENT 없음: 재무 수집 생략")
            log.warning(str(e))
        exch = {}
        if sec:
            try:
                exch = sec.ticker_exchange()
            except Exception as e:  # noqa: BLE001
                log.warning(f"SEC 티커·거래소 목록 실패(거래소는 한투 조회로 확인): {e}")
            if not tickers:
                who = (args.only_13f or "all").lower()
                targets = [x for x in f13_targets(cfg) if who in ("all", x[0].lower()) or who.lstrip("0") == x[1].lstrip("0")]
                if args.only_13f and not targets and who.isdigit():
                    targets = [(who, who.zfill(10), False)]
                for label, cik, is_main in targets:
                    try:
                        notes.append(collect_13f(conn, sec, exch, cfg, cik, label, is_main, map_tickers=False))
                    except Exception as e:  # noqa: BLE001
                        conn.rollback()
                        notes.append(f"13F({label}) 실패({type(e).__name__})")
                        log.warning(f"[13F] {label} 보유 종목 수집 실패(나머지는 계속): {e}")
                if targets:
                    try:
                        notes[-1] += map_note(conn, sec, exch, cfg)
                    except Exception as e:  # noqa: BLE001
                        conn.rollback()
                        log.warning(f"[13F] 티커 찾기 실패(다음 배치에서 다시): {e}")
        if args.only_13f:
            raise _Only13FDone
        stocks = build_universe(conn, sec, exch, cfg, tickers, args.limit)
        total = len(stocks)
        log.info(f"대상 종목: {total}개")
        save_master(conn, stocks, full_run=not tickers and not args.limit)

        base_date = None
        if not args.skip_daily:
            kis = KisOverseasClient(float(settings.get("api", {}).get("kis_sleep_sec", 0.1)))
            ok, fail, base_date = collect_daily(conn, kis, stocks)
            collect_index_returns(conn, kis)
        if sec and not args.skip_sec:
            if cfg.get("sec_source", "bulk") == "api":
                saved, errors, note = collect_sec(conn, sec, stocks, cfg, force=args.force_sec)
            else:
                saved, errors, note = collect_sec_bulk(conn, sec, stocks, cfg, force=args.force_sec)
            notes.append(f"SEC {saved}건(오류 {errors}, 호출 {sec.calls})" + (f" {note}" if note else ""))
            fail += errors  # 배치 이력의 실패 수에 SEC 실패도 포함
        fix_multi_class(conn)
        adjust_per_share(conn)
        with conn.cursor() as cur:
            cur.execute(f"SELECT MAX(base_date) AS bd FROM {US.daily}")
            bd = (cur.fetchone() or {}).get("bd")
        if bd:
            update_valuation(conn, bd)
        status = "done"
    except _Only13FDone:
        status = "done"
    except Exception as e:  # noqa: BLE001
        notes.append(f"{type(e).__name__}: {e}")
        log.exception("미국 배치 실패")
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
    refresh_home()
    log.info(f"미국 배치 종료: {status} {message}")
    return 0 if status == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
