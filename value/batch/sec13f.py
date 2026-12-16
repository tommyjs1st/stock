"""기관 보유 종목 보고서(SEC Form 13F) 수집: 버크셔 해서웨이(버핏) + config us.f13_extra_ciks(브리지워터 등)

- SEC 공시 보관소(www.sec.gov/Archives, companyfacts.zip 과 같은 경로)의 회사 폴더 목록에서
  아직 확인하지 않은 공시 폴더만 열어 13F-HR(정정 13F-HR/A 포함)을 찾습니다.
- 13F 표지(primary_doc.xml)에서 기준 분기 말·공시 종류·정정 종류를, 보유 표(informationTable XML)에서
  종목별 주식수·평가액을 읽어 vi_us_13f_filing / vi_us_13f_holding 에 저장합니다.
- 13F 에는 티커가 없고 증권번호(CUSIP)만 있어 OpenFIGI(무료 공개 API)로 티커를 찾고 vi_us_cusip_map 에 저장합니다.
  못 찾으면 SEC 티커 목록의 회사명으로 맞추고, 그래도 안 되면 config.yaml us.cusip_ticker 에 직접 적습니다.

13F 는 분기 말 기준이며 분기가 끝나고 45일 안에 공개됩니다. 미국 상장 주식만 담깁니다.
"""
from __future__ import annotations

import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime
from pathlib import Path

import requests

ARCHIVE_DIR = "https://www.sec.gov/Archives/edgar/data/{cik}/"
OPENFIGI_URL = "https://api.openfigi.com/v3/mapping"
FORMS = ("13F-HR", "13F-HR/A")

log = logging.getLogger("value.us")


def _strip_ns(root: ET.Element) -> ET.Element:
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def _text(el: ET.Element | None, path: str) -> str | None:
    if el is None:
        return None
    found = el.find(path)
    return found.text.strip() if found is not None and found.text else None


