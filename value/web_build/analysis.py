"""분석 화면 (web/analysis.html): 종목별 가치투자 지표 표 + 종목별 5년 재무 펼침"""
from pathlib import Path

import numpy as np
import pandas as pd

from common.queries import analysis_table, fin_annual
from common.region import KR, Region, get as get_region
from web_build.common import esc, json_for_html, page, records, region_tabs, write_page

# (키, 제목, 종류, 설명, 열 묶음)  종류: txt / int / f1 / f2 / pct / spct(부호·% 표시) / eok
# 열 묶음: B 기본, V 밸류에이션, R 수익률, F 재무 (화면 위 버튼으로 전환, '전체'는 모두)
COLUMNS = [
    ("stock_name", "종목명", "txt", "", "BVRF"),
    ("stock_code", "코드", "txt", "", "BVRF"),
    ("market", "시장", "txt", "", "BVR"),
    ("sector_name", "업종", "txt", "키움 업종 분류", "BVRF"),
    ("close_price", "종가", "int", "", "BV"),
    ("market_cap_eok", "시가총액(억)", "int", "", "BV"),
    ("per_annual", "PER", "f1", "종가 / 최근 사업연도 연결 EPS (DART)", "BV"),
    ("per_ttm", "PER(TTM)", "f1", "시가총액 / 최근 4분기 지배주주 순이익", "V"),
    ("sector_per", "업종 PER", "f1", "업종 시가총액 합 / 업종 순이익 합 (흑자 기업, 3곳 이상 업종)", "BV"),
    ("per_vs_sector", "업종 대비(%)", "spct", "(PER / 업종 PER - 1) x 100. 음수(파랑)면 업종보다 저평가, 양수(빨강)면 고평가", "BV"),
    ("per", "PER(키움)", "f1", "키움 기본정보 PER (참고)", "V"),
    ("pbr", "PBR", "f2", "키움 기준", "BV"),
    ("div_yield", "배당수익률(%)", "f2", "최근 주당배당금/종가", "BV"),
    ("roe", "ROE(%)", "f1", "최근 사업연도", "BF"),
    ("roe_avg", "ROE 5년평균", "f1", "", "F"),
    ("roe_min", "ROE 5년최저", "f1", "", "F"),
    ("debt_ratio", "부채비율(%)", "int", "부채/자본", "BF"),
    ("op_margin", "영업이익률(%)", "f1", "", "F"),
    ("operating_cf_eok", "영업CF(억)", "int", "최근 사업연도 영업활동현금흐름", "F"),
    ("fcf_eok", "FCF(억)", "int", "영업CF - 유형자산 취득", "BF"),
    ("fcf_plus_years", "FCF흑자 연수", "int", "최근 5년 중 FCF가 플러스인 해", "F"),
    ("revenue_cagr", "매출 CAGR(%)", "f1", "5년 연평균 매출 성장률", "F"),
    ("ret_1m", "1개월(%)", "pct", "", "R"),
    ("ret_1y", "1년(%)", "pct", "", "BR"),
    ("ret_3y", "3년(%)", "pct", "", "R"),
    ("rel_mkt_1m", "시장대비 1개월", "pct", "종목 수익률 - 소속 시장(코스피/코스닥) 지수 수익률, %p", "R"),
    ("rel_mkt_1y", "시장대비 1년", "pct", "종목 수익률 - 소속 시장 지수 수익률, %p", "BR"),
    ("rel_mkt_3y", "시장대비 3년", "pct", "종목 수익률 - 소속 시장 지수 수익률, %p", "R"),
    ("rel_sec_1m", "업종대비 1개월", "pct", "종목 수익률 - 같은 업종 종목 수익률 중앙값, %p", "R"),
    ("rel_sec_1y", "업종대비 1년", "pct", "종목 수익률 - 같은 업종 종목 수익률 중앙값, %p", "R"),
    ("rel_sec_3y", "업종대비 3년", "pct", "종목 수익률 - 같은 업종 종목 수익률 중앙값, %p", "R"),
    ("fin_year", "재무연도", "int", "", "F"),
]

GROUPS = [("B", "기본"), ("V", "밸류에이션"), ("R", "수익률"), ("F", "재무"), ("A", "전체")]

