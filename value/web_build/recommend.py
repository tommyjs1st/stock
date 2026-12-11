"""추천 화면 정적 HTML 생성 → web_private/recommend.html (web/recommend.php 가 로그인 확인 후 출력)

vi_recommend_score(최근 기준일) + vi_stock_master + vi_fin_annual(5년)을 읽어 JSON 으로 넣고,
기준 슬라이더 재계산·정렬·선정 근거는 브라우저 JS 가 처리합니다 (외부 CDN 없음).
기준·점수 규칙은 common/buffett.py 와 같고, JS(evaluate) 는 그 규칙을 그대로 옮긴 것입니다.

사용법 (value 폴더에서):  .venv/bin/python -m web_build.recommend
"""
from __future__ import annotations

import html
import json
import logging
import math
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

from common.buffett import CRITERIA_LABELS, DCF, DEFAULT_CRITERIA
from common.config import BASE_DIR
from common.db import read_df
from common.queries import fin_annual
from common.region import KR, Region, get as get_region

log = logging.getLogger("value.web")
WEB_DIR = BASE_DIR / "web_private"  # 비공개 폴더 (공개 web/ 에 직접 쓰지 않음)
OUT_FILE = "recommend.html"

METRICS = ["close_price", "per", "pbr", "per_pbr", "fin_years", "fin_last_year", "roe_avg", "roe_min",
           "debt_ratio", "fcf_plus_years", "fcf_years", "op_margin_avg", "op_margin_min", "eps_cagr",
           "eps_up_ratio", "revenue_cagr", "fcf_cagr", "oe_avg3", "oe_last", "recent_decline",
           "owner_earnings", "net_cash", "growth_rate", "intrinsic_value", "intrinsic_value_cons",
           "margin_of_safety", "margin_of_safety_base", "value_trap_warn", "is_fx"]
FIN_COLS = ["fiscal_year", "revenue", "operating_income", "net_income", "operating_cf", "capex", "fcf",
            "eps", "roe", "debt_ratio", "op_margin"]


def _clean(v):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    if math.isnan(f) or math.isinf(f):
        return None
    return int(f) if f.is_integer() and abs(f) < 2**53 else round(f, 3)


def load_data(region: Region | str = KR) -> dict:
    region = get_region(region)
    empty = {"base_date": None, "stocks": [], "fin": {}, "fin_cols": FIN_COLS}
    try:
        score = read_df(
            """
            SELECT m.stock_name, m.market, m.is_financial{idx}, r.*
            FROM {region.score} r
            JOIN {region.master} m ON m.stock_code = r.stock_code
            WHERE r.base_date = (SELECT MAX(base_date) FROM {region.score})
            """.format(region=region, idx=", m.index_name" if region.key == "us" else "")
        )
    except Exception as e:  # 추천 테이블이 아직 없으면(1146) 빈 화면으로 생성
        if getattr(e, "args", None) and e.args[0] == 1146:
            log.warning(f"{region.score} 테이블이 없어 빈 추천 화면을 생성합니다. 추천 배치(run_recommend.sh)를 먼저 실행해 주세요.")
            return empty
        raise
    if score.empty:
        return empty
    fin = fin_annual(5, region=region)
    fin_map: dict[str, list] = {}
    if not fin.empty:
        fin = fin[fin["stock_code"].isin(score["stock_code"])].sort_values(["stock_code", "fiscal_year"])
        # EPS 는 현재 주식수 기준(eps_adj) 우선
        if "eps_adj" in fin:
            fin["eps"] = pd.to_numeric(fin["eps_adj"], errors="coerce").fillna(pd.to_numeric(fin["eps"], errors="coerce"))
        for code, g in fin.groupby("stock_code"):
            fin_map[code] = [[_clean(v) for v in row] for row in g[FIN_COLS].itertuples(index=False)]

    stocks = []
    for r in score.to_dict("records"):
        stocks.append({
            "code": r["stock_code"], "name": r["stock_name"],
            "market": (r.get("index_name") or "기타") if region.key == "us" else r["market"],
            "fin_ind": bool(int(r["is_financial"] or 0)),
            **{k: _clean(r.get(k)) for k in METRICS},
        })
    return {"base_date": str(pd.to_datetime(score["base_date"]).max().date()), "stocks": stocks,
            "fin": fin_map, "fin_cols": FIN_COLS}


