"""올웨더 화면: 브리지워터 올웨더 ETF(ALLW) 자산군 노출과 보유 내역 (web_private/allweather.html, web/allweather.php)

batch/etf_holdings.py 가 분기에 한 번 저장한 스냅샷(vi_us_etf_snapshot, vi_us_etf_holding)을 읽어
위에는 자산군 노출 막대(명목 기준, 합계 100% 초과 = 레버리지), 아래에는 분류별 보유 내역과 직전 분기 비중을 보여 줍니다.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pandas as pd

from batch.etf_holdings import ETF_TRACKS, FUND_URLS, GROUPS
from common.config import load_settings
from common.db import read_df
from web_build.common import esc, page, region_tabs, write_page

FUND = "ALLW"
EXPOSURE_KO = {"Global Nominal Bonds": "글로벌 명목채권", "Global Equities": "글로벌 주식",
               "Inflation Linked Bonds": "물가연동채", "Commodities": "원자재"}
GROUP_NOTE = {
    "선물": "선물의 비중은 그날까지의 평가손익(증거금 정산분)이라 실제 노출이 아닙니다. 노출 크기는 명목가치를 보세요"
            "(운용사 파일의 선물 평가액은 명목가치와 같아 평가액 칸은 비워 둡니다).",
    "스왑·기타": "총수익스와프(TRS)도 비중은 평가손익이며, 명목가치가 실제 노출입니다(BCOMTR = 블룸버그 원자재 지수).",
    "통화": "외화 현금·환헤지 잔액입니다. 음수는 선물 정산 등으로 빌린 외화입니다.",
}
_MON = re.compile(r"\s*(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\d{2}$")


def _snapshots(fund: str) -> pd.DataFrame:
    try:
        return read_df("SELECT * FROM vi_us_etf_snapshot WHERE fund=%s ORDER BY as_of DESC", (fund,))
    except Exception as e:  # noqa: BLE001
        if getattr(e, "args", None) and e.args[0] == 1146:  # 테이블 없음
            return pd.DataFrame()
        raise


def _holdings(fund: str, as_of) -> pd.DataFrame:
    h = read_df("SELECT * FROM vi_us_etf_holding WHERE fund=%s AND as_of=%s ORDER BY row_no", (fund, as_of))
    for c in ("weight_pct", "market_value", "notional_value", "shares_or_par"):
        h[c] = pd.to_numeric(h[c], errors="coerce")
    return h


def _s(v) -> str:
    return "" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v).strip()


def _key(r) -> str:
    """직전 분기와 맞출 열쇠: 선물은 만기월이 바뀌므로 이름에서 월물을 뗀 것, 나머지는 식별자(없으면 이름)"""
    if r["asset_group"] == "선물":
        return "F:" + _MON.sub("", _s(r["name"])).strip()
    return _s(r["identifier"]) or _s(r["name"])


def _n(v, d=2, sign=False) -> str:
    if v is None or pd.isna(v):
        return '<span class="muted">-</span>'
    s = f"{v:+,.{d}f}" if sign else f"{v:,.{d}f}"
    if sign:
        cls = "pos" if v > 0.005 else "neg" if v < -0.005 else "muted"
        return f'<span class="{cls}">{s}</span>'
    return s


def _m(v) -> str:
    """달러 → 백만 달러"""
    return _n(None if v is None or pd.isna(v) else v / 1e6, 1)


def _exposure(snap) -> list[dict]:
    try:
        return json.loads(snap["exposure_json"] or "[]")
    except (TypeError, ValueError):
        return []


def build() -> Path:
    cfg = ((load_settings().get("us") or {}).get("etf_holdings") or {})
    tracks = {**ETF_TRACKS, **{str(k).upper(): str(v) for k, v in (cfg.get("tracks") or {}).items()}}
    snaps = _snapshots(FUND)
    head = f"""
{region_tabs("analysis", None, "allweather")}
<h1>올웨더 <span class="muted" style="font-size:14px">브리지워터 올웨더 ETF (ALLW)</span></h1>
"""
    if snaps.empty:
        body = head + '<p class="muted">아직 ALLW 보유 내역을 받지 않았습니다. 미국 배치가 한 번 돌고 나면 채워집니다.</p>'
        return write_page("allweather.html", page("올웨더", "allweather.html", body))

    cur = snaps.iloc[0]
    labeled = _s(cur["quarter"]) != ""
    # 직전 분기 비교는 분기 이름이 있는 스냅샷끼리만 (분기 중간·수동 수집 스냅샷은 비교하지 않음)
    older = snaps.iloc[1:]
    older = older[older["quarter"].notna() & (older["quarter"].astype(str) != "")]
    prev = older.iloc[0] if labeled and len(older) else None
    if labeled:
        snap_title = f"{_s(cur['quarter'])} 분기 스냅샷 · {cur['as_of']} 기준"
    else:
        kind = "최초 수집" if len(snaps) == 1 or cur["as_of"] == snaps["as_of"].min() else "수동 수집"
        snap_title = f"{cur['as_of']} 기준 ({kind}, 분기 중간)"
    h = _holdings(FUND, cur["as_of"])
    ph = _holdings(FUND, prev["as_of"]) if prev is not None else pd.DataFrame(columns=h.columns)
    prev_w: dict[str, float] = {}
    for _, r in ph.iterrows():
        prev_w[_key(r)] = prev_w.get(_key(r), 0) + (r["weight_pct"] or 0)
    cur_keys = {_key(r) for _, r in h.iterrows()}

    # ---- 자산군 노출 막대
    exp = _exposure(cur)
    pexp = {e["asset_class"]: e["pct"] for e in _exposure(prev)} if prev is not None else {}
    total = sum(e["pct"] for e in exp)
    scale = max([e["pct"] for e in exp] + [100.0])
    bars = "".join(
        f'<div class="expo-row"><span class="expo-lbl">{esc(EXPOSURE_KO.get(e["asset_class"], e["asset_class"]))}'
        f' <span class="muted">{esc(e["asset_class"])}</span></span>'
        f'<span class="expo-bar"><span style="width:{max(e["pct"], 0) / scale * 100:.1f}%"></span></span>'
        f'<b class="expo-val">{e["pct"]:.1f}%</b>'
        + (f'<span class="muted expo-prev">직전 {pexp[e["asset_class"]]:.1f}%</span>' if e["asset_class"] in pexp else "")
        + "</div>" for e in exp)
    src_note = ("SSGA 펀드 페이지의 Fund Asset Allocation" if cur["exposure_source"] == "page"
                else "펀드 페이지에서 노출을 읽지 못해 보유 내역 분류 합계로 대신 계산한 값(선물·스와프는 명목가치)")
    exp_html = (f"""<h2>자산군 노출 <span class="muted" style="font-size:12px">명목 기준 · {esc(cur["exposure_as_of"] or cur["as_of"])} · {esc(src_note)}</span></h2>