DETAIL_ROWS = [  # (키, 제목, 종류)
    ("revenue", "매출액(억)", "eok"), ("operating_income", "영업이익(억)", "eok"), ("net_income", "순이익(억)", "eok"),
    ("total_equity", "자본총계(억)", "eok"), ("total_liabilities", "부채총계(억)", "eok"),
    ("operating_cf", "영업CF(억)", "eok"), ("capex", "CAPEX(억)", "eok"), ("fcf", "FCF(억)", "eok"),
    ("eps", "EPS(원)", "int"), ("bps", "BPS(원)", "int"), ("dps", "주당배당금(원)", "int"),
    ("roe", "ROE(%)", "f1"), ("debt_ratio", "부채비율(%)", "int"), ("op_margin", "영업이익률(%)", "f1"),
    ("net_margin", "순이익률(%)", "f1"), ("fs_div", "출처", "src"),
]


def columns_for(region: Region) -> list[tuple]:
    """화면 열 정의. 국내는 COLUMNS 그대로, 미국은 단위·출처 설명만 바꿈"""
    if region.key == "kr":
        return COLUMNS
    u = region.money_unit
    swap = {
        "sector_name": ("sector_name", "업종", "txt", region.sector_note, "BVRF"),
        "close_price": ("close_price", "종가($)", "f2", "", "BV"),
        "market_cap_eok": ("market_cap_eok", f"시가총액({u})", "int", "", "BV"),
        "per_annual": ("per_annual", "PER", "f1", "종가 / 최근 사업연도 희석 EPS (SEC 10-K)", "BV"),
        "per": ("per_kis", "PER(한투)", "f1", "한투 해외 현재가상세 PER (참고)", "V"),
        "pbr": ("pbr", "PBR", "f2", "종가 / 최근 사업연도 BPS (SEC)", "BV"),
        "operating_cf_eok": ("operating_cf_eok", f"영업CF({u})", "int", "최근 사업연도 영업활동현금흐름", "F"),
        "fcf_eok": ("fcf_eok", f"FCF({u})", "int", "영업CF - 유형자산 취득", "BF"),
        "rel_mkt_1m": ("rel_mkt_1m", "시장대비 1개월", "pct", "종목 수익률 - S&P 500 지수 수익률, %p", "R"),
        "rel_mkt_1y": ("rel_mkt_1y", "시장대비 1년", "pct", "종목 수익률 - S&P 500 지수 수익률, %p", "BR"),
        "rel_mkt_3y": ("rel_mkt_3y", "시장대비 3년", "pct", "종목 수익률 - S&P 500 지수 수익률, %p", "R"),
        "stock_code": ("stock_code", "티커", "txt", "", "BVRF"),
    }
    out = []
    for c in COLUMNS:
        out.append(swap.get(c[0], c))
        if c[0] == "market":  # 미국: 소속 지수 열
            out.append(("index_name", "지수", "txt", "S&P 500 / 400(중형) / 600(소형), 기타 = 지수 밖 버핏 보유 종목", "BVRF"))
    return out


def detail_rows_for(region: Region) -> list[tuple]:
    if region.key == "kr":
        return DETAIL_ROWS
    u = region.money_unit
    out = []
    for k, t, ty in DETAIL_ROWS:
        if ty == "eok":
            t = t.replace("(억)", f"({u})")
        elif k in ("eps", "bps", "dps"):
            t, ty = t.replace("(원)", "($)"), "f2"
        out.append((k, t, ty))
    return out


def _data(region: Region = KR) -> tuple[list[dict], dict, str]:
    cols_def = columns_for(region)
    detail_def = detail_rows_for(region)
    df = analysis_table(region)
    if df.empty:
        return [], {}, "-"
    base_date = str(pd.to_datetime(df["base_date"]).max().date())
    keep = [c[0] for c in cols_def] + ["is_financial", "is_fx"]
    df = df[[c for c in keep if c in df.columns]].copy()
    df["is_financial"] = df["is_financial"].astype(int)
    df["is_fx"] = df["is_fx"].astype(int) if "is_fx" in df else 0
    fx_codes = set(df.loc[df["is_fx"] == 1, "stock_code"])

    fin = fin_annual(region=region)
    detail = {}
    if not fin.empty:
        # 주당 값은 액면분할·병합을 반영한 현재 주식수 기준 값으로 표시
        for k in ("eps", "bps", "dps"):
            if f"{k}_adj" in fin:
                fin[k] = pd.to_numeric(fin[f"{k}_adj"], errors="coerce").fillna(pd.to_numeric(fin[k], errors="coerce"))
        # 외화 재무제표 회사는 금액·주당 값이 원화가 아니므로 비움 (비율만 표시)
        money = [k for k, _, t in detail_def if t in ("eok", "int", "f2") and k in fin and k not in ("debt_ratio", "roe")]
        fin.loc[fin["stock_code"].isin(fx_codes), money] = np.nan
        cols = ["stock_code", "fiscal_year"] + [k for k, *_ in detail_def if k in fin.columns]
        for row in records(fin[cols]):
            detail.setdefault(row.pop("stock_code"), []).append(row)
    return records(df), detail, base_date


