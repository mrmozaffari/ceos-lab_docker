# Silver Peak (HPE Aruba) nodes in the lab

Run EdgeConnect virtual (ECV) and Orchestrator from their qcow2 images next to the cEOS switches. The generator
wires them with the same `connections` list. Each VM runs inside a `qemu-node` container (QEMU/KVM), so Docker,
`docker-compose`, `start-lab.py` and `--update` work the same way as for cEOS.

## 1. Requirements

| What | How |
|------|-----|
| `/dev/kvm` on the Docker host | `ls -l /dev/kvm`. On a VM host nested virtualization must be on. Nutanix AHV: power the VM off, then on a CVM run `acli vm.update <vm> cpu_passthrough=true` |
| qcow2 images | One folder on the Docker host, default `/home/silverpeak` (`image_dir` in the topology) |
| `qemu-node` image | Built once: `docker build -t qemu-node qemu-node` (rebuild after every update of that folder) |

Sizing defaults: ECV 4 vCPU + 8 GB, Orchestrator 4 vCPU + 16 GB. The vCPU count grows with the number of data
interfaces. Override with `vcpu:` and `ram:` (MB) per node.

## 2. Topology file

```yaml
image_dir: /home/silverpeak            # optional, this is the default
vm_mgmt: nat                           # optional: nat (default) or macvlan, see section 3
vm_mgmt_subnet: 172.30.99.0/24         # optional: fixed subnet of the NAT bridge (needed for mgmt_ip in nat mode)

vm_nodes:
  ORCH1:
    image: Orchestrator-9.5.10.40076.qcow2
    mgmt: macvlan                      # this node on the host management network
    mgmt_ip: 10.240.136.100            # optional: reserves a Docker address, must be inside the docker subnet of the management network
  EC1: ECV-9.5.9.2_104259.qcow2        # a plain string is the image file
  EC2: ECV-9.5.9.2_104259.qcow2

connections:
  - { device1: EC1, intf1: wan0, device2: LEAF1A, intf2: Ethernet1 }
  - { device1: EC1, intf1: lan0, device2: LEAF1A, intf2: Ethernet2 }
  - { device1: EC1, intf1: lan1, device2: LEAF1A, intf2: Ethernet3 }
```

Every node used in `connections` must be a cEOS switch (implicit), a `linux_nodes` entry or a `vm_nodes` entry.
The kind (`ecv` or `orchestrator`) is taken from the file name, or set it with `kind:`.

| Key (per node) | Meaning |
|----------------|---------|
| `image` | qcow2 file name, or an absolute path |
| `kind` | `ecv` or `orchestrator` (default: from the file name) |
| `mgmt` | `nat` or `macvlan`, overrides `vm_mgmt` for this node |
| `mgmt_ip` | reserves a container address (macvlan: inside the docker subnet of the management network, see `docker network inspect`, nat: inside `vm_mgmt_subnet`). Nothing is set inside the VM, and the real IP you type in a macvlan VM can be any address of your LAN. The generator checks it |
| `publish` | host ports, for example `["8443:443"]`, forwarded to the VM web UI (nat mode) |
| `hostfwd` | container ports forwarded into the VM in nat mode (default `tcp::443-:443 tcp::22-:22`) |
| `vcpu`, `ram`, `disk_gb` | sizing (`ram` in MB) |
| `machine`, `nic_model`, `disk_bus` | QEMU options. Leave the defaults (`pc`, `virtio-net-pci`, `virtio`), ECOS needs `pc` |
| `container_image` | another image than `qemu-node:latest` |

## 3. Interfaces

| VM interface | Container | In the topology |
|--------------|-----------|-----------------|
| `mgmt0` | `eth0` | automatic, never in `connections` |
| `wan0`, `lan0`, `wan1`, `lan1` ... | `eth1`, `eth2` ... in link order | `connections`, any number of them |

The VM NIC number is fixed by the name (wan0 = 1, lan0 = 2, wan1 = 3, lan1 = 4 ...), so adding a link never
renumbers the others. Unused numbers get an unconnected NIC. An Orchestrator only has `mgmt0` and takes no
connections. Frames pass the container untouched (tc mirred), so tags, LLDP and BPDUs work.

### Management modes

| Mode | mgmt0 | Use it for |
|------|-------|------------|
| `nat` (default) | QEMU NATs mgmt0 itself. The VM gets its address by DHCP from QEMU (`10.0.<9+n>.15`, n = position of the node in `vm_nodes`), internet works, no DHCP server and no management network needed. All NAT nodes share one bridge, `a-nat`, so they reach each other | ECVs |
| `macvlan` | `eth0` on the management network (for example `a-135`), like a cEOS. Reachable from your LAN. You type the IP inside the VM | Orchestrator, when you want to reach it from your network |

Limit to know: a NAT node on the Docker host cannot reach a macvlan address of the same host (the host itself
cannot talk to its own macvlan children). Two ways around it: put the ECVs on macvlan as well, or reach the
Orchestrator on the NAT bridge. In NAT mode with `vm_mgmt_subnet` and `mgmt_ip` the Orchestrator has an address
that is the same on every deploy.

