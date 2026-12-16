"""버핏 보유 종목 화면 (web_private/buffett.html, web/buffett.php 가 출력)

버크셔 해서웨이의 최근 13F(분기 보유 종목)와 직전 분기를 비교하고, 각 종목의 재무 상태(분석 화면과 같은 값)와
버핏식 기준 통과 여부(미국 추천 결과)를 함께 보여 줍니다. 행을 누르면 기준별 통과 여부와 5년 재무가 펼쳐집니다.
build_13f_page() 는 다른 기관(브리지워터 등, web_build/bridgewater.py)의 13F 화면에도 씁니다.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from common.buffett import CRITERIA_LABELS
from common.db import read_df
from common.holdings import BUFFETT_CIK, period_holdings, periods
from common.queries import analysis_table, fin_annual
from common.region import US
from web_build.analysis import detail_rows_for
from web_build.common import esc, json_for_html, page, records, region_tabs, write_page

# (키, 제목, 종류, 설명)
COLUMNS = [
    ("name", "종목명", "txt", "13F 보고서의 발행회사 (티커를 찾은 종목은 수집 목록의 회사명)"),
    ("code", "티커", "txt", ""),
    ("weight", "비중(%)", "f1", "13F 평가액 기준 포트폴리오 비중"),
    ("value_m", "평가액 13F($M)", "int", "분기 말 기준 평가액(백만 달러)"),
    ("cur_value_m", "현재 평가액($M)", "int", "보유 주식수 x 최근 종가 (분기 말 이후 매매는 반영 안 됨)"),
    ("shares", "보유 주식수", "int", ""),
    ("chg_pct", "직전 분기 대비", "chg", "보유 주식수 변화"),
    ("close_price", "종가($)", "f2", ""),
    ("per_annual", "PER", "f1", "종가 / 최근 사업연도 희석 EPS (SEC 10-K)"),
    ("pbr", "PBR", "f2", "종가 / 최근 BPS (SEC)"),
    ("div_yield", "배당(%)", "f2", "최근 사업연도 주당배당금 / 종가"),
    ("roe_avg", "ROE 5년평균", "f1", ""),
    ("roe_min", "ROE 5년최저", "f1", ""),
    ("debt_ratio", "부채비율(%)", "int", "부채 / 자본"),
    ("op_margin", "영업이익률(%)", "f1", "최근 사업연도"),
    ("fcf_eok", "FCF($M)", "int", "영업CF - 유형자산 취득, 최근 사업연도"),
    ("fcf_plus_years", "FCF흑자 연수", "int", "최근 5년 중 FCF 가 플러스인 해"),
    ("margin_of_safety", "안전마진(%)", "spct", "(내재가치 보수 - 종가) / 내재가치 보수. 미국 추천과 같은 계산"),
    ("pass_count", "기준 통과(7)", "pass", "버핏식 7개 기준 중 통과 수 (미국 추천 기본 기준)"),
    ("total_score", "총점", "int", "미국 추천 점수 0~100"),
    ("sector_name", "업종", "txt", "GICS 섹터"),
]
PASS_KEYS = list(CRITERIA_LABELS)


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(f) else f


def _scores() -> pd.DataFrame:
    try:
        return read_df(f"SELECT * FROM {US.score} WHERE base_date = (SELECT MAX(base_date) FROM {US.score})")
    except Exception as e:  # noqa: BLE001
        if getattr(e, "args", None) and e.args[0] == 1146:
            return pd.DataFrame(columns=["stock_code"])
        raise


def _data(cik: str = BUFFETT_CIK) -> dict:
    ps = periods(cik)
    if not ps:
        return {"rows": [], "sold": [], "detail": {}, "meta": {}}
    cur, meta = period_holdings(cik, ps[0])
    prev, pmeta = period_holdings(cik, ps[1]) if len(ps) > 1 else (pd.DataFrame(columns=cur.columns), {})
    cur = cur.copy()
    cur["put_call"] = cur["put_call"].fillna("")
    prev = prev.copy()
    prev["put_call"] = prev["put_call"].fillna("")
    total = float(cur["value_usd"].sum() or 0)

    stats = analysis_table(US)
    stats = stats.set_index("stock_code") if not stats.empty else pd.DataFrame()
    score = _scores()
    score = score.set_index("stock_code") if not score.empty else pd.DataFrame()
    prev_map = {(r.cusip, r.put_call): r for r in prev.itertuples()}

    def stat(code, key, src):
        if code is None or src.empty or code not in src.index or key not in src.columns:
            return None
        v = src.at[code, key]
        return v.iloc[0] if isinstance(v, pd.Series) else v

    rows = []
    for r in cur.itertuples():
        code = r.stock_code if isinstance(r.stock_code, str) and r.stock_code else None
        p = prev_map.get((r.cusip, r.put_call))
        shares = _num(r.shares) or 0
        if not len(prev):
            chg_type, chg_pct = None, None
        elif p is None:
            chg_type, chg_pct = "new", None
        else:
            ps_ = _num(p.shares) or 0
            chg_pct = round((shares / ps_ - 1) * 100, 1) if ps_ else None
            chg_type = "same" if chg_pct is not None and abs(chg_pct) < 0.05 else ("up" if (chg_pct or 0) > 0 else "down")
        close = _num(stat(code, "close_price", stats))
        row = {
            "cusip": r.cusip, "code": code, "put_call": r.put_call or None, "title": r.title_of_class,
            "name": stat(code, "stock_name", stats) or (r.issuer_name or "").title(),
            "issuer": r.issuer_name, "shares": shares, "value_m": round((_num(r.value_usd) or 0) / 1e6),
            "weight": round((_num(r.value_usd) or 0) / total * 100, 2) if total else None,
            "cur_value_m": round(shares * close / 1e6) if close else None,
            "chg_type": chg_type, "chg_pct": chg_pct,
            "is_financial": int(_num(stat(code, "is_financial", stats)) or 0),
            "excluded": stat(code, "excluded_reason", score),
        }
        for k in ("close_price", "per_annual", "pbr", "div_yield", "roe_avg", "roe_min", "debt_ratio", "op_margin",
                  "fcf_eok", "fcf_plus_years", "sector_name", "index_name", "market_cap_eok"):
            v = stat(code, k, stats)
            row[k] = v if isinstance(v, str) else _num(v)
        for k in ["margin_of_safety", "intrinsic_value_cons", "total_score", "pass_count", "per", "pbr",
                  "roe_avg", "roe_min", "debt_ratio", "fcf_years", "fcf_plus_years", "op_margin_avg", "op_margin_min",
                  "eps_cagr", "eps_up_ratio"] + PASS_KEYS:
            v = _num(stat(code, k, score))
            if k in ("per", "pbr", "roe_avg", "roe_min", "debt_ratio", "fcf_plus_years"):
                row["s_" + k] = v  # 추천 계산에 쓴 값 (펼침 표)
            else:
                row[k] = v
        if row["pass_count"] is None:
            row["pass_count"] = None
        rows.append(row)

    cur_keys = {(r.cusip, r.put_call) for r in cur.itertuples()}
    sold = [{"code": r.stock_code if isinstance(r.stock_code, str) else None,
             "name": stat(r.stock_code, "stock_name", stats) or (r.issuer_name or "").title(),
             "shares": _num(r.shares), "value_m": round((_num(r.value_usd) or 0) / 1e6), "put_call": r.put_call or None}
            for r in prev.itertuples() if (r.cusip, r.put_call) not in cur_keys]

    codes = {r["code"] for r in rows if r["code"]}
    detail = {}
    fin = fin_annual(region=US)
    if not fin.empty and codes:
        fin = fin[fin["stock_code"].isin(codes)].copy()
        for k in ("eps", "bps", "dps"):
            if f"{k}_adj" in fin:
                fin[k] = pd.to_numeric(fin[f"{k}_adj"], errors="coerce").fillna(pd.to_numeric(fin[k], errors="coerce"))
        cols = ["stock_code", "fiscal_year"] + [k for k, *_ in detail_rows_for(US) if k in fin.columns]
        for row in records(fin[cols]):
            detail.setdefault(row.pop("stock_code"), []).append(row)

    m = {"period": str(meta.get("period")), "filed": str(meta.get("filed") or ""), "total_m": round(total / 1e6),
         "count": len(rows), "prev_period": str(pmeta.get("period")) if pmeta else None,
         "filer": meta.get("filer_name"), "accessions": meta.get("accessions", [])}
    return {"rows": rows, "sold": sold, "detail": detail, "meta": m}


def build(cik: str = BUFFETT_CIK) -> Path:
    return build_13f_page(cik, "buffett.html", "버핏 보유 종목", "버크셔 해서웨이", "buffett")


def build_13f_page(cik: str, filename: str, title: str, owner: str, tab: str, top_n: int = 0,
                   scope_note: str = "미국 상장 주식만 담깁니다(해외 주식·비상장 자회사 제외)",
                   extra_note: str = "") -> Path:
    """기관 13F 보유 종목 화면. top_n 이 있으면 비중 상위 top_n 개만 먼저 보이고 '전체 보기'로 모두 표시"""
    data = _data(cik)
    m = data["meta"]
    if m:
        caption = (f"{owner}가 SEC 에 낸 13F 보고서 · 기준 {m['period']} (분기 말, 공시 {m['filed']}) · "
                   f"{m['count']:,}종목, 총 {m['total_m']:,}백만 달러"
                   + (f" · 직전 분기 {m['prev_period']}와 비교" if m.get("prev_period") else "")
                   + f" · 13F 는 분기가 끝나고 45일 안에 공개되며 {scope_note} · "
                   + extra_note +
                   "재무·기준은 분석·추천 화면과 같은 값 · 열 제목을 누르면 정렬, 행을 누르면 기준별 통과 여부와 5년 재무가 펼쳐집니다.")
    else:
        caption = "아직 13F 보고서를 받지 않았습니다. 미국 배치가 한 번 돌고 나면 채워집니다."
    links = "".join(f'<a class="ext" href="https://www.sec.gov/Archives/edgar/data/{int(cik)}/{a.replace("-", "")}/" '
                    f'target="_blank" rel="noopener noreferrer">원문 {esc(a)} ↗</a> ' for a in m.get("accessions", []))
    body = f"""
{region_tabs("analysis", None, tab)}
<h1>{esc(title)} <span class="muted" style="font-size:14px">{esc(owner)} 13F</span></h1>
<div class="caption">{esc(caption)} {links}</div>
<p class="count"><span id="count"></span>{' <label style="margin-left:12px"><input type="checkbox" id="showall"> 전체 보기</label>' if top_n else ''}</p>
<div class="tablewrap"><table class="data" id="tbl"><thead></thead><tbody></tbody></table></div>
{'<details><summary><b>직전 분기 대비 전량 매도</b> <span id="soldcnt" class="muted"></span></summary>' if top_n else '<h2>직전 분기 대비 전량 매도</h2>'}
<div id="sold"></div>
{'</details>' if top_n else ''}
"""
    script = f"""