def build(region: Region | str = KR) -> Path:
    region = get_region(region)
    us = region.key == "us"
    cols_def, detail_def = columns_for(region), detail_rows_for(region)
    rows, detail, base_date = _data(region)
    market_opts = "".join(f"<option>{esc(m)}</option>" for m in region.markets)
    groups = region.extra.get("groups") or ()
    index_filter = ("<label>지수</label><select id=\"f-index\"><option value=\"\">전체</option>"
                    + "".join(f"<option>{esc(g)}</option>" for g in groups) + "</select>") if groups else ""
    if us:
        caption = (f"시세 기준일 {base_date}(미국) · S&P 500·400·600 구성 종목과 버핏 보유 종목 · 시세·수익률·지수 한투 해외, PER·PBR·재무·현금흐름·배당 SEC 10-K, "
                   f"금액 단위 백만 달러 · 위 버튼으로 열 묶음을 바꿀 수 있습니다 · 열 제목을 누르면 정렬, 행을 누르면 5년 재무가 펼쳐집니다.")
    else:
        caption = (f"시세 기준일 {base_date} · 시세·PBR 키움, PER·재무·현금흐름·배당 DART(연결), 수익률·지수 한투 · 위 버튼으로 열 묶음을 바꿀 수 있습니다 · "
                   f"열 제목을 누르면 정렬, 행을 누르면 5년 재무가 펼쳐집니다.")
    sectors = sorted({r["sector_name"] for r in rows if r.get("sector_name")})
    sector_opts = "".join(f"<option>{esc(s)}</option>" for s in sectors)

    body = f"""
{region_tabs("analysis", region)}
<h1>분석</h1>
<div class="caption">{caption}</div>
<div class="layout">
  <aside class="filters">
    <label>종목명/{"티커" if us else "코드"}</label><input type="search" id="f-q" placeholder="{"예: Apple, AAPL" if us else "예: 삼성, 005930"}">
    <label>시장</label>
    <select id="f-market"><option value="">전체</option>{market_opts}</select>
    {index_filter}
    <label>업종 (여러 개 선택: ⌘ 클릭)</label><select id="f-sector" multiple>{sector_opts}</select>
    <label>시가총액 최소({"백만 달러" if us else "억원"})</label><input type="number" id="f-cap" min="0" step="{1000 if us else 500}">
    <label>PER 최대 (연결)</label><input type="number" id="f-per" min="0" step="1">
    <label>PBR 최대</label><input type="number" id="f-pbr" min="0" step="0.1">
    <label>최근 ROE 최소(%)</label><input type="number" id="f-roe" step="1">
    <label>ROE 5년최저 최소(%)</label><input type="number" id="f-roemin" step="1">
    <label>부채비율 최대(%)</label><input type="number" id="f-debt" min="0" step="10">
    <div class="check"><input type="checkbox" id="f-fcf"><span>최근 FCF 흑자만</span></div>
    <div class="check"><input type="checkbox" id="f-loss"><span>PER 음수(적자) 제외</span></div>
    <div class="check"><input type="checkbox" id="f-fin"><span>금융업 제외</span></div>
    <button id="f-reset" type="button">필터 초기화</button>
    <button id="f-csv" type="button">CSV 내려받기</button>
  </aside>
  <section class="content">
    <div class="groups" id="groups">{"".join(f'<button type="button" data-g="{g}">{esc(t)}</button>' for g, t in GROUPS)}</div>
    <p class="count" id="count"></p>
    <div class="tablewrap"><table class="data" id="tbl"><thead></thead><tbody></tbody></table></div>
  </section>
</div>
"""
    script = f"""
<script>
const ROWS = {json_for_html(rows)};
const DETAIL = {json_for_html(detail)};
const ALLCOLS = {json_for_html([{"k": k, "t": t, "type": ty, "h": h, "g": g} for k, t, ty, h, g in cols_def])};
const DROWS = {json_for_html([{"k": k, "t": t, "type": ty} for k, t, ty in detail_def])};
const BASE_DATE = {json_for_html(base_date)};
const MONEY_DIV = {json_for_html(region.money_div)};
const CSV_NAME = {json_for_html("value_analysis" + region.suffix)};
</script>
<script>
(function() {{
  const $ = id => document.getElementById(id);
  const num = (v, d) => (v === null || v === undefined || v === '') ? '' :
      Number(v).toLocaleString('ko-KR', {{minimumFractionDigits: d, maximumFractionDigits: d}});
  function fmt(v, type) {{
    if (v === null || v === undefined || v === '') return '<span class="muted">-</span>';
    switch (type) {{
      case 'txt': return String(v).replace(/[&<>]/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;'}}[c]));
      case 'int': return num(v, 0);
      case 'f1': return num(v, 1);
      case 'f2': return num(v, 2);
      case 'eok': return num(v / MONEY_DIV, 0);
      case 'spct': return '<span class="' + (v < 0 ? 'neg' : v > 0 ? 'pos' : '') + '">' + (v > 0 ? '+' : '') + num(v, 1) + '%</span>';
      case 'pct': return '<span class="' + (v < 0 ? 'neg' : v > 0 ? 'pos' : '') + '">' + num(v, 1) + '</span>';
      case 'src': return ({{KIS:'한투', CFS:'DART연결', OFS:'DART별도', SEC:'SEC 10-K'}})[v] || v;
    }}
    return v;
  }}
  let sortKey = 'market_cap_eok', sortDir = -1, view = [];
  const openSet = new Set();  // 재무를 펼친 종목

  // 머리글
  const thead = document.querySelector('#tbl thead');
  let group = localStorage.getItem('value_col_group') || 'B';
  let COLS = [];
  function drawHead() {{
    COLS = ALLCOLS.filter(c => group === 'A' || c.g.includes(group));
    thead.innerHTML = '<tr>' + COLS.map((c, i) =>
      `<th data-k="${{c.k}}" class="${{c.type === 'txt' ? 'txt' : ''}}${{i === 0 ? ' sticky' : ''}}" title="${{c.h}}">${{c.t}} <span class="arrow"></span></th>`).join('') + '</tr>';
    document.querySelectorAll('#groups button').forEach(b => b.classList.toggle('on', b.dataset.g === group));
  }}
  drawHead();
  $('groups').addEventListener('click', e => {{
    const b = e.target.closest('button'); if (!b) return;
    group = b.dataset.g; localStorage.setItem('value_col_group', group); drawHead(); render();
  }});
  thead.addEventListener('click', e => {{
    const th = e.target.closest('th'); if (!th) return;
    const k = th.dataset.k;
    if (sortKey === k) sortDir = -sortDir; else {{ sortKey = k; sortDir = (ALLCOLS.find(c => c.k === k).type === 'txt') ? 1 : -1; }}
    render();
  }});

  function val(id) {{ const v = $(id).value; return v === '' ? null : Number(v); }}
  function filtered() {{
    const q = $('f-q').value.trim().toLowerCase();
    const market = $('f-market').value;
    const idx = $('f-index') ? $('f-index').value : '';
    const sectors = [...$('f-sector').selectedOptions].map(o => o.value);
    const cap = val('f-cap'), per = val('f-per'), pbr = val('f-pbr'), roe = val('f-roe'), roemin = val('f-roemin'), debt = val('f-debt');
    return ROWS.filter(r =>
      (!q || (r.stock_name || '').toLowerCase().includes(q) || (r.stock_code || '').toLowerCase().includes(q)) &&
      (!market || r.market === market) &&
      (!idx || r.index_name === idx) &&
      (!sectors.length || sectors.includes(r.sector_name)) &&
      (cap === null || (r.market_cap_eok ?? -1) >= cap) &&
      (per === null || (r.per_annual !== null && r.per_annual > 0 && r.per_annual <= per)) &&
      (pbr === null || (r.pbr !== null && r.pbr > 0 && r.pbr <= pbr)) &&
      (roe === null || (r.roe !== null && r.roe >= roe)) &&
      (roemin === null || (r.roe_min !== null && r.roe_min >= roemin)) &&
      (debt === null || (r.debt_ratio !== null && r.debt_ratio <= debt)) &&
      (!$('f-fcf').checked || (r.fcf_eok !== null && r.fcf_eok > 0)) &&
      (!$('f-loss').checked || (r.per_annual !== null && r.per_annual > 0)) &&
      (!$('f-fin').checked || !r.is_financial));
  }}

  function detailHtml(code) {{
    const list = (DETAIL[code] || []).slice().sort((a, b) => a.fiscal_year - b.fiscal_year);
    if (!list.length) return '<span class="muted">연간 재무 데이터가 아직 없습니다.</span>';
    let h = '<table class="mini"><tr><th>항목</th>' + list.map(r => `<th>${{r.fiscal_year}}</th>`).join('') + '</tr>';
    for (const d of DROWS) h += `<tr><td>${{d.t}}</td>` + list.map(r => `<td>${{fmt(r[d.k], d.type)}}</td>`).join('') + '</tr>';
    return h + '</table>';
  }}

  function detailRow(code) {{
    return `<tr class="detail" data-for="${{code}}"><td colspan="${{COLS.length}}">${{detailHtml(code)}}</td></tr>`;
  }}

  function render() {{
    view = filtered();
    view.sort((a, b) => {{
      const x = a[sortKey], y = b[sortKey];
      if (x === null || x === undefined) return 1;
      if (y === null || y === undefined) return -1;
      return (typeof x === 'string' ? x.localeCompare(y, 'ko') : x - y) * sortDir;
    }});
    document.querySelectorAll('#tbl > thead th').forEach(th =>
      th.querySelector('.arrow').textContent = th.dataset.k === sortKey ? (sortDir > 0 ? '▲' : '▼') : '');
    $('count').innerHTML = `<b>${{view.length.toLocaleString()}}</b> / ${{ROWS.length.toLocaleString()}} 종목`;
    const out = [];
    for (const r of view) {{
      const open = openSet.has(r.stock_code);
      out.push(`<tr class="row${{open ? ' open' : ''}}" data-code="${{r.stock_code}}">` + COLS.map((c, i) =>
        `<td class="${{c.type === 'txt' ? 'txt' : ''}}${{i === 0 ? ' sticky' : ''}}">${{i === 0 ? '<span class="nm" title="' + String(r[c.k] ?? '').replace(/[&<>"]/g, ch => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[ch])) + '">' + fmt(r[c.k], c.type) + '</span>' : fmt(r[c.k], c.type)}}${{i === 0 && r.is_financial ? '<span class="tag">금융</span>' : ''}}${{i === 0 && r.is_fx ? '<span class="tag" title="외화 재무제표: 금액 지표는 비우고 PER은 키움 값">외화</span>' : ''}}</td>`).join('') + '</tr>');
      if (open) out.push(detailRow(r.stock_code));
    }}
    document.querySelector('#tbl tbody').innerHTML = out.join('');
  }}

  document.querySelector('#tbl tbody').addEventListener('click', e => {{
    // 표 전체를 다시 그리지 않고 누른 행 아래에 재무 줄만 넣거나 뺌
    const tr = e.target.closest('tr.row'); if (!tr) return;
    const code = tr.dataset.code;
    const next = tr.nextElementSibling;
    if (next && next.classList.contains('detail')) {{
      next.remove(); tr.classList.remove('open'); openSet.delete(code);
    }} else {{
      tr.insertAdjacentHTML('afterend', detailRow(code)); tr.classList.add('open'); openSet.add(code);
    }}
  }});
  let timer = null;  // 입력 중에는 표를 매번 다시 그리지 않도록 잠깐 기다림
  const renderSoon = () => {{ clearTimeout(timer); timer = setTimeout(render, 200); }};
  document.querySelectorAll('.filters input, .filters select').forEach(el => el.addEventListener('input', renderSoon));
  $('f-reset').addEventListener('click', () => {{
    document.querySelectorAll('.filters input').forEach(el => {{ if (el.type === 'checkbox') el.checked = false; else el.value = ''; }});
    $('f-market').value = ''; if ($('f-index')) $('f-index').value = ''; [...$('f-sector').options].forEach(o => o.selected = false); render();
  }});
  $('f-csv').addEventListener('click', () => {{
    const esc = v => (v === null || v === undefined) ? '' : /[",\\n]/.test(String(v)) ? '"' + String(v).replace(/"/g, '""') + '"' : String(v);
    const lines = [COLS.map(c => c.t).join(',')].concat(view.map(r => COLS.map(c => esc(r[c.k])).join(',')));
    const blob = new Blob(['\\ufeff' + lines.join('\\n')], {{type: 'text/csv'}});
    const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = `${{CSV_NAME}}_${{BASE_DATE}}.csv`; a.click();
  }});
  render();
}})();
</script>
"""
    return write_page(f"analysis{region.suffix}.html",
                      page("분석" + (" (미국)" if us else ""), "analysis.html", body, scripts=script))
