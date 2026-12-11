#!/bin/zsh
# 정적 웹 페이지 생성 (value/web). 워드프레스에서 ~/wordpress/value 심볼릭링크로 봅니다.
BASE_DIR="${0:A:h}"
cd "$BASE_DIR"
mkdir -p logs
echo "--start web_build $(date '+%F %T')--" >> logs/cron.log
"$BASE_DIR/.venv/bin/python" -m web_build.build_all "$@" >> logs/cron.log 2>&1
RC=$?
echo "--end web_build $(date '+%F %T') rc=$RC--" >> logs/cron.log
exit $RC
