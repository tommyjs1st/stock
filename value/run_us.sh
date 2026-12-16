#!/bin/zsh
# 미국(S&P 1500 + 버핏 보유) 수집 → 추천 → 올웨더 ETF 분기 스냅샷 (run_batch.sh 가 국내 배치 다음에 실행). 추가 인자는 수집 배치에 전달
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
# 올웨더 ETF(ALLW) 보유 내역: 분기가 바뀐 뒤 첫 실행에서만 실제로 받음. 실패해도 미국 배치 결과(RC)와 무관
if [[ -z "$*" ]]; then
  "$BASE_DIR/.venv/bin/python" -m batch.etf_holdings >> logs/cron.log 2>&1 \
    || echo "ETF 보유 내역 수집 실패(나머지와 무관) $(date '+%F %T')" >> logs/cron.log
fi
exit $RC