## 3b. Internet for the lab (NAT link)

A connection with `nat: true` has only one end. The generator creates a Docker bridge network with just that port
on it, and the Docker host translates traffic to the outside, like any container with internet access.

```yaml
connections:
  - { device1: EC1, intf1: wan0, device2: Internet-sw, intf2: Ethernet3 }
  - { device1: EC2, intf1: wan0, device2: Internet-sw, intf2: Ethernet4 }
  - { device1: Internet-sw, intf1: Ethernet6, nat: true }     # to the Docker network behind the NAT
```

The generator prints the subnet, the gateway (the Docker host, `.1`) and the address Docker gave the container
(`.2`). The device end is configured inside the device: on cEOS the port is a routed port, or a switch port in the
same VLAN as the ECV wan ports.

Which addresses the ECV wan0 interfaces use decides how much you have to do:

| Design | What you do |
|--------|-------------|
| **Same subnet (simplest).** `Internet-sw` acts as an L2 switch: its ECV ports and the NAT port are in one VLAN. The ECV wan0 addresses come from the NAT subnet, with the Docker host `.1` as gateway | nothing on the host, Docker already translates that subnet |
| **Routed.** `Internet-sw` routes between its own subnets and the NAT port | Docker does not translate other subnets. On the host: `iptables -t nat -A POSTROUTING -s <wan subnet> -j MASQUERADE` and a route `<wan subnet> via <the .2 address of Internet-sw>`. cEOS cannot do NAT itself |

Notes: inbound connections from outside are not possible (publish ports if you need that), the NAT link is kept
by `--update` like any other link, and `mgmt0` stays on the management network.

## 3c. Shared interfaces (migration overlaps)

A device port that is wired to two switches, to mimic a migration, is reported by the generator as an interface
conflict and needs your answer (`y`) before it goes on. The connections that touch each other become one shared
segment, a Docker bridge with all of those ports on it (for example `SDWAN-RO1 lan0`, `PDC-BorderLeaf1 Ethernet4` and
`Legacy-Core1 Ethernet4`). The ECV keeps one `lan0`. Frames from one switch reach the other switch too, so shut down
the ports of the side you are not using inside the switches. With `--auto` add `--allow-overlap`. The full example
is `topology-sdwan-migration.yml`.

## 4. Deploy

```
python3 generate-lab.py topology.yml        # prints the first boot commands for every VM node
docker-compose up -d
```

or use `start-lab.py` (menu). The generator checks that every image file exists and creates `devices/<node>/data`.
Each VM has its own overlay disk there (`disk.qcow2`); the base qcow2 is never changed.

## 5. First start of an ECV

1. Wait a few minutes, then connect: `start-lab.py` menu, node, **Connect** (opens the serial console, Ctrl+]
   leaves it). Or: `docker exec -it <container> socat -,raw,echo=0,escape=0x1d tcp:127.0.0.1:5000`
2. Log in as `admin` / `admin`.
3. Bind the logical interfaces to the NICs once. The generator prints the exact list for your topology:
   ```
   enable
   configure terminal
   interface mgmt0 mac address eth0
   interface wan0 mac address eth1
   interface lan0 mac address eth2
   interface lan1 mac address eth4
   write memory
   ```
   Note that the number after `eth` is the VM NIC number, not the container interface.
4. `show interfaces`, then `ping 8.8.8.8` to check the management interface (nat mode).
5. The web UI answers on the container IP (`docker inspect` shows it) or on the published port.
6. wan0 and lan0 get their addresses from Deployment (web UI or Orchestrator): set DHCP or static there. They
   cannot be set with `interface wan0 ip address`. The lab side needs a DHCP server or a matching static address.

The binding is stored on the VM disk, so it survives restarts and `--update`, but not deleting `devices/<node>/data`.

## 6. Orchestrator

One NIC (`mgmt0`). For web UI access from your network use `mgmt: macvlan` and set its IP in the VM console.
Registration of the ECVs to the Orchestrator is done in the ECV and Orchestrator UIs as usual.

If the web UI does not come up after the first boot (443 refused, or HTTP 504, and `gms.service` stays
`activating (start)`), run the repair script inside the Orchestrator VM. It is safe to repeat:

```bash
scp orchestrator-fix.sh admin@<orchestrator ip>:/tmp/
ssh admin@<orchestrator ip> 'sudo bash /tmp/orchestrator-fix.sh'
```

It fixes the nginx PID file mismatch (drop-in for the unit), starts nginx once the Orchestrator has created
its certificate, restarts `gms` once if it still does not answer, and waits for the ping. On older 9.4.x images
without nginx it grants Java the right to bind ports 80 and 443 instead. `--check` only reports, `--no-restart`
never restarts `gms`, `--wait MIN` sets how long it waits (default 30). The first start of a new image can
take 15 minutes or more, so wait before concluding that something is wrong.