# ---------------------------------------------------------------------- HTML
BODY = """
__TABS__
<h1>추천</h1>
<div class="caption" id="caption"></div>
<div class="reco">
  <aside class="reco-side">
    <h3>선정 기준</h3>
    <p class="muted">배치는 기본값으로 계산해 두고, 여기서 바꾸면 바로 다시 계산합니다.</p>
    <h4>좋은 회사인가</h4>
    <div id="sliders-quality"></div>
    <h4>싼 가격인가</h4>
    <div id="sliders-value"></div>
    <h4>대상</h4>
    __MARKETS__<br>
    <label><input type="checkbox" id="c-exclude_financial"> 금융업 제외</label><br>
    <label><input type="checkbox" id="c-fcf_plus_all"> FCF 모든 해 플러스</label>
    <div id="sliders-target"></div>
    <button type="button" id="reset">기본값으로</button>
    <p><button type="button" id="help-open" class="help-btn">ⓘ 기준 설명 보기</button></p>
  </aside>
  <div class="help-overlay" id="help" hidden>
    <div class="help-dialog" role="dialog" aria-modal="true" aria-labelledby="help-title">
      <button type="button" class="help-close" id="help-close" aria-label="닫기">×</button>
      <h3 id="help-title">선정 기준 설명</h3>
      <p class="muted">왼쪽 막대는 버핏식 7개 기준의 기준값이에요. 괄호 안은 기본값입니다.</p>
      <ol>
        <li><b>ROE</b> (5년 평균 최소 15%, 매년 최소 10%): 자기자본으로 얼마나 잘 버는지 봐요. 버핏이 가장 중시하는 "경제적 해자"의 신호예요. 매년 기준은 일시적으로 좋았던 회사를 걸러요. 평균을 12%로 낮추면 후보가 많이 늘어요.</li>
        <li><b>부채비율</b> (최대 100%, 금융업 제외): 불황에도 버틸 체력이에요. 빚으로 키운 ROE를 걸러내는 역할도 해요.</li>
        <li><b>FCF</b> (모든 해 플러스): 장부상 이익이 아니라 실제로 현금이 남는지 봐요. 설비투자가 큰 반도체·제조업에 불리해서, 체크를 끄면 한 해까지 마이너스를 허용해요.</li>
        <li><b>영업이익률</b> (평균 최소 10%, 매년 그 절반 이상): 가격 결정력과 경쟁력을 보여줘요. 높고 꾸준할수록 해자가 있다는 뜻이에요.</li>
        <li><b>EPS 성장</b> (증가한 해 비율 최소 0.6, 연평균 성장 플러스): 이익이 실제로 늘고 있는지 봐요. 전망이 꺾인 회사를 거르는 데 가장 직접적인 기준이에요.</li>
        <li><b>PER·PBR</b> (PER 최대 15 그리고 PBR 최대 1.5, 또는 PER×PBR 최대 22.5): 그레이엄식 "싼 가격" 기준이에요. 좋은 회사도 비싸게 사면 수익이 낮아요.</li>
        <li><b>안전마진</b> (최소 25%, 보수 내재가치 기준): 내재가치보다 얼마나 싸게 사는지예요. 내재가치는 기준 FCF(3년 평균과 최근 1년 중 낮은 값)를 성장 0%로 할인하고 순현금을 더한 보수 값으로 판정해서, 가장 많이 걸러내는 기준이에요.</li>
      </ol>
      <h4>조정 요령</h4>
      <ul>
        <li>좋은 회사를 넓게 보려면 안전마진을 10~15%로 낮추거나 PER을 20까지 올려 보세요. 품질 기준(1~5)은 유지하는 게 좋아요.</li>
        <li>반도체처럼 투자가 많은 업종을 보려면 "FCF 모든 해 플러스" 체크를 끄세요.</li>
        <li>"최소 재무 연수"를 낮추면 상장한 지 얼마 안 된 회사도 평가에 들어가지만 판단 근거는 약해져요.</li>
        <li>종목명 옆 ⚠는 기본 내재가치가 주가의 3배를 넘는다는 뜻이에요. 숫자로는 업황 전망을 판단할 수 없으니, 통과 종목은 후보로만 보고 사업 전망은 직접 확인하세요.</li>
      </ul>
    </div>
  </div>
  <main class="reco-main">
    <div class="cards" id="cards"></div>
    <div class="tabs" id="modes">
      <button type="button" data-mode="all" class="on">모든 기준 통과</button>
      <button type="button" data-mode="top">점수 상위 50</button>
      <button type="button" data-mode="quality">좋은 회사(가격 무관)</button>
      <button type="button" data-mode="every">전체 종목</button>
      <input type="search" id="q" placeholder="__QHINT__">
    </div>
    <div class="table-wrap"><table class="grid" id="grid"><thead></thead><tbody></tbody></table></div>
    <p class="muted" id="empty" hidden>조건에 맞는 종목이 없습니다. 왼쪽 기준을 조금 완화해 보세요.</p>
    <button type="button" id="csv">CSV로 내려받기</button>
    <section id="detail"></section>
  </main>
</div>
"""

