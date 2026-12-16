"""정적 웹 페이지 공통 (워드프레스 웹 루트에서 심볼릭링크로 서비스)

~/wordpress/value -> /Users/jsshin/RESTAPI/value/web
web/ 에는 로그인 확인용 PHP(index.php, analysis.php, recommend.php)와 assets 만 두고,
실제 HTML 은 웹에서 직접 열 수 없는 web_private/ 에 저장합니다(PHP 가 워드프레스 로그인 확인 후 출력).
각 화면 모듈은 build() -> Path 를 제공하고, page() 로 공통 머리말·메뉴를 씌운 뒤 write_page() 로 저장합니다.
"""
import html
import json
import math
import os
import tempfile
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from common.config import BASE_DIR

WEB_DIR = BASE_DIR / "web"              # 공개(워드프레스 링크 대상)
PRIVATE_DIR = BASE_DIR / "web_private"  # 비공개 HTML
ASSET_VERSION = datetime.now().strftime("%Y%m%d%H%M")  # 캐시 무효화용

MENU = [("index.php", "홈"), ("analysis.php", "분석"), ("recommend.php", "추천")]


def esc(text) -> str:
    return html.escape("" if text is None else str(text))


def page(title: str, active: str, body: str, extra_head: str = "", scripts: str = "") -> str:
    """공통 HTML 틀. active 는 화면 이름(예: 'analysis', 'analysis.html', 'analysis.php' 모두 가능)"""
    active = active.rsplit(".", 1)[0]
    nav = "".join(
        '<a href="{}"{}>{}</a>'.format(href, ' class="on"' if href.rsplit(".", 1)[0] == active else "", esc(label))
        for href, label in MENU
    )
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} | 가치투자 종목 발굴</title>
<link rel="stylesheet" href="assets/style.css?v={ASSET_VERSION}">
{extra_head}
</head>
<body>
<header class="top"><strong class="brand">가치투자 종목 발굴</strong><nav>{nav}</nav></header>
<main>
{body}
</main>
<footer>생성 {datetime.now():%Y-%m-%d %H:%M} · 투자 판단의 참고 자료이며 매매 권유가 아닙니다.</footer>
{scripts}
</body>
</html>
"""


# 분석 화면 탭 뒤에 붙는 보유 종목 화면 (파일 이름, 탭 이름)
HOLDING_TABS = [("buffett", "버핏 보유"), ("allweather", "올웨더"), ("bridgewater", "브리지워터")]


def region_tabs(screen: str, region=None, holding: str = "buffett") -> str:
    """분석·추천 화면 위 "국내 | 미국" 전환 탭. 분석에는 "버핏 보유 | 올웨더 | 브리지워터"가 추가됩니다.
    screen: 'analysis' / 'recommend', region: common.region.Region (None 이면 보유 종목 화면, holding 이 선택된 탭)"""
    from common.region import REGIONS
    links = "".join(
        '<a href="{}{}.php"{}>{}</a>'.format(screen, r.suffix, ' class="on"' if region is not None and r.key == region.key else "",
                                             esc(r.label))
        for r in REGIONS.values()
    )
    if screen == "analysis":  # 보유 종목 화면(버핏·올웨더·브리지워터)은 분석 화면에서만 전환
        links += "".join('<a href="{}.php"{}>{}</a>'.format(k, ' class="on"' if region is None and k == holding else "", esc(label))
                         for k, label in HOLDING_TABS)
    return f'<nav class="region-tabs">{links}</nav>'


def _default(o):
    if isinstance(o, Decimal):
        return float(o)
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    if hasattr(o, "item"):  # numpy 스칼라
        return o.item()
    raise TypeError(f"JSON 변환 불가: {type(o)}")


def _clean(o):
    if isinstance(o, float) and (math.isnan(o) or math.isinf(o)):
        return None
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    return o


def json_for_html(obj) -> str:
    """<script> 안에 넣어도 안전한 JSON (NaN → null, '</' 이스케이프)"""
    text = json.dumps(_clean(json.loads(json.dumps(obj, default=_default))), ensure_ascii=False, separators=(",", ":"))
    return text.replace("</", "<\\/")


def records(df) -> list[dict]:
    """DataFrame → JSON 가능한 dict 목록 (NaN → None)"""
    return _clean(json.loads(df.to_json(orient="records", date_format="iso", force_ascii=False)))


def write_page(filename: str, content: str) -> Path:
    """web_private/ 아래에 원자적으로 저장 (작성 중인 파일이 보이지 않게)"""
    PRIVATE_DIR.mkdir(parents=True, exist_ok=True)
    target = PRIVATE_DIR / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".tmp_", suffix=target.suffix)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(content)
    os.chmod(tmp, 0o644)  # 웹서버가 읽을 수 있도록
    os.replace(tmp, target)
    return target
