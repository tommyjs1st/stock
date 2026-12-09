#!/bin/zsh
# 웹 화면 실행: 브라우저에서 http://localhost:8601 접속
BASE_DIR="${0:A:h}"
cd "$BASE_DIR"
exec "$BASE_DIR/.venv/bin/streamlit" run app.py --server.port 8601 --server.headless true "$@"