STYLE = """
.reco{display:flex;gap:20px;align-items:flex-start}
.reco-side{flex:0 0 260px;position:sticky;top:10px;font-size:13px;max-height:95vh;overflow-y:auto;overflow-x:hidden}
.reco-side h3{margin:0 0 4px}.reco-side h4{margin:14px 0 4px}
.reco-side .sl{margin:6px 0}.reco-side .sl label{display:flex;justify-content:space-between}
.reco-side input[type=range]{width:100%}
.reco-main{flex:1;min-width:0}
.muted{color:#777;font-size:12px}
.cards{display:flex;gap:10px;margin:8px 0}
.cards div{flex:1;border:1px solid #ddd;border-radius:8px;padding:8px 12px}
.cards b{display:block;font-size:22px}
.tabs{display:flex;gap:6px;margin:10px 0;align-items:center}
.tabs button{border:1px solid #ccc;background:#fff;border-radius:16px;padding:4px 12px;cursor:pointer}
.tabs button.on{background:#1f6feb;color:#fff;border-color:#1f6feb}
.tabs input{margin-left:auto;padding:4px 8px}
.table-wrap{overflow:auto;max-height:520px;border:1px solid #ddd}
table.grid{border-collapse:collapse;width:100%;font-size:13px}
table.grid th,table.grid td{padding:4px 8px;border-bottom:1px solid #eee;white-space:nowrap;text-align:right}
table.grid th{position:sticky;top:0;background:#f6f8fa;cursor:pointer}
table.grid td.t,table.grid th.t{text-align:left}
table.grid tbody tr{cursor:pointer}table.grid tbody tr:hover{background:#f3f8ff}
table.grid tbody tr.sel{background:#e6f0ff}
.bar{display:inline-block;height:8px;background:#1f6feb;border-radius:4px;vertical-align:middle;margin-right:4px}
#detail h3 a.ext{font-size:13px;font-weight:normal;margin-left:10px;color:#1f6feb;text-decoration:none}
#detail h3 a.ext:hover{text-decoration:underline}
.warn{color:#d97706;cursor:help}
.excl{font-size:11px;color:#888;border:1px solid #ccc;border-radius:8px;padding:0 5px}
.help-btn{border:none;background:none;color:#1f6feb;cursor:pointer;padding:0;font-size:13px}
.help-btn:hover{text-decoration:underline}
.help-overlay{position:fixed;inset:0;background:rgba(0,0,0,.35);display:flex;align-items:center;justify-content:center;z-index:100}
.help-overlay[hidden]{display:none}
.help-dialog{background:#fff;border-radius:10px;max-width:640px;width:92%;max-height:85vh;overflow:auto;padding:18px 22px;position:relative;font-size:14px;line-height:1.6}
.help-dialog h3{margin:0 0 6px}.help-dialog li{margin:6px 0}
.help-close{position:absolute;top:8px;right:12px;border:none;background:none;font-size:24px;cursor:pointer;color:#666}
.warn-box{background:#fff7e6;border:1px solid #f5c26b;border-radius:6px;padding:6px 10px;font-size:13px}
#detail table{border-collapse:collapse;font-size:13px;margin:8px 0}
#detail th,#detail td{border:1px solid #e3e3e3;padding:4px 8px;text-align:right}
#detail td.t,#detail th.t{text-align:left}
"""

