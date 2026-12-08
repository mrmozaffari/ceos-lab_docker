#!/bin/sh
# Boot one qcow2 VM with three Docker networks (mgmt, wan, lan) to see how the VM numbers its NICs.
#
#   ./qemu-test.sh build                              build the qemu-node image
#   ./qemu-test.sh start <file.qcow2> [vcpu] [ram_mb] [user-data]
#   ./qemu-test.sh logs                               follow the container log
#   ./qemu-test.sh console                            VM serial console (Ctrl+] to leave)
#   ./qemu-test.sh sniff <eth0|eth1|eth2>             show frames on one Docker interface
#   ./qemu-test.sh monitor                            QEMU monitor (try: info pci, info network)
#   ./qemu-test.sh clean                              remove container, networks and disk overlay
#
# Docker numbers ethN by network NAME in alphabetical order, so the networks are named
# qemu-test-1-mgmt, qemu-test-2-wan, qemu-test-3-lan: eth0 = mgmt, eth1 = wan, eth2 = lan (VM NIC 0, 1, 2).
set -e
DIR=$(cd "$(dirname "$0")" && pwd)
NAME=qemu-test
IMAGE=qemu-node

case "$1" in
build)
  docker build -t "$IMAGE" "$DIR" ;;
start)
  IMG="$2"; VCPU="${3:-4}"; RAM="${4:-8192}"; UD="$5"
  [ -f "$IMG" ] || { echo "usage: $0 start <file.qcow2> [vcpu] [ram_mb] [user-data]"; exit 1; }
  for n in 1-mgmt 2-wan 3-lan; do
    docker network inspect $NAME-$n >/dev/null 2>&1 || docker network create $NAME-$n >/dev/null
  done
  docker rm -f "$NAME" 2>/dev/null || true
  ARGS="-e VCPU=$VCPU -e RAM=$RAM -e MACHINE=${MACHINE:-pc}"
  if [ -n "$UD" ]; then
    ARGS="$ARGS -e USER_DATA=/seed/user-data -v $(readlink -f "$UD"):/seed/user-data:ro"
  fi
  # shellcheck disable=SC2086
  docker create --name "$NAME" --hostname "$NAME" --network $NAME-1-mgmt \
    --device /dev/kvm --device /dev/net/tun --cap-add NET_ADMIN \
    -v "$(readlink -f "$IMG")":/images/base.qcow2:ro -v $NAME-data:/data $ARGS $IMAGE >/dev/null
  docker network connect $NAME-2-wan "$NAME"
  docker network connect $NAME-3-lan "$NAME"
  docker start "$NAME" >/dev/null
  echo "started $NAME. Next: $0 logs   and   $0 console" ;;
logs)
  docker logs -f "$NAME" ;;
console)
  docker exec -it "$NAME" socat -,raw,echo=0,escape=0x1d tcp:127.0.0.1:5000 ;;
monitor)
  docker exec -it "$NAME" socat - unix-connect:/tmp/qemu-monitor.sock ;;
sniff)
  docker exec "$NAME" tcpdump -ni "${2:-eth0}" -c 10 ;;
clean)
  docker rm -f "$NAME" 2>/dev/null || true
  for n in 1-mgmt 2-wan 3-lan mgmt wan lan; do docker network rm $NAME-$n 2>/dev/null || true; done
  docker volume rm $NAME-data 2>/dev/null || true ;;
*)
  sed -n '2,12p' "$0"; exit 1 ;;
esac