def _date(s: str | None) -> date | None:
    if not s:
        return None
    for fmt in ("%m-%d-%Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s.strip(), fmt).date()
        except ValueError:
            pass
    return None


def parse_primary(xml: bytes) -> dict:
    """13F 표지: 공시 종류, 기준 분기 말, 정정 종류, 보유 종목 수·총액, 제출자 이름"""
    root = _strip_ns(ET.fromstring(xml))
    return {
        "form_type": _text(root, ".//submissionType"),
        "period": _date(_text(root, ".//periodOfReport") or _text(root, ".//reportCalendarOrQuarter")),
        "amendment_type": _text(root, ".//amendmentInfo/amendmentType"),
        "filer_name": _text(root, ".//filingManager/name"),
        "entry_total": _text(root, ".//summaryPage/tableEntryTotal"),
        "value_total": _text(root, ".//summaryPage/tableValueTotal"),
    }


def parse_infotable(xml: bytes, period: date | None) -> list[dict]:
    """보유 표 → CUSIP·풋콜 별로 합친 행 (운용역별로 나뉜 줄을 합침)"""
    root = _strip_ns(ET.fromstring(xml))
    # 2022년 4분기 보고서부터 평가액이 달러, 그 전에는 천 달러
    mult = 1000 if period and period < date(2022, 12, 31) else 1
    agg: dict[tuple[str, str], dict] = {}
    for it in root.iter("infoTable"):
        cusip = (_text(it, "cusip") or "").upper()
        if not cusip:
            continue
        put_call = (_text(it, "putCall") or "").upper()
        key = (cusip, put_call)
        r = agg.setdefault(key, {"cusip": cusip, "put_call": put_call, "issuer_name": _text(it, "nameOfIssuer"),
                                 "title_of_class": _text(it, "titleOfClass"), "shares": 0, "value_usd": 0,
                                 "share_type": _text(it, "shrsOrPrnAmt/sshPrnamtType")})
        try:
            r["shares"] += int(float(_text(it, "shrsOrPrnAmt/sshPrnamt") or 0))
            r["value_usd"] += int(float(_text(it, "value") or 0) * mult)
        except ValueError:
            pass
    return list(agg.values())


def _accession(folder: str) -> str:
    f = folder.zfill(18)
    return f"{f[:10]}-{f[10:12]}-{f[12:]}"


def find_new_filings(sec, cik: str, seen: set[str], scan_limit: int = 60) -> list[dict]:
    """회사 공시 폴더 중 아직 보지 않은 것(최근 것부터 scan_limit 개)을 열어 13F 만 골라 반환.
    반환: [{accession, folder, filed, info_url, primary(dict)}]. 13F 가 아닌 폴더도 seen 에 넣음"""
    cik_num = str(int(cik))
    data = sec.get_json(ARCHIVE_DIR.format(cik=cik_num) + "index.json") or {}
    items = [it for it in (data.get("directory") or {}).get("item", []) if it.get("type") in ("folder.gif", "dir")]
    items.sort(key=lambda it: it.get("last-modified") or "", reverse=True)
    out = []
    for it in items[:scan_limit]:
        folder = it.get("name")
        if not folder or folder in seen:
            continue
        found = _check_folder(sec, ARCHIVE_DIR.format(cik=cik_num) + folder + "/", it)
        seen.add(folder)  # 확인을 마친 폴더만 (도중에 실패하면 다음 배치에서 다시 확인)
        if found:
            out.append({"accession": _accession(folder), "folder": folder, **found})
    return out


def _check_folder(sec, base: str, item: dict) -> dict | None:
    idx = sec.get_json(base + "index.json") or {}
    names = [f.get("name") for f in (idx.get("directory") or {}).get("item", []) if f.get("name")]
    if "primary_doc.xml" not in names:
        return None
    prim = sec.get_bytes(base + "primary_doc.xml")
    if not prim:
        return None
    try:
        p = parse_primary(prim)
    except ET.ParseError:
        return None
    if p["form_type"] not in FORMS:
        return None
    xmls = [n for n in names if n.lower().endswith(".xml") and n != "primary_doc.xml"]
    # 보유 표 파일 이름은 제각각 (form13fInfoTable.xml, 12345.xml 등): info 가 들어간 이름 우선
    xmls.sort(key=lambda n: (0 if "info" in n.lower() else 1, n))
    if not xmls:
        return None
    return {"filed": (item.get("last-modified") or "")[:10] or None, "info_url": base + xmls[0], "primary": p}


# ---------------------------------------------------------------------- CUSIP → 티커
_SUFFIX = re.compile(r"\b(INC|CORP|CORPORATION|CO|COMPANY|LTD|PLC|LLC|LP|HLDGS?|HOLDINGS?|GROUP|NEW|DEL|THE|SA|NV|AG|CL\s+[A-C]|COM)\b")


def norm_name(s: str | None) -> str:
    s = re.sub(r"[^A-Z0-9 ]", " ", (s or "").upper().replace("&", " AND "))
    return " ".join(_SUFFIX.sub(" ", s).split())


def openfigi_tickers(cusips: list[str], timeout: int = 30, sleep_sec: float = 0.0) -> dict[str, str]:
    """OpenFIGI 로 CUSIP → 미국 티커 (키 없이 요청당 10개, 분당 25회). 실패하면 받은 데까지만.
    sleep_sec: 요청 사이 대기(초). 한도 초과(429)면 1분 쉬고 한 번 더 시도"""
    out: dict[str, str] = {}
    for i in range(0, len(cusips), 10):
        chunk = cusips[i:i + 10]
        body = [{"idType": "ID_CUSIP", "idValue": c, "exchCode": "US"} for c in chunk]
        if i and sleep_sec:
            time.sleep(sleep_sec)
        try:
            res = requests.post(OPENFIGI_URL, json=body, timeout=timeout,
                                headers={"Content-Type": "application/json"})
            if res.status_code == 429:
                time.sleep(61)
                res = requests.post(OPENFIGI_URL, json=body, timeout=timeout,
                                    headers={"Content-Type": "application/json"})
            if res.status_code == 429:
                log.warning(f"[13F] OpenFIGI 요청 한도 초과: 남은 CUSIP {len(cusips) - i}개는 다음 배치에서 다시 찾습니다")
                break
            res.raise_for_status()
            for c, r in zip(chunk, res.json()):
                data = (r or {}).get("data") or []
                stocks = [d for d in data if (d.get("securityType2") or d.get("marketSector")) in ("Common Stock", "Equity")] or data
                if stocks and stocks[0].get("ticker"):
                    out[c] = stocks[0]["ticker"].upper().replace("/", ".").replace(" ", ".")
        except Exception as e:  # noqa: BLE001
            log.warning(f"[13F] OpenFIGI 조회 실패: {type(e).__name__}: {e}")
            break
    return out


def map_by_name(rows: list[dict], ticker_names: dict[str, str], ticker_cik: dict[str, tuple]) -> dict[str, str]:
    """SEC 티커 목록의 회사명과 같으면 그 티커 (같은 회사에 여러 종류 주식이 있으면 CL A/B/C 로 고름)"""
    by_name: dict[str, list[str]] = {}
    for t, n in ticker_names.items():
        by_name.setdefault(norm_name(n), []).append(t)
    out = {}
    for r in rows:
        cands = by_name.get(norm_name(r.get("issuer_name")), [])
        if not cands:
            continue
        if len(cands) > 1:
            m = re.search(r"CL(?:ASS)?\s*([A-C])", (r.get("title_of_class") or "").upper())
            if m:  # 종류(CL A/B/C)가 적혀 있으면 BRK.B 처럼 그 글자로 끝나는 티커가 하나일 때만
                pick = [t for t in cands if t.endswith("." + m.group(1))]
                cands = pick if len(pick) == 1 else []
            elif len({ticker_cik.get(t, ("",))[0] for t in cands}) > 1:
                cands = []  # 서로 다른 회사
            else:
                cands = []  # 같은 회사의 여러 종류 주식인데 어느 것인지 모름 → OpenFIGI·config 에 맡김
        if cands:
            out[r["cusip"]] = cands[0]
    return out


def load_seen(path: Path) -> set[str]:
    try:
        return set(json.loads(path.read_text()))
    except Exception:  # noqa: BLE001
        return set()


def save_seen(path: Path, seen: set[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted(seen)))
