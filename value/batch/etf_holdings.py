"""ETF 보유 내역 분기 스냅샷: 브리지워터 올웨더 ETF(ALLW, State Street SPDR)

- 운용사(SSGA) 의 일별 보유 내역 엑셀(holdings-daily-us-en-<fund>.xlsx)을 받아 종목마다 자산군을 붙여
  vi_us_etf_holding 에, 자산군 노출(펀드 페이지의 Fund Asset Allocation, 명목 기준이라 합계 100% 초과)을
  vi_us_etf_snapshot 에 저장합니다. 노출을 페이지에서 못 읽으면 보유 내역 분류 합계로 대신하고 exposure_source='holdings'.
- 분기에 한 번: 오늘 기준 직전 분기말이 속한 분기(예: 2027-01-05 → 2026Q4)의 스냅샷이 없을 때만 받습니다.
  분기가 바뀐 뒤 첫 배치에서 받으므로 파일 기준일은 분기말 직후 영업일 근처이고, quarter 에 분기 이름이 붙습니다.
- 분기 규칙 밖에서 받은 스냅샷(처음 설치한 날이 분기 중간이거나 --force)은 quarter 가 NULL 이고 화면에 기준일로만 표시되며
  직전 분기 비교에 쓰지 않습니다. 분기말 뒤 label_window_days(기본 30일)가 지났고 그 분기말 이후 스냅샷이 이미 있으면
  그 분기는 지난 것으로 보고 받지 않습니다(예: 2026-12-14 최초 수집 → 2026Q3 건너뜀, 다음은 2027년 1월 2026Q4).
- 미국 배치(run_us.sh) 끝에서 실행되며, 실패해도 다른 배치에는 영향이 없습니다.

사용법 (value 폴더에서):
  .venv/bin/python -m batch.etf_holdings            # 이번 분기 스냅샷이 없을 때만
  .venv/bin/python -m batch.etf_holdings --force    # 지금 바로 다시 받기 (분기 이름 없이 기준일로 저장)
  .venv/bin/python -m batch.etf_holdings --dry-run [--today 2027-01-04]   # 받을지 판단만 출력
"""
from __future__ import annotations

import argparse
import html
import io
import json
import logging
import re
import sys
from datetime import date, datetime

import pandas as pd
import requests

from common.config import LOG_DIR, load_settings
from common.db import connect, upsert
from common.region import ensure_us_schema

BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/120.0 Safari/537.36")
# 펀드별 주소 (config us.etf_holdings.urls 로 덮어쓰기 가능)
FUND_URLS = {
    "ALLW": {
        "holdings": "https://www.ssga.com/library-content/products/fund-data/etfs/us/holdings-daily-us-en-allw.xlsx",
        "page": "https://www.ssga.com/us/en/intermediary/etfs/state-street-spdr-bridgewater-all-weather-etf-allw",
    },
}

GROUPS = ["주식 ETF", "물가연동채", "국채·단기채", "회사채", "현금·MMF", "선물", "통화", "스왑·기타"]
_MON = r"(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\d{2}"
_CURRENCIES = ("DOLLAR", "POUND", "STERLING", "YEN", "EURO CURRENCY", "FRANC", "KRONA", "KRONE", "YUAN", "RENMINBI",
               "WON", "PESO", "RUPEE", "REAL", "RAND", "ZLOTY", "FORINT", "SHEKEL", "LIRA")
