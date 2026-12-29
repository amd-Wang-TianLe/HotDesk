#!/usr/bin/env bash
# A command of several multi-process tests, one after another. Between two tests its cards are free for a moment,
# and a job that waits at its start takes them. With holders the command keeps its cards: the first test queues
# for the cards as usual; once it is on them one holder per card is started (tools/ticket/hd_sleep.py); the other
# tests follow on the same cards without waiting; the holders are stopped at the end.
#
#   hold_block.sh --label <label> <kind> <cards> <iters> <tests> <pause between tests, s> <start the holders after s | none>
# The tests are labelled <label>.t<n> (their workers <label>.t<n>.w<i>), the holders <label>.h<i>.
set -u
[ "${1:-}" = "--label" ] || { echo "usage: hold_block.sh --label L kind cards iters tests gap after|none" >&2; exit 2; }
label=$2; kind=$3; cards=$4; iters=$5; tests=$6; gap=$7; after=$8
here=$(cd "$(dirname "$0")" && pwd)
dir=$(mktemp -d /tmp/hold_block.XXXXXX)
H=""
trap 'kill $H 2>/dev/null; wait $H 2>/dev/null; rm -rf "$dir"' EXIT
python3 "$here/launcher.py" --label "$label.t1" --kind "$kind" --cards "$cards" --iters "$iters" > "$dir/out.1" &
first=$!
if [ "$after" != none ]; then
  sleep "$after"                           # the first test is on its cards now
  i=0
  for c in ${cards//,/ }; do
    python3 "$here/../../tools/ticket/hd_sleep.py" "$c" "$dir" --label "$label.h$i" &
    H="$H $!"
    i=$((i + 1))
  done
fi
wait "$first"; rc=$?
cat "$dir/out.1"
n=2
while [ "$n" -le "$tests" ]; do
  sleep "$gap"
  python3 "$here/launcher.py" --label "$label.t$n" --kind "$kind" --cards "$cards" --iters "$iters" || rc=1
  n=$((n + 1))
done
exit $rc