Console: older images answer on the serial console (`start-lab.py`, node, Connect, press Enter). Newer ones (9.6.5
was seen) show their login only on the screen, so the serial console stays blank. Use the graphical console:
`start-lab.py`, node, option 4 (Graphical console). It prints the address of a VNC relay on the Docker host (or the
`ssh -L` command to reach it) and you log in, set the hostname and the mgmt0 IP there. Both consoles are always
available, nothing needs to be chosen per image.

## 7. Day 2

| Task | How |
|------|-----|
| Console or CLI | `start-lab.py`, node, Connect |
| Change links, add nodes | edit the topology, `python3 generate-lab.py topology.yml --update`, run the printed `docker-compose up -d --remove-orphans --force-recreate ...` |
| Before recreating a VM | `write memory` inside the VM. The guest is asked to power off and Docker waits up to 2 minutes |
| Factory reset one VM | `docker-compose down`, delete `devices/<node>/data`, `mkdir -p devices/<node>/data`, `docker-compose up -d` |
| Change the image version of a VM | set `image:` for that node in the topology (versions can differ per node). Then `docker-compose stop <node>`, `rm devices/<node>/data/disk.qcow2` (keep the `data` folder), run the generator and `docker-compose up -d --force-recreate <node>`. The overlay disk is tied to the image it was made from, so keeping it with a different image corrupts the VM. Deleting it resets the node: redo the interface binding commands and the mgmt0 IP, and register it again. There is no in-place upgrade in the script, use the product's own software upgrade for that |
| New `qemu-node` version | `docker build -t qemu-node qemu-node`, then recreate the VM nodes |
| QEMU monitor | `docker exec <container> sh -c 'echo "info network" \| socat - unix-connect:/tmp/qemu-monitor.sock'` |

## 8. Troubleshooting

| Symptom | Cause and fix |
|---------|---------------|
| `/dev/kvm is missing` | nested virtualization is off (see section 1) |
| `VM NIC 0 <-> eth0` in the log in nat mode | old `qemu-node` image, rebuild it. A good log says `VM NIC 0 NAT by QEMU` |
| `bind source path does not exist: .../devices/<node>/data` | create the folder (`mkdir -p`) or run the generator, which creates it |
| mgmt0 shows `HW address: Unassigned`, zero counters | run the interface binding commands (section 5) |
| `Invalid address ... does not belong to any of this network's subnets` | `mgmt_ip` is outside the docker subnet of the management network. Use an address inside it or remove `mgmt_ip` |
| Devices behind a NAT link have no internet | the Docker host needs `net.ipv4.ip_forward=1` (Docker sets it), and for routed designs the masquerade rule and the return route in section 3b |
| `Network is unreachable` in the ECV | no DHCP lease yet (wait), old image, or in macvlan mode no IP set |
| `Permission denied` running the test script | `chmod +x` or run it with `sh` |
| `exec: "Cli": executable file not found` | old `start-lab.py`, update it. VM nodes use the serial console |
| Serial console is blank, pressing Enter does nothing | the image shows its login only on the screen. Use option 4 (Graphical console) in the `start-lab.py` node menu. If it says there is no screen socket, rebuild `qemu-node` and recreate the VM (`write memory` first) |
| ECV cannot reach an Orchestrator on macvlan | see the limit in section 3 |
| Older Orchestrator (9.4.x, no nginx): pings but port 443 is refused, `gms.service` stays `activating (start)` for many minutes, `server.log` shows `Failed to bind to 0.0.0.0/0.0.0.0:443 ... Permission denied` and `ORCHESTRATOR CRASHED` | Java runs as user `gms` and lacks the right to bind ports 80 and 443 (`CapEff` is all zeros in `/proc/<pid>/status`). Check `sudo getcap $(readlink -f /home/gms/gms/java/bin/java)`. If it is empty, run `sudo setcap cap_net_bind_service=+ep $(readlink -f /home/gms/gms/java/bin/java)` and `sudo systemctl restart gms`. If the restart hangs, `sudo pkill -9 -f VPAdmin` first. Fallback: `sudo sysctl -w net.ipv4.ip_unprivileged_port_start=0` (add it to `/etc/sysctl.d/` to keep it) |
| Orchestrator 9.5 or newer: pings but 443 is refused, or the browser gets HTTP 504, `gms.service` stays `activating (start)` for many minutes, no `Permission denied` in `server.log` | nginx is the 80/443 front end and it never started: it failed at boot because `server.crt` did not exist yet, and the stock unit waits for `/run/nginx.pid` while `nginx.conf` writes `/home/gms/tmp/nginxpid.txt`, so systemd kills it after 90 s. The Orchestrator itself then hangs on its own `localhost:443` checks. Run `orchestrator-fix.sh` inside the VM (section 6) |

## 9. Not covered yet

The first boot file `spcustom.yml` (automatic interface binding and registration) is supported by the container
(`USER_DATA`) but not generated, because its exact format is not confirmed. The binding commands are typed once.
Orchestrator sizing for 9.5.10 is untested. The first boot can take several minutes before the web UI answers. More about the container: `qemu-node/README.md`.