# (정규식, 분류) 위에서부터 처음 맞는 것. config us.etf_holdings.rules 가 이 앞에 붙습니다.
DEFAULT_RULES: list[tuple[str, str]] = [
    (r"\b(TRS|SWAP|SWAPTION)\b", "스왑·기타"),
    (r"\bFUT(URE|URES|R)?\b|\bFUT\b|" + _MON + r"$", "선물"),
    (r"MONEY MARKET|^US DOLLAR$|^CASH\b|\bREPO\b", "현금·MMF"),
    (r"TSY INFL|\bTII\b|\bTIPS\b|\bCPI\b|INFL(ATION)?[- ]?(IX|INDEX|LINKED)|\bILB\b", "물가연동채"),
    (r"TREASURY (BILL|NOTE|BOND)|^T(REASURY)? BILL|^US TREASURY|^UNITED STATES TREAS|\bTSY\b|\bGILT\b|\bBUND\b|\bJGB\b",
     "국채·단기채"),
    (r"\b(" + "|".join(_CURRENCIES) + r")\b", "통화"),
    (r"\bETF\b|\bSPDR\b|\bISHARES\b|\bVANGUARD\b|\bPORTFOLIO\b", "주식 ETF"),
    (r"\b(CORP|INC|LLC|PLC|LTD|CO)\b.*\d+(\.\d+)?$|\bSR (UNSEC|SECURED)\b|\bMTN\b", "회사채"),
]
# 주식 ETF 가 추적하는 지수 (화면에 이름 옆에 표시). config us.etf_holdings.tracks 로 추가
ETF_TRACKS = {
    "SPYM": "S&P 500 · 미국 대형주",
    "SPLG": "S&P 500 · 미국 대형주",
    "SPEM": "S&P 신흥국 BMI · 신흥국 주식",
    "GXC": "S&P 중국 BMI · 중국 주식",
    "SPDW": "S&P 선진국(미국 제외) BMI",
    "SPTM": "S&P 1500 · 미국 전체",
}

log = logging.getLogger("value.etf")


def setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    log.setLevel(logging.INFO)
    log.handlers.clear()
    for handler in (logging.FileHandler(LOG_DIR / f"etf_holdings_{date.today():%Y%m%d}.log", encoding="utf-8"),
                    logging.StreamHandler(sys.stdout)):
        handler.setFormatter(fmt)
        log.addHandler(handler)


# ---------------------------------------------------------------------- 분류
def classify(name: str | None, ticker: str | None = None, identifier: str | None = None,
             rules: list | None = None) -> str:
    """보유 종목 이름(과 티커·식별자)으로 자산군 분류. rules: [(정규식, 분류)] 가 기본 규칙보다 먼저 적용"""
    n = " ".join(str(name or "").upper().split())
    t = str(ticker or "").upper().strip()
    for pat, group in list(rules or []) + DEFAULT_RULES:
        if re.search(pat, n):
            return group
    if t and t != "-" and t in ETF_TRACKS:
        return "주식 ETF"
    if str(identifier or "").startswith("999"):  # SSGA 의 통화·현금 가짜 식별자
        return "통화"
    return "스왑·기타"


def config_rules(cfg: dict) -> list[tuple[str, str]]:
    out = []
    for r in cfg.get("rules") or []:
        if isinstance(r, dict) and r.get("pattern") and r.get("group"):
            out.append((str(r["pattern"]).upper(), str(r["group"])))
        elif isinstance(r, (list, tuple)) and len(r) == 2:
            out.append((str(r[0]).upper(), str(r[1])))
    return out


# ---------------------------------------------------------------------- 분기
def quarter_end(quarter: str) -> date:
    y, q = int(quarter[:4]), int(quarter[-1])
    return date(y, 3, 31) if q == 1 else date(y, 6, 30) if q == 2 else date(y, 9, 30) if q == 3 else date(y, 12, 31)


def decide(snaps: list[dict], today: date, window_days: int = 30) -> tuple[bool, str | None, str]:
    """이번 배치에서 받을지 판단. snaps: [{as_of, quarter}] (이 펀드의 기존 스냅샷)
    반환: (받을지, 붙일 분기 이름 또는 None, 이유)"""
    q = snapshot_quarter(today)
    qend = quarter_end(q)
    if any(s.get("quarter") == q for s in snaps):
        return False, q, f"{q} 분기 스냅샷이 이미 있음"
    late = (today - qend).days > window_days
    after = [s for s in snaps if s["as_of"] and s["as_of"] > qend]
    if late and after:
        return False, q, (f"{q} 분기말({qend}) 뒤 {window_days}일이 지났고 그 뒤 스냅샷({max(s['as_of'] for s in after)})이 "
                          f"이미 있어 이 분기는 지난 것으로 봄")
    if late and not snaps:
        return True, None, f"처음 수집인데 분기말({qend}) 뒤 {window_days}일이 지나 분기 중간 스냅샷(기준일만 표시)으로 저장"
    return True, q, f"{q} 분기 스냅샷이 없어 받음"