SCRIPT = r"""
(function(){
const D = window.RECO_DATA, DEF = window.RECO_DEFAULT, DCF = window.RECO_DCF, LABELS = window.RECO_LABELS;
// 국내/미국 표기 (금액 단위, 주가 소수 자리, 시장 목록)
const U = Object.assign({money_div: 1e8, money_word: '억원', money_unit: '억', price_unit: '원', pd: 0, markets: ['KOSPI','KOSDAQ'], key: 'kr'}, window.RECO_UNIT || {});
const Q_KEYS = ['pass_roe','pass_debt','pass_fcf','pass_margin','pass_eps'], V_KEYS = ['pass_price','pass_mos'];
const ALL_KEYS = Object.keys(LABELS);
const SLIDERS = {
  quality: [['roe_avg_min','ROE 5년 평균 최소(%)',0,30,1],['roe_each_min','ROE 매년 최소(%)',0,20,1],
            ['debt_ratio_max','부채비율 최대(%)',20,300,10],['op_margin_min','영업이익률 평균 최소(%)',0,30,1],
            ['eps_up_ratio_min','EPS 증가한 해 비율 최소',0,1,0.05]],
  value: [['per_max','PER 최대',3,40,1],['pbr_max','PBR 최대',0.3,5,0.1],['per_pbr_max','PER×PBR 최대',5,60,0.5],
          ['mos_min','안전마진 최소(%)',-50,70,5]],
  target: [['min_fin_years','최소 재무 연수',2,5,1]],
};
let C = Object.assign({}, DEF), mode = 'all', sortKey = 'total_score', sortAsc = false, selCode = null, rows = [];
const $ = s => document.querySelector(s);
const nz = v => v === null || v === undefined || Number.isNaN(v);
const lin = (x, lo, hi) => { if (nz(x)) return 0; if (hi === lo) return x >= hi ? 1 : 0; return Math.min(1, Math.max(0, (x - lo) / (hi - lo))); };
const ge = (x, t) => !nz(x) && x >= t, le = (x, t) => !nz(x) && x <= t;

function evaluate(s){
  const e = {}, me = C.op_margin_min / 2;
  e.excluded = s.is_fx ? '외화 재무제표' : ((s.fin_years || 0) < C.min_fin_years ? '재무 부족' : (C.exclude_financial && s.fin_ind ? '금융업' : null));
  e.pass_roe = ge(s.roe_avg, C.roe_avg_min) && ge(s.roe_min, C.roe_each_min);
  e.pass_debt = le(s.debt_ratio, C.debt_ratio_max);
  e.pass_fcf = C.fcf_plus_all ? (s.fcf_years > 0 && s.fcf_plus_years === s.fcf_years) : (s.fcf_plus_years >= s.fcf_years - 1);
  e.pass_margin = ge(s.op_margin_avg, C.op_margin_min) && ge(s.op_margin_min, me);
  e.pass_eps = ge(s.eps_up_ratio, C.eps_up_ratio_min) && !nz(s.eps_cagr) && s.eps_cagr > 0;
  const perOk = !nz(s.per) && s.per > 0 && s.per <= C.per_max, pbrOk = !nz(s.pbr) && s.pbr > 0 && s.pbr <= C.pbr_max;
  e.pass_price = (perOk && pbrOk) || le(s.per_pbr, C.per_pbr_max);
  e.pass_mos = ge(s.margin_of_safety, C.mos_min);
  const sRoe = 0.7 * lin(s.roe_avg, 5, C.roe_avg_min) + 0.3 * lin(s.roe_min, 0, C.roe_each_min);
  const sDebt = lin(s.debt_ratio, C.debt_ratio_max * 2, C.debt_ratio_max);
  const sFcf = s.fcf_years ? s.fcf_plus_years / s.fcf_years : 0;
  const sMar = 0.7 * lin(s.op_margin_avg, 0, C.op_margin_min) + 0.3 * lin(s.op_margin_min, 0, me);
  const sEps = 0.5 * (nz(s.eps_up_ratio) ? 0 : s.eps_up_ratio) + 0.5 * lin(s.eps_cagr, 0, 10);
  const sPrice = lin(s.per_pbr, C.per_pbr_max * 2, C.per_pbr_max), sMos = lin(s.margin_of_safety, 0, C.mos_min * 2);
  e.quality_score = 20 * sRoe + 10 * sDebt + 10 * sFcf + 10 * sMar + 10 * sEps;
  e.value_score = 20 * sPrice + 20 * sMos;
  e.total_score = e.quality_score + e.value_score;
  e.pass_count = ALL_KEYS.filter(k => e[k]).length;
  e.quality_ok = Q_KEYS.every(k => e[k]); e.value_ok = V_KEYS.every(k => e[k]);
  e.recommended = !e.excluded && e.pass_count === ALL_KEYS.length;
  return Object.assign({}, s, e);
}

const f = (v, d = 1) => nz(v) ? '-' : Number(v).toLocaleString('ko-KR', {minimumFractionDigits: d, maximumFractionDigits: d});
const mark = b => b ? '✅' : '❌';
const esc = t => String(t).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const COLS = [
  ['name','종목명','t',s => esc(s.name) + (s.excluded ? ` <span class="excl">평가 제외: ${s.excluded}</span>` : '') + (s.value_trap_warn ? ' <span class="warn" title="기본 내재가치가 주가의 3배를 넘어요. 실적이 꺾일 위험이 반영된 가격인지 확인하세요.">⚠</span>' : '')], ['code',U.key === 'us' ? '티커' : '코드','t',s => s.code], ['market',U.key === 'us' ? '지수' : '시장','t',s => s.market],
  ['total_score','총점','',s => `<span class="bar" style="width:${Math.round(s.total_score*0.6)}px"></span>${f(s.total_score,0)}`],
  ['quality_score','회사(60)','',s => f(s.quality_score,0)], ['value_score','가격(40)','',s => f(s.value_score,0)],
  ['pass_count','통과(7)','',s => s.pass_count],
  ...ALL_KEYS.map(k => [k, LABELS[k], '', s => mark(s[k])]),
  ['close_price','종가','',s => f(s.close_price,U.pd)], ['intrinsic_value_cons','내재가치 보수','',s => f(s.intrinsic_value_cons,U.pd)],
  ['intrinsic_value','내재가치 기본','',s => f(s.intrinsic_value,U.pd)],
  ['margin_of_safety','안전마진 보수(%)','',s => f(s.margin_of_safety,0)], ['per','PER','',s => f(s.per)],
  ['pbr','PBR','',s => f(s.pbr,2)], ['roe_avg','ROE 평균','',s => f(s.roe_avg)],
  ['debt_ratio','부채비율','',s => f(s.debt_ratio,0)], ['op_margin_avg','영업이익률 평균','',s => f(s.op_margin_avg)],
];

function buildSliders(){
  for (const [grp, list] of Object.entries(SLIDERS)) {
    // 기본값이 막대 끝보다 크면(미국 기준 등) 막대 끝을 늘림
    $('#sliders-' + grp).innerHTML = list.map(([k, label, lo, hi, st]) =>
      `<div class="sl"><label>${label}<b id="v-${k}"></b></label><input type="range" id="c-${k}" min="${lo}" max="${Math.max(hi, (DEF[k] || 0) * 2)}" step="${st}"></div>`).join('');
  }
  document.querySelectorAll('.reco-side input').forEach(el => el.addEventListener('input', () => { readControls(); render(); }));
  $('#reset').onclick = () => { C = Object.assign({}, DEF); writeControls(); render(); };
  const help = $('#help'), closeHelp = () => { help.hidden = true; };
  $('#help-open').onclick = () => { help.hidden = false; $('#help-close').focus(); };
  $('#help-close').onclick = closeHelp;
  help.addEventListener('click', e => { if (e.target === help) closeHelp(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !help.hidden) closeHelp(); });
}
function writeControls(){
  for (const list of Object.values(SLIDERS)) for (const [k] of list) { $('#c-' + k).value = C[k]; $('#v-' + k).textContent = C[k]; }
  $('#c-exclude_financial').checked = C.exclude_financial; $('#c-fcf_plus_all').checked = C.fcf_plus_all;
}
function readControls(){
  for (const list of Object.values(SLIDERS)) for (const [k] of list) { C[k] = parseFloat($('#c-' + k).value); $('#v-' + k).textContent = C[k]; }
  C.exclude_financial = $('#c-exclude_financial').checked; C.fcf_plus_all = $('#c-fcf_plus_all').checked;
}

function render(){
  const markets = U.markets.filter((m, i) => $('#m-' + i).checked);
  const q = $('#q').value.trim().toLowerCase();
  const evald = D.stocks.map(evaluate);
  const all = evald.filter(s => !s.excluded && markets.includes(s.market));
  $('#cards').innerHTML = [['평가 종목', all.length], ['모든 기준 통과', all.filter(s => s.recommended).length],
    ['좋은 회사 기준 통과', all.filter(s => s.quality_ok).length], ['가격 기준 통과', all.filter(s => s.value_ok).length]]
    .map(([l, v]) => `<div>${l}<b>${v.toLocaleString()}</b></div>`).join('');
  let v = mode === 'all' ? all.filter(s => s.recommended) : mode === 'quality' ? all.filter(s => s.quality_ok)
        : mode === 'every' ? evald.filter(s => markets.includes(s.market))  // 평가 제외 종목까지 모두
        : [...all].sort((a, b) => b.total_score - a.total_score).slice(0, 50);
  if (q) v = v.filter(s => s.name.toLowerCase().includes(q) || s.code.toLowerCase().includes(q));
  const dir = sortAsc ? 1 : -1;
  v.sort((a, b) => { const x = a[sortKey], y = b[sortKey];
    if (typeof x === 'string') return dir * x.localeCompare(y, 'ko');
    return dir * ((nz(x) ? -Infinity : +x) - (nz(y) ? -Infinity : +y)); });
  rows = v;
  $('#grid thead').innerHTML = '<tr>' + COLS.map(([k, l, c]) =>
    `<th class="${c}" data-k="${k}">${l}${k === sortKey ? (sortAsc ? ' ▲' : ' ▼') : ''}</th>`).join('') + '</tr>';
  $('#grid tbody').innerHTML = v.map(s => `<tr data-code="${s.code}" class="${s.code === selCode ? 'sel' : ''}">` +
    COLS.map(([k, l, c, fn]) => `<td class="${c}">${fn(s)}</td>`).join('') + '</tr>').join('');
  $('#empty').hidden = v.length > 0;
  if (!v.find(s => s.code === selCode)) selCode = v.length ? v[0].code : null;
  renderDetail();
}

function renderDetail(){
  const s = rows.find(r => r.code === selCode);
  if (!s) { $('#detail').innerHTML = ''; return; }
  document.querySelectorAll('#grid tbody tr').forEach(tr => tr.classList.toggle('sel', tr.dataset.code === selCode));
  const pct = nz(s.eps_up_ratio) ? '-' : f(s.eps_up_ratio * 100, 0);
  const R = [
    ['ROE', `평균 ${f(s.roe_avg)}%, 최저 ${f(s.roe_min)}%`, `평균 ≥ ${C.roe_avg_min}%, 매년 ≥ ${C.roe_each_min}%`, s.pass_roe],
    ['부채비율', `${f(s.debt_ratio,0)}%`, `≤ ${C.debt_ratio_max}%`, s.pass_debt],
    ['FCF', `${f(s.fcf_years,0)}년 중 ${f(s.fcf_plus_years,0)}년 플러스`, C.fcf_plus_all ? '모든 해 플러스' : '한 해까지 마이너스 허용', s.pass_fcf],
    ['영업이익률', `평균 ${f(s.op_margin_avg)}%, 최저 ${f(s.op_margin_min)}%`, `평균 ≥ ${C.op_margin_min}%, 매년 ≥ ${C.op_margin_min/2}%`, s.pass_margin],
    ['EPS 성장', `연평균 ${f(s.eps_cagr)}%, 증가한 해 ${pct}%`, `증가한 해 ≥ ${Math.round(C.eps_up_ratio_min*100)}%, 연평균 > 0`, s.pass_eps],
    ['PER·PBR', `PER ${f(s.per)}, PBR ${f(s.pbr,2)}, 곱 ${f(s.per_pbr)}`, `PER ≤ ${C.per_max} 그리고 PBR ≤ ${C.pbr_max}, 또는 곱 ≤ ${C.per_pbr_max}`, s.pass_price],
    ['안전마진', `종가 ${f(s.close_price,U.pd)}${U.price_unit} / 내재가치 보수 ${f(s.intrinsic_value_cons,U.pd)}${U.price_unit} → ${f(s.margin_of_safety,0)}% (기본 ${f(s.intrinsic_value,U.pd)}${U.price_unit} → ${f(s.margin_of_safety_base,0)}%)`, `보수 기준 ≥ ${C.mos_min}%`, s.pass_mos],
  ];
  let h = `<h3>선정 근거 · ${esc(s.name)} (${s.code}) · 총점 ${f(s.total_score,0)}점 ${U.key === 'us'
      ? `<a class="ext" href="https://finance.yahoo.com/quote/${encodeURIComponent(s.code.replace('.', '-'))}" target="_blank" rel="noopener noreferrer">Yahoo Finance ↗</a> <a class="ext" href="https://kr.investing.com/search/?q=${encodeURIComponent(s.code)}" target="_blank" rel="noopener noreferrer">Investing.com ↗</a>`
      : `<a class="ext" href="https://stock.naver.com/domestic/stock/${encodeURIComponent(s.code)}/price" target="_blank" rel="noopener noreferrer">Npay증권 ↗</a>`}</h3>
    <table><tr><th class="t">기준</th><th class="t">이 종목</th><th class="t">기준값</th><th>통과</th></tr>` +
    R.map(r => `<tr><td class="t">${r[0]}</td><td class="t">${r[1]}</td><td class="t">${r[2]}</td><td>${mark(r[3])}</td></tr>`).join('') + '</table>';
  const eok = v => f(nz(v) ? null : v / U.money_div, 0);
  if (s.excluded) h += `<p class="warn-box">이 종목은 '${s.excluded}'(으)로 추천 평가에서 제외돼요. 아래 값은 참고용이에요.</p>`;
  if (s.value_trap_warn) h += `<p class="warn-box">⚠ 기본 내재가치가 주가의 ${DCF.trap_ratio}배를 넘어요. 숫자로는 싸 보이지만, 시장이 실적 꺾임 위험을 반영한 가격일 수 있으니 최근 실적과 사업 상황을 꼭 확인하세요.</p>`;
  h += `<p class="muted">내재가치(추정): 기준 FCF는 최근 ${DCF.oe_years}년 평균 ${eok(s.oe_avg3)}${U.money_word}과 최근 1년 ${eok(s.oe_last)}${U.money_word} 중 낮은 ${eok(s.owner_earnings)}${U.money_word}입니다.
    <b>기본</b>은 이 값을 성장률 ${f(s.growth_rate)}%(EPS ${f(s.eps_cagr)}%·매출 ${f(s.revenue_cagr)}%·FCF ${f(s.fcf_cagr)}% 성장률 중 최저, 0~${DCF.max_growth*100}%${s.recent_decline ? ', 최근 1년 EPS가 줄어 0% 적용' : ''})로
    ${DCF.years}년간 늘리고, <b>보수</b>는 성장 0%로 계산합니다.
    여기에 최근 사업연도 순현금 ${nz(s.net_cash) ? '(미수집, 0으로 계산)' : eok(s.net_cash) + U.money_word}(현금성자산+단기금융자산 − 차입금·사채·리스부채)을 더해 주식수로 나눕니다. 둘 다 할인율 ${DCF.discount_rate*100}%, 이후 영구성장률 ${DCF.terminal_growth*100}%이며 안전마진 통과 여부는 보수 값으로 판정합니다.
    가정에 따라 크게 달라지므로 참고용으로만 보세요.</p>`;
  const fin = D.fin[s.code];
  if (fin && fin.length) {
    const idx = Object.fromEntries(D.fin_cols.map((c, i) => [c, i]));
    const M = U.money_div, mu = U.money_unit;
    const L = [['revenue',`매출액(${mu})`,M,0],['operating_income',`영업이익(${mu})`,M,0],['net_income',`순이익(${mu})`,M,0],
      ['operating_cf',`영업CF(${mu})`,M,0],['capex',`CAPEX(${mu})`,M,0],['fcf',`FCF(${mu})`,M,0],['eps',`EPS(${U.price_unit})`,1,U.pd],
      ['roe','ROE(%)',1,1],['debt_ratio','부채비율(%)',1,0],['op_margin','영업이익률(%)',1,1]];
    h += '<h4>최근 5년 재무</h4><table><tr><th class="t">항목</th>' + fin.map(r => `<th>${r[idx.fiscal_year]}</th>`).join('') + '</tr>' +
      L.map(([k, l, div, d]) => `<tr><td class="t">${l}</td>` + fin.map(r => `<td>${nz(r[idx[k]]) ? '-' : f(r[idx[k]]/div, d)}</td>`).join('') + '</tr>').join('') + '</table>';
  }
  $('#detail').innerHTML = h;
}

function csv(){
  const head = COLS.map(c => c[1]);
  const body = rows.map(s => COLS.map(([k]) => { const v = s[k]; return typeof v === 'boolean' ? (v ? 'O' : 'X') : (nz(v) ? '' : `"${String(v).replace(/"/g,'""')}"`); }).join(','));
  const blob = new Blob(['﻿' + [head.join(','), ...body].join('\n')], {type: 'text/csv'});
  const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = `value_recommend${U.key === 'us' ? '_us' : ''}_${D.base_date}.csv`; a.click();
}

document.addEventListener('DOMContentLoaded', () => {
  $('#caption').textContent = D.base_date
    ? `${U.key === 'us' ? 'S&P 1500 종목과 버핏 보유 종목을 ' : ''}버핏식 기준(꾸준한 ROE, 낮은 부채, 안정적 현금흐름, 적정 가격, 안전마진)으로 걸러 점수를 매긴 종목 · 시세 기준일 ${D.base_date} · 재무 최근 5년 · 내재가치와 안전마진은 추정치 · 생성 ${window.RECO_GENERATED}`
    : '추천 결과가 없습니다. 수집 배치와 추천 배치를 먼저 실행해 주세요.';
  buildSliders(); writeControls();
  document.querySelectorAll('#modes button').forEach(b => b.onclick = () => {
    mode = b.dataset.mode; document.querySelectorAll('#modes button').forEach(x => x.classList.toggle('on', x === b)); render(); });
  $('#q').addEventListener('input', render);
  $('#grid thead').addEventListener('click', e => { const k = e.target.closest('th')?.dataset.k; if (!k) return;
    if (k === sortKey) sortAsc = !sortAsc; else { sortKey = k; sortAsc = ['name','code','market'].includes(k); } render(); });
  $('#grid tbody').addEventListener('click', e => { const tr = e.target.closest('tr'); if (!tr) return; selCode = tr.dataset.code; renderDetail(); });
  $('#csv').onclick = csv;
  render();
});
})();
"""


