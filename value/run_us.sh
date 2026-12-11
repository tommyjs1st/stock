#!/bin/zsh
# 미국(S&P 1500 + 버핏 보유) 수집 → 추천 (run_batch.sh 가 국내 배치 다음에 실행). 추가 인자는 수집 배치에 전달
# 예) ./run_us.sh --tickers AAPL,KO   (테스트)
BASE_DIR="${0:A:h}"
cd "$BASE_DIR"
mkdir -p logs
echo "--start us $(date '+%F %T')--" >> logs/cron.log
"$BASE_DIR/.venv/bin/python" -m batch.collect_us "$@" >> logs/cron.log 2>&1
RC=$?
echo "--end us collect $(date '+%F %T') rc=$RC--" >> logs/cron.log
if [[ $RC -eq 0 ]]; then
  "$BASE_DIR/.venv/bin/python" -m batch.recommend --region us >> logs/cron.log 2>&1
  RC=$?
  echo "--end us recommend $(date '+%F %T') rc=$RC--" >> logs/cron.log
fi
exit $RC
