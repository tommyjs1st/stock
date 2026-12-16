"""정적 웹 페이지 전체 생성 (수집 → 추천 배치 다음에 실행)

  .venv/bin/python -m web_build.build_all

생성 위치
- value/web_private/*.html : 실제 화면 (웹에서 직접 열 수 없음)
- value/web/*.php, assets/ : 워드프레스 로그인 확인 후 web_private 의 HTML 을 보여주는 공개 파일
  (워드프레스: ~/wordpress/value -> value/web 심볼릭링크)
화면 모듈은 build() -> Path 를 제공합니다(out_dir 인자를 받으면 web_private 를 넘김). recommend 모듈은 추천 화면 담당.
"""
import importlib
import inspect
import logging
import shutil
import sys
from pathlib import Path

from web_build.common import PRIVATE_DIR, WEB_DIR

PAGES = ["web_build.index", "web_build.analysis", "web_build.recommend",
         "web_build.analysis_us", "web_build.recommend_us",  # 미국(S&P 1500) 화면
         "web_build.buffett",  # 버핏 보유 종목(버크셔 13F)
         "web_build.allweather", "web_build.bridgewater"]  # 올웨더 ETF(ALLW) 보유 내역, 브리지워터 13F

log = logging.getLogger("value.web")


def copy_assets() -> None:
    src = Path(__file__).resolve().parent / "assets"
    dst = WEB_DIR / "assets"
    dst.mkdir(parents=True, exist_ok=True)
    for f in src.iterdir():
        if f.is_file():
            shutil.copyfile(f, dst / f.name)
            (dst / f.name).chmod(0o644)


def install_php() -> None:
    """로그인 확인용 PHP 를 공개 폴더에 복사하고, 예전 공개 HTML 은 비공개 폴더로 옮김"""
    src = Path(__file__).resolve().parent / "php"
    for f in src.glob("*.php"):
        shutil.copyfile(f, WEB_DIR / f.name)
        (WEB_DIR / f.name).chmod(0o644)
    PRIVATE_DIR.mkdir(parents=True, exist_ok=True)
    for old in WEB_DIR.glob("*.html"):  # 로그인 없이 열리던 예전 파일
        old.replace(PRIVATE_DIR / old.name)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    WEB_DIR.mkdir(parents=True, exist_ok=True)
    WEB_DIR.chmod(0o755)
    copy_assets()
    install_php()
    PRIVATE_DIR.chmod(0o755)
    failed = 0
    for name in PAGES:
        try:
            module = importlib.import_module(name)
        except ModuleNotFoundError as e:
            if e.name == name:
                log.warning(f"{name} 모듈이 아직 없어 건너뜁니다.")
                continue
            raise
        try:
            params = inspect.signature(module.build).parameters
            path = module.build(out_dir=PRIVATE_DIR) if "out_dir" in params else module.build()
            log.info(f"생성: {path}")
        except Exception:
            failed += 1
            log.exception(f"{name} 생성 실패")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