def _json(obj) -> str:
    # </script> 등이 들어가도 깨지지 않도록
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


def render_content(data: dict, region: Region | str = KR) -> tuple[str, str, str]:
    """(본문 HTML, 페이지 전용 CSS, 페이지 전용 JS) — 공통 템플릿에 끼워 넣을 조각"""
    region = get_region(region)
    unit = {"money_div": region.money_div, "money_word": region.money_word, "money_unit": region.money_unit,
            "price_unit": region.price_unit, "pd": region.price_digits, "markets": list(region.markets),
            "key": region.key}
    try:
        from web_build.common import region_tabs
        tabs = region_tabs("recommend", region)
    except ImportError:
        tabs = ""
    groups = list(region.extra.get("groups") or region.markets)  # 미국은 시장 대신 소속 지수로 고름
    unit["markets"] = groups
    markets = "\n    ".join(f'<label><input type="checkbox" id="m-{i}" checked> {html.escape(m)}</label>'
                           for i, m in enumerate(groups))
    body = (BODY.replace("__TABS__", tabs).replace("__MARKETS__", markets)
            .replace("__QHINT__", "종목명/티커 검색" if region.key == "us" else "종목명/코드 검색"))
    js = (
        f"window.RECO_DATA={_json(data)};\n"
        f"window.RECO_DEFAULT={_json({**DEFAULT_CRITERIA, **region.criteria})};\n"
        f"window.RECO_DCF={_json(DCF)};\n"
        f"window.RECO_LABELS={_json(CRITERIA_LABELS)};\n"
        f"window.RECO_GENERATED={_json(datetime.now().strftime('%Y-%m-%d %H:%M'))};\n"
        f"window.RECO_UNIT={_json(unit)};\n"
        + SCRIPT
    )
    return body, STYLE, js


