"""추천 화면 등에서 쓰는 공통 템플릿 진입점 (common.page 래퍼)

render_page(title=..., active="recommend", body=본문HTML, extra_css=페이지CSS, extra_js=페이지JS) -> HTML 문자열
active: "index" / "analysis" / "recommend"
"""
from web_build.common import page


def render_page(title: str, active: str, body: str, extra_css: str = "", extra_js: str = "") -> str:
    head = f"<style>\n{extra_css}\n</style>" if extra_css else ""
    scripts = f"<script>\n{extra_js}\n</script>" if extra_js else ""
    return page(title, f"{active}.html", body, extra_head=head, scripts=scripts)
