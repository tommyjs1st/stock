"""
실시간 주식 모니터링 웹 뷰어 (브라우저 버전, 기존 PyQt 프로그램을 대체)
상단: 계좌별 누적 수익률 차트(계좌번호순, 좌→우) + 키움 보유종목 / 하단: trading_list.json 관심종목

실행: python stock_dashboard.py            (종료: Ctrl+C)
      python stock_dashboard.py --port 8766 --interval 30 --no-browser

계좌 정보가 표시되므로 이 컴퓨터(127.0.0.1)에서만 접속할 수 있고, 조회 전용입니다.
"""
import argparse
import json
import logging
import os
import threading
import yaml
import pymysql
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE_DIR)  # trading_list.json, config.yaml 등 상대경로 사용

from data_fetcher import DataFetcher

try:
    from kiwoom_api_client import KiwoomAPIClient
    KIWOOM_AVAILABLE = True
except ImportError:
    KIWOOM_AVAILABLE = False

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("stock_dashboard")

HISTORY_DAYS = 30         # 차트에 표시할 최근 기록 수
HOLDINGS_RELOAD_SEC = 300  # 보유종목 목록(키움)은 5분마다 다시 조회


def num(value, default=0.0):
    """NaN/None을 안전하게 float로 변환"""
    try:
        value = float(value)
        return default if value != value else value
    except (TypeError, ValueError):
        return default


def db_query(sql, params=()):
    """config.yaml의 DB 설정으로 조회 (실패 시 예외)"""
    with open("config.yaml", "r", encoding="utf-8") as f:
        c = yaml.safe_load(f)["database"]
    conn = pymysql.connect(**{k: c[k] for k in
                              ("host", "port", "user", "password", "database", "charset") if k in c})
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()
    finally:
        conn.close()