<div class="expo">{bars}</div>
<p class="caption">합계 <b>{total:.1f}%</b>: 순자산 1달러로 약 {total / 100:.2f}달러어치 자산에 노출된다는 뜻입니다.
선물·스와프로 채권·원자재 노출을 늘려 위험(변동성)이 비슷해지도록 맞추는 올웨더의 레버리지 구조라 합계가 100%를 넘습니다.</p>"""
                if exp else '<p class="muted">자산군 노출 정보가 없습니다.</p>')

    # ---- 분류별 보유 내역
    first_q = prev is None
    rows_html = []
    for g in GROUPS + sorted(set(h["asset_group"].dropna()) - set(GROUPS)):
        gh = h[h["asset_group"] == g]
        if gh.empty:
            continue
        gw = gh["weight_pct"].sum()
        gpw = None if first_q else float(ph[ph["asset_group"] == g]["weight_pct"].sum())  # 직전 분기 같은 분류 합계
        rows_html.append(
            f'<tr class="grp"><td class="txt" colspan="2"><b>{esc(g)}</b> <span class="muted">{len(gh)}종목</span></td>'
            f'<td><b>{_n(gw)}</b></td><td><b>{"" if g == "선물" else _m(gh["market_value"].sum())}</b></td>'
            f'<td>{_m(gh["notional_value"].sum()) if gh["notional_value"].notna().any() else ""}</td>'
            f'<td>{"" if first_q else _n(gpw)}</td><td>{"" if first_q else _n(gw - gpw, 2, True)}</td></tr>')
        if g in GROUP_NOTE:
            rows_html.append(f'<tr><td class="txt muted" colspan="7" style="font-size:12px;white-space:normal">※ {esc(GROUP_NOTE[g])}</td></tr>')
        for _, r in gh.sort_values("weight_pct", ascending=False).iterrows():
            t = _s(r["ticker"])
            track = f' <span class="tag">{esc(tracks[t.upper()])}</span>' if g == "주식 ETF" and t.upper() in tracks else ""
            k = _key(r)
            if first_q:
                pw, chg = "", ""
            elif k in prev_w:
                pw, chg = _n(prev_w[k]), _n((r["weight_pct"] or 0) - prev_w[k], 2, True)
            else:
                pw, chg = '<span class="muted">-</span>', '<span class="tag" style="background:#dafbe1;color:#1a7f37">신규</span>'
            rows_html.append(
                f'<tr><td class="txt" title="{esc(_s(r["identifier"]))}">{esc(r["name"])}{track}</td><td class="txt">{esc(t)}</td>'
                f'<td>{_n(r["weight_pct"])}</td><td>{"" if g == "선물" else _m(r["market_value"])}</td>'
                f'<td>{_m(r["notional_value"]) if pd.notna(r["notional_value"]) else ""}</td><td>{pw}</td><td>{chg}</td></tr>')
    gone = [] if first_q else [r for _, r in ph.iterrows() if _key(r) not in cur_keys]
    gone_html = ""
    if gone:
        gone_html = ("<h2>직전 분기에만 있던 종목</h2><table class=\"mini\"><tr><th>종목</th><th>분류</th><th>직전 비중(%)</th></tr>"
                     + "".join(f'<tr><td>{esc(r["name"])}</td><td>{esc(r["asset_group"])}</td><td>{_n(r["weight_pct"])}</td></tr>'
                               for r in gone) + "</table>")

    url = FUND_URLS.get(FUND, {}).get("page", "")
    if not first_q:
        prev_txt = f"직전 분기 스냅샷 {esc(prev['quarter'])} ({esc(prev['as_of'])})와 비교"
    elif labeled:
        prev_txt = "직전 분기: 없음 (다음 분기 스냅샷부터 비교합니다)"
    else:
        prev_txt = "분기 중간 스냅샷이라 직전 분기와 비교하지 않습니다 (분기가 바뀐 뒤 첫 배치에서 분기 스냅샷을 받습니다)"
    caption = (f"<b>{esc(snap_title)}</b> · {len(h)}종목 · "
               f"순자산(현물 평가액 합계) 약 {float(cur['total_value'] or 0) / 1e6:,.0f}백만 달러 · {prev_txt} · "
               "분기가 바뀐 뒤 첫 배치에서 State Street(SSGA) 공개 보유 내역 파일을 받아 저장합니다 · "
               f'<a class="ext" href="{esc(url)}" target="_blank" rel="noopener noreferrer">SSGA 펀드 페이지 ↗</a>')
    table = f"""<h2>보유 내역 <span class="muted" style="font-size:12px">{esc(snap_title)} · 분류별</span></h2>
<p class="caption">{caption}</p>
<div class="tablewrap"><table class="data aw"><thead><tr>
<th class="txt">이름</th><th class="txt">티커</th><th>비중(%)</th><th>평가액($M)</th><th title="선물·스와프의 계약 명목 금액">명목가치($M)</th>
<th>직전 분기 비중(%)</th><th>변화(%p)</th></tr></thead>
<tbody>{"".join(rows_html)}</tbody></table></div>
{gone_html}"""
    body = head + f'<p class="caption">레이 달리오의 브리지워터가 운용하는 올웨더 전략을 State Street 가 ETF 로 내놓은 상품입니다. 주식·명목채권·물가연동채·원자재에 위험을 고르게 나눠 경기·물가 국면에 상관없이 버티도록 짠 포트폴리오입니다.</p>' + exp_html + table
    return write_page("allweather.html", page("올웨더", "allweather.html", body))


if __name__ == "__main__":
    print(build())
