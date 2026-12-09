#!/bin/zsh
# 일단위 배치 (cron 등록용): 수집 → 추천 → 웹 페이지 생성
# 추가 인자는 수집 배치에 전달됩니다. 예) ./run_batch.sh --codes 005930
BASE_DIR="${0:A:h}"
cd "$BASE_DIR"
mkdir -p logs

# 중복 실행 방지: 다른 배치 프로세스가 돌고 있거나 락이 있으면 건너뜀
if pgrep -f "batch\.collect|batch\.recommend|web_build\.build_all" >/dev/null; then
  echo "이미 실행 중(프로세스), 건너뜀 $(date '+%F %T')" >> logs/cron.log; exit 0
fi
LOCK="$BASE_DIR/logs/run_batch.lock"
if ! mkdir "$LOCK" 2>/dev/null; then
  # 6시간 넘은 락은 비정상 종료로 보고 정리
  if [[ -n $(find "$LOCK" -maxdepth 0 -mmin +360 2>/dev/null) ]]; then
    rmdir "$LOCK" 2>/dev/null; mkdir "$LOCK" 2>/dev/null || { echo "락 정리 실패, 건너뜀" >> logs/cron.log; exit 0; }
  else
    echo "이미 실행 중(락), 건너뜀 $(date '+%F %T')" >> logs/cron.log; exit 0
  fi
fi
trap 'rmdir "$LOCK" 2>/dev/null' EXIT

echo "--start $(date '+%F %T')--" >> logs/cron.log
"$BASE_DIR/.venv/bin/python" -m batch.collect "$@" >> logs/cron.log 2>&1
RC=$?
echo "--end $(date '+%F %T') rc=$RC--" >> logs/cron.log

# 수집이 성공하면 추천 배치 이어서 실행
if [[ $RC -eq 0 && -x "$BASE_DIR/run_recommend.sh" ]]; then
  "$BASE_DIR/run_recommend.sh"
  RC=$?
fi

# 웹 페이지는 수집·추천 결과와 상관없이 현재 DB 기준으로 다시 생성
"$BASE_DIR/run_web_build.sh"
WEB_RC=$?
[[ $RC -eq 0 ]] && RC=$WEB_RC
exit $RC
