#!/bin/zsh
# 관심종목 추천 결과 뷰어 (어느 폴더에서 실행해도 동작)
BASE_DIR="${0:A:h}"
#exec "$BASE_DIR/venv311/bin/python" "$BASE_DIR/analyze/view_trading_list.py" "$@"
exec "$BASE_DIR/venv311/bin/python" "$BASE_DIR/analyze/stock_dashboard.py" "$@"
