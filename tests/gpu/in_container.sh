#!/usr/bin/env bash
# The on-GPU scenarios on a machine where you may use docker but not sudo. The bench, HotDesk's
# three root processes and the referee run inside ONE privileged container that shares the
# host's process list and cgroups - the way deploy/hotdesk-container.sh runs HotDesk itself.
# "sudo" inside it is a stand-in that just runs the command (tests/gpu/nosudo/sudo).
#
#   export HD=$PWD RUN=<a writable directory> HD_PREFIX=<prefix for test container names>
#   bash tests/gpu/in_container.sh start                 # the bench container, ${HD_PREFIX}bench
#   bash tests/gpu/in_container.sh build                 # the test programs -> $RUN/build, $RUN/prebuilt
#   bash tests/gpu/in_container.sh unit                  # the unit tests, the three that need root included
#   bash tests/gpu/in_container.sh run [scenario ...]    # tests/gpu/run_all.sh in the background: follow $RUN/batch.log
#   bash tests/gpu/in_container.sh exec <command ...>    # anything else inside it (cwd = the repo)
#   bash tests/gpu/in_container.sh stop                  # remove test containers, HotDesk, the bench container, /run/hotdesk
#
# Differences from a run on the host: scenario s11 part G (the README's "way two") starts HotDesk
# inside this container instead of on the bare host, and its systemd part (H) is skipped.
# HD_IMAGE = the test image (also used for the bench container unless HD_BENCH_IMAGE is set),
# HD_DOCKER_BIN = a docker client to use inside if the host's own does not run in that image,
# HD_DOCKER_EXTRA = more `docker run` options for every test container and for the bench container
# (e.g. "--ulimit core=1": a crashed process leaves no crash dump, the system's dump handler is not even called),
# HD_DOCKER_SOCK = the docker to use when it is not the machine's usual one (set DOCKER_HOST for this script to the same).
set -euo pipefail
case "${1:-}" in start|build|unit|run|exec|stop) ;; *) sed -n '2,20p' "$0"; exit 2 ;; esac
HD=${HD:-$(cd "$(dirname "$0")/../.." && pwd)}
RUN=${RUN:?set RUN to a writable directory}
HD_PREFIX=${HD_PREFIX:-hotdesk-test-}
HD_IMAGE=${HD_IMAGE:-rocm/pytorch:rocm7.2.4_ubuntu24.04_py3.12_pytorch_release_2.10.0}
BENCH_IMAGE=${HD_BENCH_IMAGE:-$HD_IMAGE}
BENCH=${HD_PREFIX}bench
PARTS='[-]m hotdesk (up|keeper|viewer|daemon)'
inside() { docker exec -w "$HD" "$BENCH" "$@"; }
ours() { docker ps -a --format '{{.Names}}' | awk -v p="$HD_PREFIX" -v b="$BENCH" 'index($0, p) == 1 && $0 != b'; }

case "${1:-}" in
  start)
    if pgrep -f "$PARTS" >/dev/null; then
      echo "a HotDesk is running on this machine; the scenarios would stop it. Not started." >&2; exit 1
    fi
    mkdir -p "$RUN"
    docker rm -f "$BENCH" >/dev/null 2>&1 || true
    docker_bin=${HD_DOCKER_BIN:-$(readlink -f "$(command -v docker)")}
    strace=(); [ -x /usr/bin/strace ] && strace=(-v /usr/bin/strace:/usr/bin/strace:ro)   # s10 copies it into a test container
    docker run -d --name "$BENCH" --privileged --pid=host --cgroupns=host --network none \
      -v "${HD_DOCKER_SOCK:-/var/run/docker.sock}":/var/run/docker.sock -v "$docker_bin":/usr/local/bin/docker:ro \
      -v "$HD/tests/gpu/nosudo/sudo":/usr/local/sbin/sudo:ro "${strace[@]}" \
      -v /run/hotdesk:/run/hotdesk -v "$HD":"$HD":ro -v "$RUN":"$RUN" \
      -e HD="$HD" -e RUN="$RUN" -e HD_PREFIX="$HD_PREFIX" -e HD_IMAGE="$HD_IMAGE" -e HD_DOCKER_EXTRA="${HD_DOCKER_EXTRA:-}" \
      -e HD_TEST_SYSTEMD=0 -e PYTHONDONTWRITEBYTECODE=1 ${HD_DOCKER_EXTRA:-} \
      "$BENCH_IMAGE" sleep infinity >/dev/null
    inside bash -c 'echo "bench container: $(python3 -V 2>&1), docker client $(docker version --format "{{.Client.Version}}") / server $(docker version --format "{{.Server.Version}}"), sudo = $(command -v sudo), uid $(sudo -n id -u)"
                    for t in pgrep pkill find; do command -v $t >/dev/null || echo "missing in the image: $t"; done'
    ;;
  build)
    docker run --rm --network none --device /dev/kfd --device /dev/dri -v "$HD":/hd:ro -v "$RUN":/out "$HD_IMAGE" bash /hd/tests/progs/build.sh /out/build
    inside bash -c 'mkdir -p "$RUN/prebuilt" && cp "$RUN"/build/co_loader "$RUN"/build/lcg_prebuilt.co "$RUN"/build/rawdoor "$RUN/prebuilt/"'
    ;;
  unit)
    inside bash -c 'for t in jobs policy looks viewfs selfcheck load order start churn view_restart progress quiet beside lend lend_random status set pause view_detach gpupause; do printf "%-12s " $t; python3 tests/unit/test_$t.py 2>&1 | tail -1; done'
    ;;
  run)
    shift
    docker exec -d -w "$HD" "$BENCH" bash -c 'exec bash tests/gpu/run_all.sh "$@" > "$RUN/batch.out" 2>&1' run_all "$@"
    echo "started; follow $RUN/batch.log"
    ;;
  exec)
    shift; inside "$@"
    ;;
  stop)
    # managed containers first (their jobs cannot do without HotDesk), then HotDesk, then the bench container
    ours | xargs -r docker rm -f >/dev/null 2>&1 || true
    if docker inspect "$BENCH" >/dev/null 2>&1; then
      inside bash -c 'for p in daemon viewer "(keeper|up)"; do pkill -TERM -f "[-]m hotdesk $p"; sleep 1; done; pkill -TERM -f "[t]ools/referee.py"; true'
      docker rm -f "$BENCH" >/dev/null
    fi
    # what root left behind: the state directory (docker created it on the host) and the owner of the results
    docker run --rm --network none -v /run/hotdesk:/state -v "$RUN":/results "$BENCH_IMAGE" \
      sh -c 'find /state -mindepth 1 -delete; chown -R "$0" /results' "$(id -u):$(id -g)" || true
    docker run --rm --network none -v /run:/hostrun "$BENCH_IMAGE" rmdir /hostrun/hotdesk || true
    left=$(ours; pgrep -af "$PARTS" || true; ls -d /run/hotdesk 2>/dev/null || true)
    [ -z "$left" ] && echo "stopped, nothing left" || { echo "still there:"; echo "$left"; }
    ;;
esac
