"""미국 분석 화면 (web_private/analysis_us.html, web/analysis_us.php 가 출력). 화면 구성은 web_build/analysis.py 와 같음"""
from pathlib import Path

from common.region import US
from web_build import analysis


def build() -> Path:
    return analysis.build(region=US)


if __name__ == "__main__":
    print(build())