def snapshot_quarter(today: date | None = None) -> str:
    """오늘 기준 직전 분기말이 속한 분기 (예: 2026-12-16 → 2026Q3, 2027-01-04 → 2026Q4)"""
    d = today or date.today()
    q = (d.month - 1) // 3  # 이번 분기 번호 0~3 → 직전 분기
    return f"{d.year - 1}Q4" if q == 0 else f"{d.year}Q{q}"


# ---------------------------------------------------------------------- 받기·읽기
def _get(url: str, timeout: int = 60) -> requests.Response:
    res = requests.get(url, headers={"User-Agent": BROWSER_UA, "Accept": "*/*"}, timeout=timeout)
    res.raise_for_status()
    return res


def _num(v):
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    s = str(v).replace(",", "").replace("%", "").strip()
    if s in ("", "-", "--"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_holdings_xlsx(content: bytes) -> dict:
    """SSGA 보유 내역 엑셀 → {fund_name, as_of, rows:[{name,ticker,identifier,weight_pct,market_value,...}]}"""
    raw = pd.read_excel(io.BytesIO(content), header=None, dtype=object)
    meta, header_idx = {}, None
    for i, r in raw.iterrows():
        first = str(r.iloc[0] or "").strip()
        if first == "Name" and any(str(v).strip() == "Weight" for v in r.tolist()):
            header_idx = i
            break
        if first.endswith(":"):
            meta[first[:-1].strip().lower()] = str(r.iloc[1] or "").strip()
    if header_idx is None:
        raise RuntimeError("보유 내역 표의 머리글(Name, Weight)을 찾지 못함: 파일 형식이 바뀌었는지 확인")
    cols = [str(c).strip() for c in raw.iloc[header_idx].tolist()]
    body = raw.iloc[header_idx + 1:].copy()
    body.columns = cols
    rows = []
    for _, r in body.iterrows():
        name = r.get("Name")
        if name is None or (isinstance(name, float) and pd.isna(name)) or not str(name).strip():
            break  # 표 끝 (아래는 안내문)
        ticker = str(r.get("Ticker") or "").strip()
        ident = str(r.get("Identifier") or r.get("CUSIP") or r.get("ISIN") or r.get("SEDOL") or "").strip()
        rows.append({
            "name": " ".join(str(name).split())[:150],
            "ticker": None if ticker in ("", "-", "nan") else ticker[:20],
            "identifier": None if ident in ("", "-", "nan") else ident[:20],
            "weight_pct": _num(r.get("Weight")),
            "market_value": _num(r.get("Market Value")),
            "notional_value": _num(r.get("Notional Value")),
            "shares_or_par": _num(r.get("Shares Held") or r.get("Par Value")),
        })
    m = re.search(r"(\d{1,2}-[A-Za-z]{3}-\d{4})", meta.get("holdings", ""))
    as_of = datetime.strptime(m.group(1), "%d-%b-%Y").date() if m else None
    return {"fund_name": meta.get("fund name"), "ticker": meta.get("ticker symbol"), "as_of": as_of, "rows": rows}


def parse_exposure(page_html: str) -> tuple[list[dict], date | None]:
    """펀드 페이지의 Fund Asset Allocation (숨은 입력칸 id=fund-asset-allocation 의 JSON) → 자산군 노출"""
    m = re.search(r'id="fund-asset-allocation"\s+value="([^"]*)"', page_html)
    if not m:
        return [], None
    data = json.loads(html.unescape(m.group(1)))
    out = []
    for a in data.get("attrArray") or []:
        name = ((a.get("name") or {}).get("value") or "").strip()
        w = a.get("weight") or {}
        pct = _num(w.get("originalValue")) if w.get("originalValue") is not None else _num(w.get("value"))
        if name and pct is not None:
            out.append({"asset_class": name, "pct": round(pct, 4)})
    as_of = None
    s = data.get("asOfDateSimple") or ""
    for fmt in ("%b %d %Y", "%B %d %Y", "%d-%b-%Y"):
        try:
            as_of = datetime.strptime(s.strip(), fmt).date()
            break
        except ValueError:
            pass
    return out, as_of


def exposure_from_holdings(rows: list[dict]) -> list[dict]:
    """노출을 페이지에서 못 읽을 때: 분류별 평가액 비중 합계 (선물·스왑은 명목가치/순자산으로 대신)"""
    nav = sum(r["market_value"] or 0 for r in rows if r["asset_group"] not in ("선물", "스왑·기타")) or 1
    agg: dict[str, float] = {}
    for r in rows:
        if r["asset_group"] in ("선물", "스왑·기타"):
            v = (r["notional_value"] or 0) / nav * 100
        else:
            v = r["weight_pct"] or 0
        agg[r["asset_group"]] = agg.get(r["asset_group"], 0) + v
    return [{"asset_class": g, "pct": round(agg[g], 4)} for g in GROUPS if g in agg]


# ---------------------------------------------------------------------- 저장
def existing_snapshots(conn, fund: str) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute("SELECT as_of, quarter FROM vi_us_etf_snapshot WHERE fund=%s ORDER BY as_of", (fund,))
        return list(cur.fetchall())


def ensure_nullable_quarter(conn) -> None:
    """처음 만든 테이블은 quarter 가 NOT NULL 이었음 → NULL 허용으로 바꿈 (분기 규칙 밖 스냅샷)"""
    with conn.cursor() as cur:
        cur.execute("""SELECT IS_NULLABLE FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE()
                       AND TABLE_NAME='vi_us_etf_snapshot' AND COLUMN_NAME='quarter'""")
        r = cur.fetchone()
        if r and r["IS_NULLABLE"] == "NO":
            cur.execute("ALTER TABLE vi_us_etf_snapshot MODIFY quarter VARCHAR(7) NULL "
                        "COMMENT '스냅샷 분기 (직전 분기말이 속한 분기, 예 2026Q3). 분기 규칙 밖에서 받은 것은 NULL'")
    conn.commit()


def collect_fund(conn, fund: str, cfg: dict, quarter: str | None) -> str:
    urls = {**FUND_URLS.get(fund, {}), **((cfg.get("urls") or {}).get(fund) or {})}
    if not urls.get("holdings"):
        raise RuntimeError(f"{fund}: 보유 내역 주소가 없음 (config us.etf_holdings.urls 에 적어 주세요)")
    parsed = parse_holdings_xlsx(_get(urls["holdings"]).content)
    if not parsed["rows"]:
        raise RuntimeError(f"{fund}: 보유 내역이 비어 있음")
    as_of = parsed["as_of"] or date.today()
    rules = config_rules(cfg)
    rows = [{**r, "asset_group": classify(r["name"], r["ticker"], r["identifier"], rules)} for r in parsed["rows"]]

    exposure, exp_as_of, source = [], None, "page"
    if urls.get("page"):
        try:
            exposure, exp_as_of = parse_exposure(_get(urls["page"]).text)
        except Exception as e:  # noqa: BLE001
            log.warning(f"[ETF] {fund} 펀드 페이지에서 자산군 노출 읽기 실패: {type(e).__name__}: {e}")
    if not exposure:
        exposure, exp_as_of, source = exposure_from_holdings(rows), as_of, "holdings"
        log.warning(f"[ETF] {fund} 자산군 노출을 페이지에서 못 읽어 보유 내역 분류 합계로 대신합니다")

    with conn.cursor() as cur:
        cur.execute("DELETE FROM vi_us_etf_holding WHERE fund=%s AND as_of=%s", (fund, as_of))
        if quarter:  # 같은 분기 이름의 다른 날짜 스냅샷은 지움 (분기당 하나만)
            cur.execute("SELECT as_of FROM vi_us_etf_snapshot WHERE fund=%s AND quarter=%s AND as_of<>%s", (fund, quarter, as_of))
            for old in [r["as_of"] for r in cur.fetchall()]:
                cur.execute("DELETE FROM vi_us_etf_holding WHERE fund=%s AND as_of=%s", (fund, old))
                cur.execute("DELETE FROM vi_us_etf_snapshot WHERE fund=%s AND as_of=%s", (fund, old))
    upsert(conn, "vi_us_etf_snapshot", [{
        "fund": fund, "as_of": as_of, "quarter": quarter, "fund_name": (parsed["fund_name"] or "")[:150] or None,
        "exposure_json": json.dumps(exposure, ensure_ascii=False), "exposure_as_of": exp_as_of,
        "exposure_source": source, "holdings_cnt": len(rows),
        "total_value": round(sum(r["market_value"] or 0 for r in rows if r["asset_group"] not in ("선물", "스왑·기타")), 2),
        "fetched_at": datetime.now()}], ["fund", "as_of"])
    upsert(conn, "vi_us_etf_holding", [{"fund": fund, "as_of": as_of, "row_no": i + 1, **r} for i, r in enumerate(rows)],
           ["fund", "as_of", "row_no"])
    conn.commit()
    groups: dict[str, float] = {}
    for r in rows:
        groups[r["asset_group"]] = groups.get(r["asset_group"], 0) + (r["weight_pct"] or 0)
    log.info(f"[ETF] {fund} {quarter or '분기 이름 없음'} 기준일 {as_of} {len(rows)}행 저장, 노출({source}) "
             + ", ".join(f"{e['asset_class']} {e['pct']:.2f}%" for e in exposure)
             + " / 분류별 비중 " + ", ".join(f"{g} {v:.2f}%" for g, v in groups.items()))
    return f"{fund} {quarter or '-'} {as_of} {len(rows)}행"


def main() -> int:
    parser = argparse.ArgumentParser(description="ETF 보유 내역 분기 스냅샷 (브리지워터 올웨더 ALLW)")
    parser.add_argument("--force", action="store_true", help="분기 규칙과 상관없이 지금 받기 (분기 이름 없이 기준일로 저장)")
    parser.add_argument("--dry-run", action="store_true", help="받을지 판단만 출력")
    parser.add_argument("--today", help="--dry-run 에서 오늘 날짜 가정 (YYYY-MM-DD)")
    parser.add_argument("--funds", help="쉼표로 구분한 ETF 티커 (기본: config us.etf_holdings.funds)")
    args = parser.parse_args()
    setup_logging()
    cfg = ((load_settings().get("us") or {}).get("etf_holdings") or {})
    if not cfg.get("enabled", True) and not args.force:
        log.info("[ETF] config us.etf_holdings.enabled 가 false 라 건너뜁니다")
        return 0
    for t, desc in (cfg.get("tracks") or {}).items():
        ETF_TRACKS[str(t).upper()] = str(desc)
    funds = [f.strip().upper() for f in (args.funds.split(",") if args.funds else cfg.get("funds") or ["ALLW"])]
    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()
    window = int(cfg.get("label_window_days", 30))
    conn = connect()
    failed = 0
    try:
        ensure_us_schema(conn)
        ensure_nullable_quarter(conn)
        for fund in funds:
            if args.force:
                go, quarter, why = True, None, "--force: 분기 이름 없이 기준일로 저장"
            else:
                go, quarter, why = decide(existing_snapshots(conn, fund), today, window)
            log.info(f"[ETF] {fund} {today}: {'받음' if go else '건너뜀'} ({why})" + (" [dry-run]" if args.dry_run else ""))
            if not go or args.dry_run:
                continue
            try:
                collect_fund(conn, fund, cfg, quarter)
            except Exception as e:  # noqa: BLE001
                conn.rollback()
                failed += 1
                log.warning(f"[ETF] {fund} 수집 실패: {type(e).__name__}: {e}")
    finally:
        conn.close()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
