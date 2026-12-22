#!/usr/bin/env bash
# What tools/ticket/hd_ticket.sh does around the command it runs - tried WITHOUT any card (the sleepers skip the
# GPU with HD_SLEEP_NOGPU=1, or a stand-in "python3" plays a sleeper that never gets its card): the command's
# environment, working directory, standard input, signal settings and exit code; signals to the ticket while it
# queues and while the command runs; the time limit of the wait; the marks it leaves. About 25 seconds.
#
#   bash tests/unit/test_ticket.sh [directory with hd_ticket.sh and hd_sleep.py, default: tools/ticket]
#
# Prints PASS / FAIL lines and a note with measured times; leaves nothing behind. Queueing itself needs cards and
# a HotDesk: see docs/agents.md ("a queue ticket").
set -u
T=$(cd "${1:-$(dirname "$0")/../../tools/ticket}" && pwd)
tk="$T/hd_ticket.sh"
W=$(mktemp -d "$T/try.XXXXXX") || exit 1
cd "$W" || exit 1
export HD_SLEEP_NOGPU=1
ok() { echo "PASS $*"; }
bad() { echo "FAIL $*"; }
# sleepers (and stand-ins) alive now. Anchored at the start of the command line: a shell whose command line merely
# mentions hd_sleep - the ssh command that runs this try, for one - must not be counted (it was, once).
nsl() { pgrep -u "$(id -u)" -f '^(python3 [^ ]*hd_sleep1?\.py|hd_sleep_standin) ' | wc -l; }
secs() { awk "BEGIN{printf \"%.1f\", $2 - $1}"; }
until_file() { for _ in $(seq 80); do [ -s "$1" ] && return 0; sleep 0.1; done; return 1; }
[ "$(nsl)" = 0 ] || { echo "FAIL: sleepers of an earlier try are still there: $(pgrep -u "$(id -u)" -af '[h]d_sleep')"; exit 1; }
dirs0=$(ls -d /tmp/hd_ticket.* 2>/dev/null | wc -l)
had1=no; [ -e "$T/hd_sleep1.py" ] && had1=yes        # (a one-card ticket makes this copy: taken away again at the end)

bash -n "$tk" && ok "1 the script parses" || bad "1 syntax"

out=$(bash "$tk" 2 -- bash -c 'echo run; exit 7' 2>err.2); rc=$?; sleep 0.3
if [ "$out" = run ] && [ "$rc" = 7 ] && [ "$(nsl)" = 0 ] && grep -q '^hd_ticket: 2 cards after' err.2; then
  ok "2 the command runs, its exit code (7) is the script's, the sleepers are gone afterwards; stderr: $(cat err.2)"
else bad "2 out=$out rc=$rc sleepers=$(nsl) stderr=$(cat err.2)"; fi

mkdir -p sub
out=$(cd sub && echo hello | FOO=bar bash "$tk" 1 -- bash -c 'echo "$FOO|$(basename "$PWD")|$(cat)"' 2>/dev/null)
[ "$out" = "bar|sub|hello" ] && ok "3 environment, working directory and standard input reach the command ($out)" || bad "3 got: $out"

bash "$tk" 1 -- bash -c 'exit 0' <&- 2>err.4; rc=$?
[ "$rc" = 0 ] && ok "4 it also runs with its standard input closed" || bad "4 rc=$rc $(cat err.4)"

a=$(bash -c 'grep SigIgn /proc/self/status'); b=$(bash "$tk" 1 -- grep SigIgn /proc/self/status 2>/dev/null)
[ -n "$a" ] && [ "$a" = "$b" ] && ok "5a the command ignores the same signals as without the ticket ($(echo $a))" || bad "5a direct: $a / under the ticket: $b"
a=$(bash -c 'grep SigIgn /proc/self/status & wait'); b=$(bash -c 'bash "$0" 1 -- grep SigIgn /proc/self/status 2>/dev/null & wait' "$tk")
[ -n "$a" ] && [ "$a" = "$b" ] && ok "5b ... also when the ticket itself is started in the background of a script ($(echo $a))" || bad "5b direct: $a / under the ticket: $b"

