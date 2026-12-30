#!/usr/bin/env bash
# Run HotDesk as ONE container on this machine (no install on the host, removal = `docker stop -t 30 hotdesk && docker rm hotdesk`).
#
#   bash deploy/hotdesk-container.sh                      # start
#   bash deploy/hotdesk-container.sh -- --idle-lend-s 0   # arguments after -- go to the daemon
#   HOTDESK_DOCKER_ARGS="--ulimit core=1" bash deploy/hotdesk-container.sh      # more options for its own container
#   docker exec hotdesk python3 -m hotdesk status         # who is on which card
#   docker stop -t 30 hotdesk && docker rm hotdesk        # stop and remove (stop, not rm -f: it takes its views
#                                                         # out of the running containers and releases held jobs first)
#
# Then start the containers that should share the cards the usual way, with one option changed:
#   docker run --security-opt seccomp=/run/hotdesk/seccomp.json ...     (instead of seccomp=unconfined)
#
# The container needs the host's process list, cgroups and devices (it parks calls of other
# containers, lays a read-only view into their /sys and may hold an idle job): hence
# --privileged --pid=host --cgroupns=host. It needs no network.
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
IMAGE=${HOTDESK_IMAGE:-python:3.12-slim}          # any image with python3 >= 3.9 will do
NAME=${HOTDESK_NAME:-hotdesk}
MORE=${HOTDESK_DOCKER_ARGS:-}                     # more options for `docker run`, e.g. "--ulimit core=1 --label owner=me"
sudo -n mkdir -p /run/hotdesk 2>/dev/null || mkdir -p /run/hotdesk
docker stop -t 30 "$NAME" >/dev/null 2>&1 || true      # an instance that is running cleans up after itself first
docker rm "$NAME" >/dev/null 2>&1 || true
# shellcheck disable=SC2086                         (several words on purpose)
docker run -d --name "$NAME" --restart unless-stopped --privileged --pid=host --cgroupns=host --network none $MORE \
  -v /run/hotdesk:/run/hotdesk -v "$REPO":/opt/hotdesk:ro -w /opt/hotdesk "$IMAGE" \
  python3 -m hotdesk up "$@" >/dev/null
for _ in $(seq 100); do [ -s /run/hotdesk/seccomp.json ] && break; sleep 0.1; done
docker logs "$NAME" 2>&1 | tail -5