class Monitor:
    """주기적으로 시세를 조회해 최신 결과를 메모리에 보관"""

    def __init__(self, interval):
        self.interval = interval
        self.fetcher = DataFetcher()
        self.kiwoom = None
        if KIWOOM_AVAILABLE:
            try:
                self.kiwoom = KiwoomAPIClient()
            except Exception as e:
                logger.error(f"키움 API 초기화 실패: {e}")
        self.holdings = []
        self.holdings_loaded_at = 0.0
        self.ma20_map = {}
        self.snapshot = {"updated_at": None, "status": "starting"}
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.reload_requested = True

    # ---------- 조회 ----------
    def load_ma20_map(self):
        """일봉 수집기가 DB에 저장해 둔 20일 평균 중 종목별 최신 값 (최근 10일 이내)"""
        try:
            rows = db_query(
                "SELECT p.stock_code, p.ma20 FROM daily_stock_prices p "
                "JOIN (SELECT stock_code, MAX(trade_date) d FROM daily_stock_prices GROUP BY stock_code) m "
                "ON m.stock_code = p.stock_code AND m.d = p.trade_date "
                "WHERE p.ma20 IS NOT NULL AND p.trade_date >= DATE_SUB(CURDATE(), INTERVAL 10 DAY)")
            self.ma20_map = {code: float(v) for code, v in rows}
        except Exception as e:
            logger.error(f"20일평균 DB 조회 실패 (실시간 계산으로 대체): {e}")
            self.ma20_map = {}

    def ma20(self, code):
        if code in self.ma20_map:
            return self.ma20_map[code]
        # DB에 없는 종목(수집 대상 밖 등)은 API로 직접 계산
        try:
            df = self.fetcher.get_period_price_data(code, days=20)
            if df is not None and not df.empty and len(df) >= 20:
                return float(df["stck_clpr"].tail(20).mean())
        except Exception as e:
            logger.debug(f"{code}: 20일평균 계산 오류: {e}")
        return None

    def price(self, code):
        try:
            result = self.fetcher.get_current_price(code)
            if result and len(result) >= 3:
                return result[0], result[1], result[2]
        except Exception as e:
            logger.debug(f"{code}: 현재가 조회 오류: {e}")
        return None, None, None

    def load_holdings(self):
        if not self.kiwoom:
            return
        try:
            df = self.kiwoom.get_holdings_all()
            self.holdings = [] if df.empty else df.to_dict("records")
            self.holdings_loaded_at = datetime.now().timestamp()
        except Exception as e:
            logger.error(f"보유종목 조회 실패: {e}")

    def holdings_rows(self):
        rows = []
        total_eval = total_pl = 0.0
        for h in self.holdings:
            code = h.get("stock_code", "")
            qty = num(h.get("quantity"))
            avg = num(h.get("avg_price"))
            cur, _, prev = self.price(code)
            row = {
                "account": h.get("account_description") or h.get("account_alias", ""),
                "alias": h.get("account_alias", ""),
                "code": code, "name": h.get("stock_name", ""),
                "quantity": qty, "avg_price": avg, "ma20": self.ma20(code),
                "price": cur, "prev_close": prev,
            }
            if cur:
                eval_amount = cur * qty
                pl = eval_amount - avg * qty
                row.update({
                    "eval": eval_amount, "pl": pl,
                    "pl_rate": pl / (avg * qty) * 100 if avg * qty > 0 else 0,
                    "diff": cur - prev if prev else None,
                    "rate": (cur - prev) / prev * 100 if prev else None,
                })
                total_eval += eval_amount
                total_pl += pl
            rows.append(row)
        deposit = 0.0
        if self.kiwoom:
            try:
                deposit = num(self.kiwoom.get_deposit())
            except Exception as e:
                logger.warning(f"예수금 조회 실패: {e}")
        cost = total_eval - total_pl
        summary = {
            "count": len(rows), "eval": total_eval, "deposit": deposit,
            "assets": total_eval + deposit, "pl": total_pl,
            "pl_rate": total_pl / cost * 100 if cost > 0 else 0,
        }
        return rows, summary

    def watchlist_rows(self):
        try:
            with open("trading_list.json", "r", encoding="utf-8") as f:
                stocks = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            logger.error(f"trading_list.json 읽기 실패: {e}")
            return [], {"count": 0, "up": 0, "down": 0, "same": 0}
        rows = []
        up = down = same = 0
        for s in stocks:
            code = s.get("code", "")
            saved = num(s.get("price"))
            cur, vol, _ = self.price(code)
            row = {
                "code": code, "name": s.get("name", ""), "saved_price": saved,
                "score": s.get("score", 0), "signals": s.get("signals", []),
                "price": cur, "volume": vol, "ma20": self.ma20(code),
            }
            if cur and vol:
                diff = cur - saved
                row["diff"] = diff
                row["rate"] = diff / saved * 100 if saved > 0 else 0
                if diff > 0:
                    up += 1
                elif diff < 0:
                    down += 1
                else:
                    same += 1
            rows.append(row)
        return rows, {"count": len(rows), "up": up, "down": down, "same": same}

    def profit_history(self, holdings):
        """계좌별 누적 수익률 (총평가손익 / 총매입금액), 계좌번호 오름차순

        과거: DB portfolio_history(save_daily_snapshot.py가 저장)를 계좌·날짜별로 합산
        오늘: 보유종목 표와 같은 실시간 값 (DB에 오늘 기록이 있으면 대체)
        """
        if not self.kiwoom:
            return []
        accounts = sorted(self.kiwoom.config.get_enabled_accounts().items(),
                          key=lambda kv: kv[1].get("account_no", ""))
        past = {}
        try:
            rows = db_query(
                "SELECT account_alias, date, SUM(profit_loss), SUM(eval_amount) "
                "FROM portfolio_history WHERE date >= DATE_SUB(CURDATE(), INTERVAL 90 DAY) "
                "GROUP BY account_alias, date ORDER BY date")
            for alias, day, pl, ev in rows:
                cost = num(ev) - num(pl)
                if cost > 0:  # 보유종목이 없던 날은 제외
                    past.setdefault(alias, []).append({"day": day, "rate": num(pl) / cost * 100})
        except Exception as e:
            logger.error(f"수익률 이력 조회 실패: {e}")

        today = datetime.now().date()
        result = []
        for alias, info in accounts:
            history = past.get(alias, [])[-HISTORY_DAYS:]
            live = [h for h in holdings if h["alias"] == alias and h.get("eval") is not None]
            ev = sum(h["eval"] for h in live)
            pl = sum(h["pl"] for h in live)
            if ev - pl > 0:
                history = [h for h in history if h["day"] != today]
                history.append({"day": today, "rate": pl / (ev - pl) * 100})
            result.append({
                "alias": alias,
                "label": info.get("description") or alias,
                "history": [{"date": h["day"].strftime("%m/%d"), "rate": h["rate"]} for h in history],
            })
        return result

    def refresh(self):
        self.load_ma20_map()
        now = datetime.now().timestamp()
        if self.reload_requested or now - self.holdings_loaded_at > HOLDINGS_RELOAD_SEC:
            self.load_holdings()
            self.reload_requested = False
        holdings, holdings_summary = self.holdings_rows()
        watchlist, watch_summary = self.watchlist_rows()
        snapshot = {
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "status": "ok", "interval": self.interval,
            "kiwoom": self.kiwoom is not None,
            "accounts": self.profit_history(holdings),
            "holdings": holdings, "holdings_summary": holdings_summary,
            "watchlist": watchlist, "watch_summary": watch_summary,
        }
        with self.lock:
            self.snapshot = snapshot

    def loop(self):
        while True:
            try:
                self.refresh()
                logger.info("업데이트 완료")
            except Exception as e:
                logger.exception("업데이트 실패")
                with self.lock:
                    self.snapshot = {**self.snapshot, "status": f"error: {e}"}
            self.wake.wait(self.interval)
            self.wake.clear()

    def get(self):
        with self.lock:
            return self.snapshot

    def request_refresh(self, reload_holdings):
        self.reload_requested = self.reload_requested or reload_holdings
        self.wake.set()