def _standalone(title: str, body: str, css: str, js: str) -> str:
    """공통 템플릿(web_build.base)이 없을 때 쓰는 최소 페이지"""
    return (f'<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title>'
            f'<style>body{{font-family:-apple-system,"Apple SD Gothic Neo",sans-serif;margin:16px}}{css}</style></head>'
            f'<body>{body}<script>{js}</script></body></html>')


def build(out_dir: Path = WEB_DIR, region: Region | str = KR) -> Path:
    region = get_region(region)
    data = load_data(region)
    body, css, js = render_content(data, region)
    name = "추천" + (" (미국)" if region.key == "us" else "")
    title = f"{name} | 가치투자 종목 발굴"
    try:
        from web_build.base import render_page  # 분석 스레드의 공통 템플릿
        # 공통 틀이 " | 가치투자 종목 발굴" 을 붙이므로 화면 이름만 넘김
        page = render_page(title=name, active="recommend", body=body, extra_css=css, extra_js=js)
    except ImportError:
        page = _standalone(title, body, css, js)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / OUT_FILE.replace(".html", f"{region.suffix}.html")
    tmp = out.with_suffix(".tmp")
    tmp.write_text(page, encoding="utf-8")
    tmp.replace(out)
    out.chmod(0o644)  # 웹서버(워드프레스)가 읽을 수 있게
    log.info(f"{out} 생성: 종목 {len(data['stocks'])}개, 기준일 {data['base_date']}")
    return out


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    print(build())
    sys.exit(0)
