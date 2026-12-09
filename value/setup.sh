#!/bin/zsh
# 최초 1회: value 전용 가상환경(.venv) 생성 및 패키지 설치
# 기존 자동매매용 venv311 은 건드리지 않습니다.
set -e
BASE_DIR="${0:A:h}"
cd "$BASE_DIR"

PY="$BASE_DIR/../venv311/bin/python"   # 기존 venv 의 파이썬(3.11)으로 새 venv 생성
[[ -x "$PY" ]] || PY="$(command -v python3.11 || command -v python3)"

if [[ ! -d .venv ]]; then
  "$PY" -m venv .venv
fi
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
[[ -f .env ]] || { cp .env.example .env; echo "📝 .env 파일을 만들었습니다. DART_API_KEY 를 채워주세요."; }
mkdir -p data logs
echo "✅ 설치 완료"