<script>
const ROWS = {json_for_html(data["rows"])};
const SOLD = {json_for_html(data["sold"])};
const DETAIL = {json_for_html(data["detail"])};
const COLS = {json_for_html([{"k": k, "t": t, "type": ty, "h": h} for k, t, ty, h in COLUMNS])};
const DROWS = {json_for_html([{"k": k, "t": t, "type": ty} for k, t, ty in detail_rows_for(US)])};
const LABELS = {json_for_html(CRITERIA_LABELS)};
const LIMIT = {int(top_n or 0)};
</script>
<script>
(function() {{
  const $ = id => document.getElementById(id);
  const escH = t => String(t ?? '').replace(/[&<>"]/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[c]));
  const num = (v, d) => (v === null || v === undefined || v === '') ? '' :
      Number(v).toLocaleString('ko-KR', {{minimumFractionDigits: d, maximumFractionDigits: d}});
  const dash = '<span class="muted">-</span>';
  function fmt(v, type, r) {{
    if (type === 'chg') {{
      if (!r.chg_type) return dash;
      if (r.chg_type === 'new') return '<span class="tag" style="background:#dafbe1;color:#1a7f37">신규</span>';
      if (r.chg_type === 'same') return '<span class="muted">유지</span>';
      return '<span class="' + (r.chg_type === 'up' ? 'pos' : 'neg') + '">' + (v > 0 ? '+' : '') + num(v, 1) + '%</span>';
    }}
    if (v === null || v === undefined || v === '') return dash;
    switch (type) {{
      case 'txt': return escH(v);
      case 'int': return num(v, 0);
      case 'f1': return num(v, 1);
      case 'f2': return num(v, 2);
      case 'eok': return num(v / 1e6, 0);
      case 'spct': return '<span class="' + (v < 0 ? 'neg' : v > 0 ? 'pos' : '') + '">' + num(v, 0) + '%</span>';
      case 'pass': return num(v, 0) + ' / 7';
      case 'src': return ({{SEC:'SEC 10-K'}})[v] || v;
    }}
    return escH(v);
  }}
  let sortKey = 'weight', sortDir = -1;
  const thead = document.querySelector('#tbl thead');
  thead.innerHTML = '<tr>' + COLS.map((c, i) =>
    `<th data-k="${{c.k}}" class="${{c.type === 'txt' ? 'txt' : ''}}${{i === 0 ? ' sticky' : ''}}" title="${{escH(c.h)}}">${{c.t}} <span class="arrow"></span></th>`).join('') + '</tr>';
  thead.addEventListener('click', e => {{
    const th = e.target.closest('th'); if (!th) return;
    const k = th.dataset.k;
    if (sortKey === k) sortDir = -sortDir; else {{ sortKey = k; sortDir = COLS.find(c => c.k === k).type === 'txt' ? 1 : -1; }}
    render();
  }});
  const mark = v => v === null || v === undefined ? '-' : (v ? '✅' : '❌');
  function detailHtml(r) {{
    let h = '<div style="display:flex;gap:24px;flex-wrap:wrap;align-items:flex-start">';
    const L = r.code ? `<p><a class="ext" href="https://finance.yahoo.com/quote/${{encodeURIComponent(r.code.replace('.', '-'))}}" target="_blank" rel="noopener noreferrer">Yahoo Finance ↗</a>
      <a class="ext" href="https://kr.investing.com/search/?q=${{encodeURIComponent(r.code)}}" target="_blank" rel="noopener noreferrer">Investing.com ↗</a></p>` : '';
    h += '<div><b>버핏식 기준</b>' + (r.excluded ? ` <span class="tag">평가 제외: ${{escH(r.excluded)}}</span>` : '') +
      '<table class="mini"><tr><th>기준</th><th>이 종목</th><th>통과</th></tr>' +
      [['pass_roe', `5년 평균 ${{fmt(r.s_roe_avg,'f1',r)}}%, 최저 ${{fmt(r.s_roe_min,'f1',r)}}%`],
       ['pass_debt', `${{fmt(r.s_debt_ratio,'int',r)}}%` + (r.is_financial ? ' (금융업 제외)' : '')],
       ['pass_fcf', `${{fmt(r.fcf_years,'int',r)}}년 중 ${{fmt(r.s_fcf_plus_years,'int',r)}}년 플러스`],
       ['pass_margin', `평균 ${{fmt(r.op_margin_avg,'f1',r)}}%, 최저 ${{fmt(r.op_margin_min,'f1',r)}}%`],
       ['pass_eps', `연평균 ${{fmt(r.eps_cagr,'f1',r)}}%`],
       ['pass_price', `PER ${{fmt(r.s_per,'f1',r)}}, PBR ${{fmt(r.s_pbr,'f2',r)}}`],
       ['pass_mos', `내재가치 보수 $${{fmt(r.intrinsic_value_cons,'f2',r)}} → ${{fmt(r.margin_of_safety,'spct',r)}}`]]
        .map(([k, t]) => `<tr><td>${{LABELS[k]}}</td><td>${{t}}</td><td>${{mark(r[k])}}</td></tr>`).join('') + '</table>' + L + '</div>';
    const list = (DETAIL[r.code] || []).slice().sort((a, b) => a.fiscal_year - b.fiscal_year);
    if (list.length) {{
      h += '<div><b>5년 재무</b><table class="mini"><tr><th>항목</th>' + list.map(x => `<th>${{x.fiscal_year}}</th>`).join('') + '</tr>';
      for (const d of DROWS) h += `<tr><td>${{d.t}}</td>` + list.map(x => `<td>${{fmt(x[d.k], d.type, x)}}</td>`).join('') + '</tr>';
      h += '</table></div>';
    }} else {{
      h += '<div class="muted">' + (r.code ? '연간 재무가 아직 없습니다 (다음 SEC 갱신 때 채워집니다).' : '티커를 찾지 못해 재무를 연결하지 못했습니다.') + '</div>';
    }}
    return h + '</div>';
  }}
  const open = new Set();
  const showAll = () => !LIMIT || ($('showall') && $('showall').checked);
  const TOP = LIMIT ? new Set(ROWS.slice().sort((a, b) => (b.weight || 0) - (a.weight || 0)).slice(0, LIMIT)) : null;
  function render() {{
    const view = ROWS.filter(r => showAll() || TOP.has(r)).sort((a, b) => {{
      const x = a[sortKey], y = b[sortKey];
      if (x === null || x === undefined) return 1;
      if (y === null || y === undefined) return -1;
      return (typeof x === 'string' ? x.localeCompare(y, 'ko') : x - y) * sortDir;
    }});
    document.querySelectorAll('#tbl thead th').forEach(th =>
      th.querySelector('.arrow').textContent = th.dataset.k === sortKey ? (sortDir > 0 ? '▲' : '▼') : '');
    $('count').innerHTML = `<b>${{ROWS.length.toLocaleString()}}</b> 종목` + (showAll() ? '' : ` 중 비중 상위 <b>${{view.length}}</b>개 표시`);
    const out = [];
    for (const r of view) {{
      const id = r.cusip + (r.put_call || '');
      out.push(`<tr class="row${{open.has(id) ? ' open' : ''}}" data-id="${{id}}">` + COLS.map((c, i) => {{
        let v = fmt(r[c.k], c.type, r);
        if (i === 0) v = `<span class="nm" title="${{escH(r.issuer)}} ${{escH(r.title)}}">${{v}}</span>` +
          (r.put_call ? `<span class="tag">${{escH(r.put_call)}}</span>` : '') + (r.is_financial ? '<span class="tag">금융</span>' : '') +
          (r.index_name ? `<span class="tag">${{escH(r.index_name)}}</span>` : '');
        return `<td class="${{c.type === 'txt' ? 'txt' : ''}}${{i === 0 ? ' sticky' : ''}}">${{v}}</td>`;
      }}).join('') + '</tr>');
      if (open.has(id)) out.push(`<tr class="detail"><td colspan="${{COLS.length}}">${{detailHtml(r)}}</td></tr>`);
    }}
    document.querySelector('#tbl tbody').innerHTML = out.join('') || `<tr><td colspan="${{COLS.length}}" class="txt muted">보유 종목 데이터가 아직 없습니다.</td></tr>`;
  }}
  document.querySelector('#tbl tbody').addEventListener('click', e => {{
    const tr = e.target.closest('tr.row'); if (!tr || e.target.closest('a')) return;
    const id = tr.dataset.id;
    if (open.has(id)) open.delete(id); else open.add(id);
    render();
  }});
  $('sold').innerHTML = SOLD.length
    ? '<table class="mini"><tr><th>종목</th><th>티커</th><th>직전 분기 주식수</th><th>직전 평가액($M)</th></tr>' +
      SOLD.map(s => `<tr><td>${{escH(s.name)}}${{s.put_call ? ' ' + escH(s.put_call) : ''}}</td><td>${{escH(s.code || '-')}}</td><td>${{num(s.shares, 0)}}</td><td>${{num(s.value_m, 0)}}</td></tr>`).join('') + '</table>'
    : '<p class="muted">없음</p>';
  if ($('soldcnt')) $('soldcnt').textContent = SOLD.length + '종목';
  if ($('showall')) $('showall').addEventListener('change', render);
  render();
}})();
</script>
"""
    return write_page(filename, page(title, filename, body, scripts=script))


if __name__ == "__main__":
    print(build())
