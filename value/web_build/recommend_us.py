"""미국 추천 화면 (web_private/recommend_us.html, web/recommend_us.php 가 출력). 화면 구성은 web_build/recommend.py 와 같음"""
from pathlib import Path

from common.region import US
from web_build import recommend


def build(out_dir: Path = recommend.WEB_DIR) -> Path:
    return recommend.build(out_dir, region=US)


if __name__ == "__main__":
    print(build())
