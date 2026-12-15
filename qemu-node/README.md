# qemu-node

Runs one **qcow2 virtual machine** (Silver Peak / HPE Aruba EdgeConnect virtual and Orchestrator) inside a Docker
container with QEMU/KVM, so the generator can wire it into a lab like a cEOS.

- Each Docker interface of the container is cross-connected to one VM NIC with `tc mirred`.
  Every frame (VLAN tags, LLDP, BPDUs) passes through untouched.
- The VM NIC takes the **MAC of the Docker interface**. This is what makes the macvlan management network work.
- The base qcow2 is mounted read-only. The VM runs on its own overlay disk in `/data`
  (`devices/<node>/data/disk.qcow2` in a lab), so the original file is never modified.
- On `docker stop` the guest gets an ACPI power-off first and Docker waits up to two minutes.

## Requirements

- `/dev/kvm` on the Docker host. If the host is a VM, nested virtualization must be on
  (Nutanix AHV: `acli vm.update <vm> cpu_passthrough=true`, then power cycle).
- The qcow2 files in `/home/silverpeak` (the default `image_dir`, change it in the topology file).

## Build

```bash
cd qemu-node
docker build -t qemu-node .
```

## How the VM sees its NICs

ECOS ties each logical interface to a kernel NIC (`ethN`), and the NIC number follows the PCI slot. The generator
therefore puts every interface in a fixed slot, whatever order the links are written in:

| VM NIC (kernel) | Interface | Where it connects |
|---|---|---|
| eth0 | mgmt0 | management network (macvlan, like cEOS) in `macvlan` mode. In `nat` mode NIC 0 is `user`: NATed by QEMU with built-in DHCP, eth0 only carries its traffic out |
| eth1 | wan0 | link in the topology file |
| eth2 | lan0 | link in the topology file |
| eth3 | wan1 | link |
| eth4 | lan1 | link |
| ethN | wanK = 2K+1, lanK = 2K+2 | link |

Slots that have no link get an unconnected NIC, so the numbering never shifts. The machine type is `pc`
(`q35` changes the PCI layout and the ECV then does not bring up mgmt0).

## First start of an EdgeConnect (once per VM)

The logical interfaces must be tied to the NICs once. The generator prints these commands for every new VM.
Log in on the console (`admin` / `admin`) and run, for example:

```
enable
configure terminal
interface mgmt0 mac address eth0
interface wan0 mac address eth1
interface lan0 mac address eth2
write memory
```

The setting is stored on the VM disk and survives a recreate. Set the management IP yourself inside the VM
(`interface mgmt0 ip address ...`, `ip default-gateway ... mgmt0`). Console:

```bash
docker exec -it <container> socat -,raw,echo=0,escape=0x1d tcp:127.0.0.1:5000     # Ctrl+] to leave
docker exec -it <container> socat - unix-connect:/tmp/qemu-monitor.sock             # QEMU monitor (Ctrl+C to leave)
```

## Settings (environment variables, set by the generator)

| Variable | Meaning |
|---|---|
| `NIC_SLOTS` | `slot=ethN` list, for example `0=eth0 1=eth1 4=eth2` |
| `VCPU`, `RAM` | vCPUs and memory in MB |
| `MACHINE` | `pc` (default) or `q35` |
| `NIC_MODEL`, `DISK_BUS` | `virtio-net-pci` and `virtio` by default |
| `DISK_GB` | grow the overlay disk |
| `USER_DATA` | optional file put on a CD-ROM ISO as `spcustom.yml` (first boot file) |

## Stand-alone test

`qemu-test.sh` boots one image with three plain Docker networks (mgmt, wan, lan) and no generator:

```bash
./qemu-test.sh build
./qemu-test.sh start /home/silverpeak/ECV-9.5.9.2_104259.qcow2 4 8192
./qemu-test.sh console        # Ctrl+] to leave
./qemu-test.sh monitor
./qemu-test.sh clean
```

## Screen (VNC)

QEMU also serves the VM screen on a unix socket inside the container, `/tmp/vnc.sock` (no network port, nothing is
exposed by Docker). This is for images that print their login only on the display, where the serial console stays
blank. `VNC=0` turns it off. The serial console (tcp 5000) is unchanged, so both kinds of image work.

`start-lab.py` (node menu, option 4) starts a relay on the Docker host from a TCP port (5900 and up) into that
socket with `docker exec`, so any VNC client can connect. By default it listens on 127.0.0.1 only (use
`ssh -L 5900:127.0.0.1:5900 user@dockerhost`), or on all interfaces if you answer y. The relay runs while the
script runs. By hand: `docker exec -i <container> socat - UNIX-CONNECT:/tmp/vnc.sock`.

## NAT management (slot value `user`)

`NIC_SLOTS="0=user 1=eth1 ..."` makes VM NIC 0 a QEMU user-mode NIC: QEMU runs a DHCP server (VM gets
`SLIRP_NET` .15, gateway .2, DNS .3) and NATs the VM out through the container, so the VM has internet access and
no external DHCP server is needed. `HOSTFWD` (default `tcp::443-:443 tcp::22-:22`) forwards container ports
into the VM, so the web UI answers on the container IP. Give every VM its own `SLIRP_NET`.

## Juniper vSRX3

Use `kind: vsrx` (taken from the file name when it contains `vsrx`). Data ports are `ge-0/0/0` to `ge-0/0/8`;
`fxp0` is connected to management automatically, so do not list it.

| VM NIC | vSRX interface | Container interface |
|---|---|---|
| 0 | fxp0 | management (`nat` or `macvlan`) |
| 1 | ge-0/0/0 | link in the topology file |
| 2 | ge-0/0/1 | link |
| N+1 | ge-0/0/N | link |

Defaults are 2 vCPU and 4096 MB. The generator writes `devices/<node>/juniper.conf` (host name, `admin` user, SSH,
NETCONF, `fxp0` in `mgmt_junos`). It is put on a CD-ROM and attached on the **first boot only**, so later commits are
kept. It has no security zones or policies: add them before expecting traffic to pass. `password:` and
`startup_config:` (Junos curly-brace format, appended) can be set on the node. Rebuild the image after updating:
`docker build -t qemu-node qemu-node`. Example: `topology-vsrx.yml`.

## Aruba AOS-CX Switch Simulator

The OVA is a tar file with a vmdk disk. Convert the disk to qcow2 once:

```bash
tar xf AOS-CX_Switch_Simulator_10_19_0002.ova
qemu-img convert -p -O qcow2 arubaoscx-disk-image-*.vmdk /home/aoscx/arubaoscx-10.19.0002.qcow2
```

The kind is taken from the file name (`aoscx`, `aos-cx` or `arubaoscx`). Ports are `1/1/1` to `1/1/9`; `mgmt` is
connected automatically. Defaults: 4 vCPU, 8192 MB, IDE disk. First login is `admin` with an empty password.
Data ports need `no shutdown` (and `no routing` for a layer 2 port). Example: `topology-aoscx.yml`.
