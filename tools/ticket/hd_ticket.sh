#!/usr/bin/env bash
# Queue for N cards first, start your program afterwards - so that the program's own start-up time limit does
# not run while it waits for cards, and so that it keeps the same cards from its first step to its last.
#
#   bash hd_ticket.sh N [--] command ...
#
# N small "sleeper" processes are started, one per card. They wait at their GPU runtime start, holding nothing,
# until N cards are free; then each takes its card and stays. Now the command is run. It belongs to the same job,
# so these cards are its cards: its device numbers 0 .. N-1 are the sleepers' cards, and nothing waits again -
# also not between two steps of the command that would otherwise leave the cards free for a moment. When the
# command ends the sleepers are stopped and the cards are free.
#
# What the command gets: the environment, the working directory and the standard input, output and error of this
# script, and the same signal settings; it is a child of this script, and the sleepers are not its children.
# What comes back: the command's exit code is the exit code of this script. Codes of the script itself:
# 2 wrong call, 3 a sleeper ended before it had its card, 4 no cards within HD_TICKET_WAIT_S.
#
# Stopping it: TERM, INT, HUP and QUIT sent to this script are passed on to the command; the script goes on
# waiting for the command and ends with the command's exit code (the sleepers stay that long: the command is
# still on the cards). While it still waits for cards these signals end it at once (143, 130, 129, 131) and the
# sleepers with it. If the script is killed outright (KILL) the sleepers go by themselves within a second, but
# nobody stops the command: give the command its own time limit inside,
#     hd_ticket.sh 4 -- timeout -k 20 4500 bash job.sh           (the limit starts when the cards are there)
# and stop a ticket with TERM.
#
# Settings (environment):
#   HD_TICKET_WAIT_S=<seconds>   give up (exit 4) when the cards have not come within this time
#                                (default: wait as long as it takes).
#   HD_TICKET_READY=<file>       this file is written (the time, seconds since the epoch) at the moment all N
#                                cards are taken, just before the command starts. The line
#                                "hd_ticket: N cards after S s" goes to standard error at the same moment.
#   HD_TICKET_LABEL=<name>       the sleepers get "--label <name>.s<i>" on their command line (for tools that
#                                tell the processes of a job by such a label; HotDesk does not need it).
#
# hd_sleep.py (next to this file; it needs PyTorch) must be reachable under the SAME path in every container of
# a machine: HotDesk knows a program by its command line, and a program it has seen using cards somewhere on the
# machine is kept waiting for its cards without a limit - one it has never seen waits a minute at most.
# The command must use the device numbers 0 .. N-1 only (no HIP_VISIBLE_DEVICES / CUDA_VISIBLE_DEVICES that pick
# other numbers): any other number is another card, which the job would wait for with its N cards in hand.
# The ticket is meant for commands of two or more cards. A one-card command needs none - unless its process forks
# a child that touches the GPU too: two processes of the same program are taken for two cards (use N = 1 then).
set -u
usage() { echo "usage: hd_ticket.sh N [--] command ...      (N = how many cards, 1 or more)" >&2; exit 2; }
n=${1:-}; [ $# -ge 1 ] && shift
[ "${1:-}" = "--" ] && shift
case "$n" in ''|*[!0-9]*|0*) usage ;; esac
[ $# -ge 1 ] || usage
cap=${HD_TICKET_WAIT_S:-}
case "$cap" in *[!0-9]*) echo "hd_ticket: HD_TICKET_WAIT_S must be a number of seconds" >&2; exit 2 ;; esac
here=$(cd "$(dirname "$0")" && pwd)
dir=$(mktemp -d /tmp/hd_ticket.XXXXXX) || exit 2
pids=""; cmd=""; got=""
trap 'kill -KILL $pids 2>/dev/null; wait $pids 2>/dev/null; rm -rf "$dir"' EXIT
pass_on() {                                  # a signal for us: to the command when it runs, else we end
  got=$1
  if [ -n "$cmd" ]; then kill "-$1" "$cmd" 2>/dev/null; else exit "$2"; fi
}
trap 'pass_on TERM 143' TERM
trap 'pass_on INT 130' INT
trap 'pass_on HUP 129' HUP
trap 'pass_on QUIT 131' QUIT
sleeper="$here/hd_sleep.py"
if [ "$n" = 1 ]; then
  # One card: the sleeper runs under a name of its own (a copy next to it). HotDesk takes a lone process for a
  # launcher whose workers are still to come and expects as many cards as that program used the last time -
  # after a ticket for four cards that would be four, and the one-card ticket would wait for four free cards.
  if [ ! -e "$here/hd_sleep1.py" ]; then
    cp "$here/hd_sleep.py" "$here/.hd_sleep1.$$" 2>/dev/null && mv -f "$here/.hd_sleep1.$$" "$here/hd_sleep1.py" 2>/dev/null
  fi
  [ -e "$here/hd_sleep1.py" ] && sleeper="$here/hd_sleep1.py"
fi
i=0
while [ "$i" -lt "$n" ]; do
  python3 "$sleeper" "$i" "$dir" ${HD_TICKET_LABEL:+--label "$HD_TICKET_LABEL.s$i"} < /dev/null &
  pids="$pids $!"
  i=$((i + 1))
done
t0=$(date +%s)
while :; do
  on=0
  for f in "$dir"/on.*; do [ -e "$f" ] && on=$((on + 1)); done
  [ "$on" -ge "$n" ] && break
  for p in $pids; do
    kill -0 "$p" 2>/dev/null && continue
    echo "hd_ticket: a sleeper ended before it had its card" >&2
    cat "$dir"/err.* >&2 2>/dev/null
    exit 3
  done
  if [ -n "$cap" ] && [ $(( $(date +%s) - t0 )) -ge "$cap" ]; then
    echo "hd_ticket: no $n cards within $cap s - giving up" >&2
    exit 4
  fi
  sleep 0.5
done
rm -rf "$dir"                                # (not needed any more - and a kill -9 from here on leaves nothing behind)
echo "hd_ticket: $n cards after $(( $(date +%s) - t0 )) s" >&2
[ -n "${HD_TICKET_READY:-}" ] && date +%s > "$HD_TICKET_READY"
# The command runs in the background of this script so that the signals above can be passed on while it runs. A
# shell gives a background command no standard input and makes it ignore INT and QUIT: both are put back here
# ("trap :" is dropped by exec, which leaves the signal as this script was started with it).
if { : <&0; } 2>/dev/null; then
  ( trap : INT QUIT; exec "$@" ) <&0 &
else
  ( trap : INT QUIT; exec "$@" ) < /dev/null &
fi
cmd=$!
while :; do
  got=""
  wait "$cmd"; rc=$?
  [ -z "$got" ] && break                     # the command has ended: this is its exit code
  kill -0 "$cmd" 2>/dev/null && continue     # a signal for us ended the wait and the command still runs
  wait "$cmd" 2>/dev/null; r=$?              # ... and the command ended meanwhile: fetch its exit code
  [ "$r" -ne 127 ] && rc=$r                  # (127: it was fetched above already)
  break
done
exit "$rc"
