"""홈 화면 (web/index.html): 메뉴 안내 + 최근 배치 실행 이력"""
import logging
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from common.queries import batch_history
from web_build.common import esc, page, write_page


BATCH_NAMES = {"value_collect": "수집", "value_recommend": "추천",
               "value_collect_us": "미국 수집", "value_recommend_us": "미국 추천",
               "value_collect_us_13f": "미국 13F"}
STATUS = {"done": ("완료", ""), "failed": ("실패", "neg"), "running": ("진행 중", "running")}
STALE_HOURS = 6  # 이보다 오래 running 이면 중단된 것으로 봄


def _txt(v) -> str:
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return ""
    if isinstance(v, (datetime, pd.Timestamp)):
        return v.strftime("%m-%d %H:%M")
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _status(r: dict) -> str:
    label, cls = STATUS.get(r["status"], (r["status"], ""))
    started = r.get("started_at")
    if r["status"] == "running" and started is not None and not pd.isna(started) \
            and pd.Timestamp(started) < pd.Timestamp(datetime.now() - timedelta(hours=STALE_HOURS)):
        label, cls = "중단됨", "muted"
    return f'<span class="{cls}">{esc(label)}</span>' if cls else esc(label)


def build() -> Path:
    hist = batch_history(10)
    if hist.empty:
        table = '<p class="muted">아직 배치 실행 기록이 없습니다.</p>'
    else:
        head = "".join(f"<th>{t}</th>" for t in ["배치", "시작", "종료", "상태", "대상", "성공", "실패", "메모"])
        rows = []
        for r in hist.to_dict("records"):
            cells = [esc(BATCH_NAMES.get(r["batch_name"], r["batch_name"])), esc(_txt(r["started_at"])),
                     esc(_txt(r["finished_at"])), _status(r),
                     *(esc(_txt(r[k])) for k in ("total_cnt", "success_cnt", "fail_cnt", "message"))]
            tr = ' class="running-row"' if r["status"] == "running" and "running" in cells[3] else ""
            rows.append(f"<tr{tr}>" + "".join(f'<td class="txt">{c}</td>' for c in cells) + "</tr>")
        table = (f'<p class="muted">{datetime.now():%m-%d %H:%M} 기준</p>'
                 f'<div class="tablewrap"><table class="data"><thead><tr>{head}</tr></thead>'
                 f'<tbody>{"".join(rows)}</tbody></table></div>')
    body = f"""
<h1>가치투자 종목 발굴</h1>
<p>워런 버핏식 가치투자 관점으로 국내 주식(코스피·코스닥)과 미국 주식(S&amp;P 500·400·600)을 살펴봅니다. 데이터는 매일 배치로 갱신되며, 분석·추천 화면 위 "국내 | 미국" 탭으로 전환하며, 분석 화면에는 "버핏 보유·올웨더·브리지워터" 탭이 더 있습니다. <a href="buffett.php">버핏 보유 종목</a>은 버크셔 해서웨이의 분기 13F 보고서 기준입니다. <a href="allweather.php">올웨더</a>는 브리지워터 올웨더 ETF(ALLW)의 자산군 노출과 보유 내역(분기마다 갱신), <a href="bridgewater.php">브리지워터</a>는 브리지워터 어소시에이츠의 13F 주식 보유 종목입니다.</p>
<ul>
  <li><a href="analysis.php"><b>분석</b></a>: 종목별 PER, PBR, ROE, 부채비율, 현금흐름, 수익률 표</li>
  <li><a href="recommend.php"><b>추천</b></a>: 버핏식 기준으로 걸러낸 종목</li>
</ul>
<h2>최근 배치 실행</h2>
{table}
"""
    return write_page("index.html", page("홈", "index.html", body))


def refresh() -> None:
    """배치 시작·종료 때 첫 화면만 다시 만듦. 실패해도 배치는 계속 진행"""
    try:
        build()
    except Exception as e:  # noqa: BLE001
        logging.getLogger("value").warning(f"첫 화면 갱신 실패: {e}")
