#!/bin/zsh
# 버핏식 추천 배치 (수집 배치 run_batch.sh 다음에 실행). 추가 인자는 그대로 전달됩니다. 예) ./run_recommend.sh --dry-run
BASE_DIR="${0:A:h}"
cd "$BASE_DIR"
mkdir -p logs
echo "--start recommend $(date '+%F %T')--" >> logs/cron.log
"$BASE_DIR/.venv/bin/python" -m batch.recommend "$@" >> logs/cron.log 2>&1
RC=$?
echo "--end recommend $(date '+%F %T') rc=$RC--" >> logs/cron.log
exit $RC
