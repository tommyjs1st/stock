"""홈 화면 (web/index.html): 메뉴 안내 + 최근 배치 실행 이력"""
from pathlib import Path

from common.queries import batch_history
from web_build.common import esc, page, write_page


def build() -> Path:
    hist = batch_history(10)
    if hist.empty:
        table = '<p class="muted">아직 배치 실행 기록이 없습니다.</p>'
    else:
        head = "".join(f"<th>{t}</th>" for t in ["배치", "시작", "종료", "상태", "대상", "성공", "실패", "메모"])
        rows = "".join(
            "<tr>" + "".join(f'<td class="txt">{esc("" if v is None or str(v) in ("NaT", "nan", "None") else v)}</td>'
                             for v in r) + "</tr>"
            for r in hist.itertuples(index=False)
        )
        table = f'<div class="tablewrap"><table class="data"><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>'
    body = f"""
<h1>가치투자 종목 발굴</h1>
<p>워런 버핏식 가치투자 관점으로 국내 주식(코스피·코스닥)을 살펴봅니다. 데이터는 매일 배치로 갱신됩니다.</p>
<ul>
  <li><a href="analysis.php"><b>분석</b></a>: 종목별 PER, PBR, ROE, 부채비율, 현금흐름, 수익률 표</li>
  <li><a href="recommend.php"><b>추천</b></a>: 버핏식 기준으로 걸러낸 종목</li>
</ul>
<h2>최근 배치 실행</h2>
{table}
"""
    return write_page("index.html", page("홈", "index.html", body))