def make_handler(monitor, port):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, body, ctype):
            self.send_response(code)
            self.send_header("Content-Type", f"{ctype}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _host_ok(self):
            # DNS rebinding 방지: 로컬 주소로 접속한 요청만 허용
            if self.headers.get("Host") in allowed_hosts:
                return True
            self.send_error(403)
            return False

        def do_GET(self):
            if not self._host_ok():
                return
            path = self.path.split("?")[0]
            if path == "/":
                self._send(200, HTML.encode("utf-8"), "text/html")
            elif path == "/api/data":
                self._send(200, json.dumps(monitor.get(), ensure_ascii=False).encode("utf-8"),
                           "application/json")
            else:
                self.send_error(404)

        def do_POST(self):
            if not self._host_ok():
                return
            if self.headers.get("X-Requested-With") != "monitor":
                self.send_error(403)
                return
            path = self.path.split("?")[0]
            if path in ("/api/refresh", "/api/reload"):
                monitor.request_refresh(reload_holdings=(path == "/api/reload"))
                self._send(200, b"{}", "application/json")
            else:
                self.send_error(404)

    return Handler


HTML = r"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>실시간 주식 모니터링</title>
<style>
:root{--bg:#1e1e1e;--card:#2b2b2b;--line:#3a3a3a;--fg:#e0e0e0;--mute:#888;--up:#ff4444;--down:#4488ff;--ma:#ffa500}
*{box-sizing:border-box}
body{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:14px -apple-system,"Apple SD Gothic Neo","Malgun Gothic",sans-serif}
h2{font-size:16px;margin:20px 0 8px}
.bar{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
button{background:#3a3a3a;color:var(--fg);border:1px solid #555;border-radius:4px;padding:6px 12px;cursor:pointer}
button:hover{background:#4a4a4a}
.mute{color:var(--mute)}
.card{background:var(--card);border:1px solid var(--line);border-radius:6px;padding:8px;overflow-x:auto}
table{border-collapse:collapse;width:100%}
th,td{padding:6px 10px;text-align:right;border-bottom:1px solid var(--line);white-space:nowrap}
th{color:var(--mute);font-weight:normal;position:sticky;top:0;background:var(--card)}
td.l,th.l{text-align:left} td.c,th.c{text-align:center}
td.name{font-weight:bold;font-size:15px}
tr:nth-child(even) td{background:#303030}
.up{color:var(--up)}.down{color:var(--down)}.ma{color:var(--ma)}
.sum{margin:8px 2px;color:var(--fg)}
#charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(380px,1fr));gap:12px}
.ctitle{margin:0 0 4px 4px;font-size:14px}
canvas{width:100%;height:220px;display:block}
.err{color:var(--up)}
</style></head><body>
<div class="bar">
  <button id="refresh">🔄 수동 업데이트</button>
  <button id="reload">💼 종목 새로고침</button>
  <span class="mute" id="stamp">마지막 업데이트: -</span>
  <span class="err" id="err"></span>
</div>
<div id="chartbox"><h2>📈 계좌별 누적 수익률 추이 (최근 30일)</h2><div id="charts"></div></div>
<div id="hbox"><h2>💼 키움 보유종목</h2><div class="card"><table id="holdings"></table></div><div class="sum" id="hsum"></div></div>
<h2>📋 관심종목 (trading_list.json)</h2><div class="card"><table id="watch"></table></div><div class="sum" id="wsum"></div>
<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const n=(v,d=0)=>v==null?"-":Number(v).toLocaleString("ko-KR",{minimumFractionDigits:d,maximumFractionDigits:d});
const sg=(v,d=0)=>v==null?"-":(v>0?"+":"")+n(v,d);
const cls=v=>v>0?"up":v<0?"down":"";
const td=(t,c="",k="")=>`<td class="${k} ${c}">${t}</td>`;
function head(cols){return "<thead><tr>"+cols.map(([t,k])=>`<th class="${k||""}">${t}</th>`).join("")+"</tr></thead>"}

function drawChart(cv,hist){
  if(!hist.length)return;
  const dpr=devicePixelRatio||1,W=cv.clientWidth,H=cv.clientHeight;
  cv.width=W*dpr;cv.height=H*dpr;const g=cv.getContext("2d");g.scale(dpr,dpr);
  const r=hist.map(h=>h.rate),lo=Math.min(0,...r),hi=Math.max(0,...r),pad=(hi-lo||1)*.1;
  const L=50,R=10,T=10,B=28,y=v=>T+(H-T-B)*(1-(v-(lo-pad))/((hi+pad)-(lo-pad))),x=i=>L+(W-L-R)*(hist.length>1?i/(hist.length-1):.5);
  g.font="11px sans-serif";g.fillStyle="#e0e0e0";g.strokeStyle="#444";
  for(let k=0;k<=4;k++){const v=lo-pad+((hi+pad)-(lo-pad))*k/4;g.beginPath();g.moveTo(L,y(v));g.lineTo(W-R,y(v));g.stroke();g.textAlign="right";g.fillText(v.toFixed(1)+"%",L-6,y(v)+4)}
  g.strokeStyle="#888";g.setLineDash([4,4]);g.beginPath();g.moveTo(L,y(0));g.lineTo(W-R,y(0));g.stroke();g.setLineDash([]);
  const step=Math.max(1,Math.ceil(hist.length/8));g.textAlign="center";g.fillStyle="#e0e0e0";
  hist.forEach((h,i)=>{if(i%step==0)g.fillText(h.date,x(i),H-8)});
  g.strokeStyle="#4a9eff";g.lineWidth=2;g.beginPath();r.forEach((v,i)=>i?g.lineTo(x(i),y(v)):g.moveTo(x(i),y(v)));g.stroke();
  g.fillStyle="#4a9eff";r.forEach((v,i)=>{g.beginPath();g.arc(x(i),y(v),3,0,7);g.fill()});
}

function drawCharts(accounts){
  $("chartbox").style.display=accounts.length?"":"none";
  const box=$("charts");
  if(box.children.length!==accounts.length){
    box.innerHTML=accounts.map(()=>'<div class="card"><h3 class="ctitle"></h3><canvas></canvas></div>').join("");
  }
  accounts.forEach((a,i)=>{
    const card=box.children[i],r=a.history.map(h=>h.rate),last=r.length?r[r.length-1]:null;
    card.querySelector("h3").innerHTML=esc(a.label)+(last==null?' <span class="mute">(기록 없음)</span>':` (현재: <span class="${cls(last)}">${sg(last,2)}%</span>)`);
    drawChart(card.querySelector("canvas"),a.history);
  });
}

function render(d){
  $("stamp").textContent="마지막 업데이트: "+(d.updated_at||"-")+(d.interval?` (${d.interval}초마다)`:"");
  $("err").textContent=d.status&&d.status!=="ok"&&d.status!=="starting"?d.status:"";
  if(d.status==="starting"){$("stamp").textContent="첫 조회 중...";return}
  drawCharts(d.accounts||[]);
  $("hbox").style.display=d.kiwoom?"":"none";
  $("holdings").innerHTML=head([["계좌","l"],["종목코드","l"],["종목명","l"],["보유수량"],["평단가"],["현재가"],["전일종가"],["전일대비"],["등락률"],["평가금액"],["손익"],["수익률"],["20일평균"],["상태","c"]])+
   "<tbody>"+d.holdings.map(h=>{
     const day=cls(h.diff),pl=cls(h.pl),st=h.price==null?"대기중":h.pl>0?"수익":h.pl<0?"손실":"보합";
     return "<tr>"+td(esc(h.account),"","l")+td(esc(h.code),"","l")+td(esc(h.name),"","l name")+td(n(h.quantity))+td(n(h.avg_price))+
       td(n(h.price),day)+td(n(h.prev_close))+td(sg(h.diff),day)+td(h.rate==null?"-":sg(h.rate,2)+"%",day)+
       td(n(h.eval))+td(sg(h.pl),pl)+td(h.pl_rate==null?"-":sg(h.pl_rate,2)+"%",pl)+td(n(h.ma20),"ma")+td(st,"","c")+"</tr>"}).join("")+"</tbody>";
  const s=d.holdings_summary||{};
  $("hsum").innerHTML=`보유종목: ${s.count}개 | 총자산: ${n(s.assets)}원 (주식 ${n(s.eval)} + 예수금 ${n(s.deposit)}) | 총손익: <span class="${cls(s.pl)}">${sg(s.pl)}원 (${sg(s.pl_rate,2)}%)</span>`;
  $("watch").innerHTML=head([["종목코드","l"],["종목명","l"],["현재가"],["20일평균"],["전일종가"],["전일대비"],["등락률"],["거래량"],["점수","c"],["신호","l"],["상태","c"]])+
   "<tbody>"+d.watchlist.map(w=>{
     const c=cls(w.diff),st=w.price==null?"Waiting...":w.diff?"Active":"Waiting";
     return "<tr>"+td(esc(w.code),"","l")+td(esc(w.name),"","l name")+td(n(w.price),c)+td(n(w.ma20),"ma")+td(n(w.saved_price))+
       td(sg(w.diff),c)+td(w.rate==null?"-":sg(w.rate,2)+"%",c)+td(n(w.volume))+td(esc(w.score),"","c")+td(esc((w.signals||[]).join(", ")),"","l")+td(st,"","c")+"</tr>"}).join("")+"</tbody>";
  const w=d.watch_summary||{};$("wsum").textContent=`종목 수: ${w.count} | 상승: ${w.up} | 하락: ${w.down} | 보합: ${w.same}`;
}

let last=null;
async function load(){try{const r=await fetch("/api/data");last=await r.json();render(last)}catch(e){$("err").textContent="서버 연결 실패"}}
async function post(p){await fetch(p,{method:"POST",headers:{"X-Requested-With":"monitor"}});setTimeout(load,3000)}
$("refresh").onclick=()=>post("/api/refresh");$("reload").onclick=()=>post("/api/reload");
addEventListener("resize",()=>last&&drawCharts(last.accounts||[]));
load();setInterval(load,5000);
</script></body></html>
"""


def main():
    parser = argparse.ArgumentParser(description="실시간 주식 모니터링 웹 뷰어")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--interval", type=int, default=60, help="시세 업데이트 간격(초, 기본 60)")
    parser.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않음")
    args = parser.parse_args()

    monitor = Monitor(max(10, args.interval))
    threading.Thread(target=monitor.loop, daemon=True).start()

    # 이 컴퓨터에서만 접속 가능
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(monitor, args.port))
    url = f"http://127.0.0.1:{args.port}/"
    print(f"📊 {url} (종료: Ctrl+C)")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
