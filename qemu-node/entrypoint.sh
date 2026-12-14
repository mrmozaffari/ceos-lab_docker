#!/bin/sh
# qemu-node: boots one qcow2 VM and cross-connects every VM NIC to a Docker interface.
#
# Environment:
#   BASE_IMAGE   read-only base qcow2 inside the container (default /images/base.qcow2)
#   NIC_SLOTS    "slot=ethN ..." e.g. "0=eth0 1=eth1 4=eth2". VM NIC <slot> is wired to container ethN.
#                Slots that are not listed get an unconnected NIC, so the VM always sees the same NIC numbers.
#                Without NIC_SLOTS every ethN is used in order (stand-alone tests).
#   VCPU         vCPUs (default 4)
#   RAM          memory in MB (default 4096)
#   DISK_GB      grow the overlay disk to this size in GB (optional)
#   MACHINE      pc (default, i440fx) or q35. ECOS needs pc.
#                A slot can also be "user": that NIC is NAT-ed by QEMU itself (built-in DHCP server, gateway
#                and DNS, internet through the container). It needs no Docker network and no external DHCP.
#   SLIRP_NET    subnet of a "user" NIC (default 10.0.2.0/24; the VM gets .15, gateway .2, DNS .3)
#   HOSTFWD      TCP ports of the container forwarded into the VM through a "user" NIC
#                (default "tcp::443-:443 tcp::22-:22")
#   NIC_MODEL    virtio-net-pci (default), e1000, vmxnet3
#   DISK_BUS     virtio (default), ide, sata
#   USER_DATA    optional file that is put on a cdrom ISO (first boot file)
#   SEED_NAME    file name inside that ISO (default spcustom.yml, vSRX uses juniper.conf)
#   SEED_ONCE    1 = attach the ISO only when the overlay disk is new, so a saved config is not replaced
#   EXTRA_ARGS   extra qemu arguments
#   VNC          0 turns the VNC screen off (default: on, a unix socket /tmp/vnc.sock inside the container)
# State lives in /data: the overlay disk (the base image is never changed).
# Serial console: tcp port 5000 inside the container. QEMU monitor: /tmp/qemu-monitor.sock
# Screen (VGA): VNC on the unix socket /tmp/vnc.sock, for images that only show their login on the display.
set -e

BASE_IMAGE="${BASE_IMAGE:-/images/base.qcow2}"
VCPU="${VCPU:-4}"
RAM="${RAM:-4096}"
NIC_MODEL="${NIC_MODEL:-virtio-net-pci}"
DISK_BUS="${DISK_BUS:-virtio}"
MACHINE="${MACHINE:-pc}"
DATA=/data
MONITOR=/tmp/qemu-monitor.sock
VNC_SOCK=/tmp/vnc.sock
mkdir -p "$DATA"

log() { echo "[qemu-node] $*"; }

if [ -z "$SKIP_DEVICE_CHECK" ]; then
  [ -c /dev/kvm ] || { log "ERROR: /dev/kvm is missing (nested virtualization must be on, run with --device /dev/kvm)"; exit 1; }
  [ -c /dev/net/tun ] || { log "ERROR: /dev/net/tun is missing, run with --device /dev/net/tun"; exit 1; }
fi
[ -f "$BASE_IMAGE" ] || { log "ERROR: base image $BASE_IMAGE not found"; exit 1; }

# 1. Overlay disk
OVERLAY="$DATA/disk.qcow2"
NEW_DISK=0
[ -f "$OVERLAY" ] || NEW_DISK=1
if [ ! -f "$OVERLAY" ]; then
  log "creating overlay disk on top of $BASE_IMAGE"
  qemu-img create -f qcow2 -F qcow2 -b "$BASE_IMAGE" "$OVERLAY" >/dev/null
  if [ -n "$DISK_GB" ]; then qemu-img resize "$OVERLAY" "${DISK_GB}G" >/dev/null; fi
else
  log "reusing existing overlay disk $OVERLAY"
fi

# 2. Optional first boot ISO (the ECV reads /mnt/cdrom/spcustom.yml on its first boot)
SEED_ARGS=""
if [ -n "$USER_DATA" ] && { [ "${SEED_ONCE:-0}" != "1" ] || [ "$NEW_DISK" = "1" ]; }; then
  [ -f "$USER_DATA" ] || { log "ERROR: USER_DATA $USER_DATA not found"; exit 1; }
  SEEDDIR=$(mktemp -d)
  cp "$USER_DATA" "$SEEDDIR/${SEED_NAME:-spcustom.yml}"
  genisoimage -quiet -l -R -o "$DATA/seed.iso" "$SEEDDIR/${SEED_NAME:-spcustom.yml}"
  SEED_ARGS="-drive file=$DATA/seed.iso,if=ide,media=cdrom,format=raw"
  log "first boot ISO built from $USER_DATA"
fi

