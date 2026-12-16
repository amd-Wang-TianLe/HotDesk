#!/usr/bin/env bash
# Run on-GPU scenarios one after another on the test machine (host: python3, docker, sudo).
#   bash tests/gpu/run_all.sh                 # all scenarios
#   bash tests/gpu/run_all.sh s04_cards s05_queries
# Logs go to $RUN/<scenario>.log, results to $RUN/results/<scenario>/result.json.
set -u
HD=${HD:-$(cd "$(dirname "$0")/../.." && pwd)}; RUN=${RUN:-$(cd "$HD/../.." && pwd)/run}
export HD RUN
cd "$HD" || exit 9
[ $# -gt 0 ] || set -- $(ls tests/gpu/s[0-9]*.py | xargs -n1 basename | sed 's/\.py$//')
rm -f "$RUN/batch.done"
fail=0
for s in "$@"; do
  python3 "tests/gpu/$s.py" > "$RUN/$s.log" 2>&1
  rc=$?
  tail -1 "$RUN/$s.log" | grep -q . || true
  echo "$(date +%H:%M:%S) $s rc=$rc $(grep -E '^===== .*(PASS|FAIL)' "$RUN/$s.log" | tail -1)" | tee -a "$RUN/batch.log"
  [ $rc -eq 0 ] || fail=1
done
echo "fail=$fail" > "$RUN/batch.done"