cat > job6.sh <<'J'
trap 'echo term >> terms6; kill $s; sleep 1; exit 5' TERM
sleep 60 & s=$!
echo started > started6
wait
J
bash "$tk" 2 -- bash job6.sh 2>/dev/null & tp=$!
until_file started6; kill -TERM "$tp"; t1=$(date +%s.%N); wait "$tp"; rc=$?; t2=$(date +%s.%N)
for _ in $(seq 30); do [ "$(nsl)" = 0 ] && break; sleep 0.1; done; t3=$(date +%s.%N)
if [ "$rc" = 5 ] && [ "$(wc -l < terms6)" = 1 ] && [ "$(nsl)" = 0 ]; then
  ok "6 TERM to the ticket: the command got TERM once, the ticket waited for it and ended with its code (5) $(secs "$t1" "$t2") s later (the command takes 1 s to clean up); sleepers gone $(secs "$t2" "$t3") s after that"
else bad "6 rc=$rc terms=$(cat terms6 2>/dev/null | wc -l) sleepers=$(nsl)"; fi

mkdir -p fake; printf '#!/bin/bash\nexec -a hd_sleep_standin sleep 300\n' > fake/python3; chmod +x fake/python3
PATH="$W/fake:$PATH" bash "$tk" 2 -- bash -c 'echo x > ran7' 2>/dev/null & tp=$!
sleep 1.5; n1=$(nsl); kill -TERM "$tp"; t1=$(date +%s.%N); wait "$tp"; rc=$?; t2=$(date +%s.%N); sleep 0.2
[ "$rc" = 143 ] && [ "$n1" = 2 ] && [ "$(nsl)" = 0 ] && [ ! -e ran7 ] && ok "7 TERM while it still waits for cards: ends with 143 after $(secs "$t1" "$t2") s, sleepers gone, the command never started" || bad "7 rc=$rc waiting sleepers=$n1 left=$(nsl)"

t1=$(date +%s); HD_TICKET_WAIT_S=3 PATH="$W/fake:$PATH" bash "$tk" 2 -- bash -c 'echo x > ran8' 2>err.8; rc=$?; t2=$(date +%s); sleep 0.2
[ "$rc" = 4 ] && [ $((t2 - t1)) -ge 3 ] && [ $((t2 - t1)) -le 5 ] && [ "$(nsl)" = 0 ] && [ ! -e ran8 ] && ok "8 HD_TICKET_WAIT_S=3: gives up with 4 after $((t2 - t1)) s, sleepers gone, the command never started; stderr: $(cat err.8)" || bad "8 rc=$rc after $((t2 - t1)) s, sleepers=$(nsl)"

printf '#!/bin/bash\nexit 1\n' > fake/python3
PATH="$W/fake:$PATH" bash "$tk" 2 -- bash -c 'echo x > ran9' 2>err.9; rc=$?
[ "$rc" = 3 ] && [ ! -e ran9 ] && ok "9 a sleeper that ends before it has its card: 3, the command never started; stderr: $(head -1 err.9)" || bad "9 rc=$rc"

bash "$tk" 2 -- bash -c 'echo $$ > started10; exec sleep 20' 2>/dev/null & tp=$!
until_file started10; kill -KILL "$tp"; t1=$(date +%s.%N); wait "$tp" 2>/dev/null
for _ in $(seq 40); do [ "$(nsl)" = 0 ] && break; sleep 0.1; done; t2=$(date +%s.%N)
cp=$(cat started10); alive=no; kill -0 "$cp" 2>/dev/null && alive=yes; kill "$cp" 2>/dev/null
[ "$(nsl)" = 0 ] && ok "10 kill -9 of the ticket: sleepers gone by themselves $(secs "$t1" "$t2") s later; the command went on running: $alive (nobody stops it - as the usage says)" || bad "10 sleepers=$(nsl)"

