# qemu-node: runs one qcow2 VM (Silver Peak EC-V, Orchestrator, ...) with QEMU/KVM.
# Each Docker interface (ethN) is cross-connected to a VM NIC with tc mirred,
# so every frame (tags, LLDP, BPDU) passes through untouched.
FROM debian:12-slim
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      qemu-system-x86 qemu-utils genisoimage iproute2 tcpdump procps socat ca-certificates \
 && rm -rf /var/lib/apt/lists/*
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