# 3. NIC slots
MAXSLOT=-1
if [ -n "$NIC_SLOTS" ]; then
  for kv in $NIC_SLOTS; do
    s=${kv%%=*}
    eval "SLOT_$s=\${kv#*=}"
    if [ "$s" -gt "$MAXSLOT" ]; then MAXSLOT=$s; fi
  done
else
  n=0
  for IF in $(ls /sys/class/net | grep '^eth' | sort -V); do
    eval "SLOT_$n=$IF"
    n=$((n+1))
  done
  MAXSLOT=$((n-1))
fi

# One tap per slot. A connected slot is cross-connected to its Docker interface with tc mirred, so
# every frame (tags, LLDP, BPDU) passes untouched. The VM NIC takes the MAC of the Docker interface,
# which is what a macvlan management network needs.
NETARGS=""
slot=0
while [ "$slot" -le "$MAXSLOT" ]; do
  eval "IF=\${SLOT_$slot:-}"
  TAP="tap$slot"
  if [ "$IF" != "user" ]; then
    ip tuntap add dev "$TAP" mode tap
    ip link set "$TAP" up
  fi
  if [ "$IF" = "user" ]; then
    H=$(echo "$(hostname)-$slot" | md5sum | cut -c1-8)
    MAC="52:54:$(echo "$H" | cut -c1-2):$(echo "$H" | cut -c3-4):$(echo "$H" | cut -c5-6):$(echo "$H" | cut -c7-8)"
    FWD=""
    for f in ${HOSTFWD:-tcp::443-:443 tcp::22-:22}; do FWD="$FWD,hostfwd=$f"; done
    NETARGS="$NETARGS -netdev user,id=n$slot,net=${SLIRP_NET:-10.0.2.0/24}$FWD -device $NIC_MODEL,netdev=n$slot,mac=$MAC"
    log "VM NIC $slot NAT by QEMU (net ${SLIRP_NET:-10.0.2.0/24}, forwards ${HOSTFWD:-tcp::443-:443 tcp::22-:22})"
    slot=$((slot+1))
    continue
  fi
  if [ -n "$IF" ]; then
    [ -d "/sys/class/net/$IF" ] || { log "ERROR: interface $IF not found"; exit 1; }
    MAC=$(cat "/sys/class/net/$IF/address")
    ip addr flush dev "$IF" 2>/dev/null || true
    ip link set "$IF" promisc on up
    tc qdisc add dev "$IF" ingress
    tc filter add dev "$IF" parent ffff: protocol all u32 match u8 0 0 action mirred egress redirect dev "$TAP"
    tc qdisc add dev "$TAP" ingress
    tc filter add dev "$TAP" parent ffff: protocol all u32 match u8 0 0 action mirred egress redirect dev "$IF"
    log "VM NIC $slot <-> $IF ($MAC)"
  else
    H=$(echo "$(hostname)-$slot" | md5sum | cut -c1-8)
    MAC="02:fe:$(echo "$H" | cut -c1-2):$(echo "$H" | cut -c3-4):$(echo "$H" | cut -c5-6):$(echo "$H" | cut -c7-8)"
    log "VM NIC $slot not connected ($MAC)"
  fi
  NETARGS="$NETARGS -netdev tap,id=n$slot,ifname=$TAP,script=no,downscript=no -device $NIC_MODEL,netdev=n$slot,mac=$MAC"
  slot=$((slot+1))
done

# 4. Start the VM and stop it gracefully when Docker sends SIGTERM
# The screen is on a unix socket in the container (no network port, nothing is exposed). The serial console
# stays as it is, so images with a serial login and images with a display-only login both work.
VNC_ARGS=""
if [ "${VNC:-1}" != "0" ]; then
  rm -f "$VNC_SOCK"
  VNC_ARGS="-vnc unix:$VNC_SOCK"
fi
log "starting VM: $VCPU vCPU, $RAM MB, machine $MACHINE, disk bus $DISK_BUS, NIC model $NIC_MODEL"
ACCEL="-enable-kvm -cpu host"
if [ -n "$SKIP_DEVICE_CHECK" ]; then ACCEL=""; fi
# shellcheck disable=SC2086
qemu-system-x86_64 $ACCEL -machine "$MACHINE" \
  -smp "$VCPU" -m "$RAM" \
  -display none -monitor "unix:$MONITOR,server,nowait" -serial tcp:0.0.0.0:5000,server=on,wait=off \
  -drive file="$OVERLAY",if=$DISK_BUS,format=qcow2 \
  $VNC_ARGS $SEED_ARGS $NETARGS $EXTRA_ARGS &
QPID=$!

stop_vm() {
  log "stop requested: asking the guest to power off"
  echo system_powerdown | socat - "unix-connect:$MONITOR" >/dev/null 2>&1 || true
  i=0
  while kill -0 "$QPID" 2>/dev/null && [ "$i" -lt 100 ]; do sleep 1; i=$((i+1)); done
  if kill -0 "$QPID" 2>/dev/null; then log "guest did not stop in time, killing it"; kill "$QPID" 2>/dev/null || true; fi
  exit 0
}
trap stop_vm TERM INT
wait "$QPID"