cat > job11.sh <<'J'
trap 'echo term >> terms11' TERM
echo started > started11
for _ in $(seq 100); do sleep 0.1; [ -e terms11 ] && break; done
sleep 0.5; exit 9
J
t1=$(date +%s.%N); timeout 3 bash "$tk" 2 -- bash job11.sh 2>/dev/null; rc=$?; t2=$(date +%s.%N)
for _ in $(seq 30); do [ "$(nsl)" = 0 ] && break; sleep 0.1; done
echo "NOTE 11 an outer 'timeout 3' around the ticket (it signals the whole process group): timeout's code $rc after $(secs "$t1" "$t2") s, the command's TERM handler ran $(cat terms11 2>/dev/null | wc -l) time(s), sleepers left: $(nsl)"

cat > job12.sh <<'J'
trap 'echo int >> ints12; kill $s; exit 6' INT
sleep 30 & s=$!
echo started > started12
wait; kill $s 2>/dev/null
J
( trap : INT QUIT; exec bash "$tk" 1 -- bash job12.sh ) 2>/dev/null & tp=$!
until_file started12; kill -INT "$tp"; wait "$tp"; rc=$?
[ "$rc" = 6 ] && [ "$(cat ints12 2>/dev/null | wc -l)" = 1 ] && ok "12 INT to the ticket reaches the command (its handler ran once, code 6)" || bad "12 rc=$rc ints=$(cat ints12 2>/dev/null | wc -l)"

HD_TICKET_READY="$W/ready13" bash "$tk" 1 -- bash -c 'cat "$0"' "$W/ready13" > seen13 2>/dev/null
[ -s seen13 ] && [ "$(cat seen13)" -ge "$(( $(date +%s) - 5 ))" ] && ok "13 HD_TICKET_READY is written before the command starts (the command read it: $(cat seen13))" || bad "13 $(cat seen13 2>/dev/null)"

HD_TICKET_LABEL=lane4 bash "$tk" 2 -- bash -c 'pgrep -u "$(id -u)" -af "[h]d_sleep.py" | grep -c -- "--label lane4.s[01]"' > seen14 2>/dev/null
[ "$(cat seen14)" = 2 ] && ok "14 HD_TICKET_LABEL puts --label <name>.s<i> on the sleepers' command lines" || bad "14 $(cat seen14)"

bash "$tk" 1 -- bash -c 'pgrep -u "$(id -u)" -af "[h]d_sleep" | grep -c "hd_sleep1.py [0] "' > seen14b 2>/dev/null
[ "$(cat seen14b)" = 1 ] && cmp -s "$T/hd_sleep.py" "$T/hd_sleep1.py" && ok "14b a ticket for one card runs its sleeper under the name hd_sleep1.py (a copy made next to hd_sleep.py)" || bad "14b $(cat seen14b)"

codes=""
bash "$tk" 2>/dev/null; codes="$codes $?"
bash "$tk" 0 -- true 2>/dev/null; codes="$codes $?"
bash "$tk" x -- true 2>/dev/null; codes="$codes $?"
bash "$tk" 2 2>/dev/null; codes="$codes $?"
HD_TICKET_WAIT_S=abc bash "$tk" 1 -- true 2>/dev/null; codes="$codes $?"
bash "$tk" 1 -- no_such_command_hd 2>/dev/null; codes="$codes $?"
[ "$codes" = " 2 2 2 2 2 127" ] && ok "15 wrong calls end with 2 (no N, N=0, N=x, no command, a wrong HD_TICKET_WAIT_S); a command that does not exist gives 127" || bad "15 codes:$codes"

sleep 0.3
[ "$(nsl)" = 0 ] && [ "$(ls -d /tmp/hd_ticket.* 2>/dev/null | wc -l)" = "$dirs0" ] && ok "16 nothing left behind: no sleeper, no /tmp/hd_ticket.* directory" || bad "16 sleepers=$(nsl) dirs=$(ls -d /tmp/hd_ticket.* 2>/dev/null | wc -l) (before: $dirs0)"
[ "$had1" = no ] && rm -f "$T/hd_sleep1.py"
cd "$T" && rm -rf "$W"
