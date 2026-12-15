#!/usr/bin/env python3

import argparse
import os
import sys
import yaml
import ipaddress
import hashlib
import subprocess
import json
import logging
import re
import shutil
import fnmatch
from collections import defaultdict
from mgmt_network import ensure_or_select_mgmt_network


DEFAULT_SUBNET_POOL = ipaddress.ip_network('172.16.0.0/16')

# Written to devices/<device>/startup-config for every device
STARTUP_CONFIG = (
    "event-handler ENABLE-ENTROPY\n"
    "   trigger on-boot\n"
    "   action bash bash /mnt/flash/enable_entropy.sh\n"
    "   delay 90\n"
    "   asynchronous\n"
    "!\n"
    "interface Management1\n"
    "   no lldp transmit\n"
    "   no lldp receive\n"
)


def parse_args():
    parser = argparse.ArgumentParser(
        description="Generate docker-compose.yml and device configs for cEOS lab."
    )
    parser.add_argument(
        'topology',
        nargs='?',
        default='topology.yml',
        help='Topology YAML file (default: topology.yml)'
    )
    parser.add_argument('--auto', action='store_true', help='Run in non-interactive mode with defaults')
    parser.add_argument('--dry-run', action='store_true', help='Validate everything but don’t create files or networks')
    parser.add_argument('--verbose', action='store_true', help='Enable verbose logging to generate-lab.log')
    parser.add_argument('--parent', help='Specify parent interface explicitly (e.g., eth0)')
    parser.add_argument('--update', action='store_true',
                        help='Update a lab that already exists in this folder: keep the existing links and subnets, '
                             'add/remove/change only what differs, and print the exact commands to apply it')
    parser.add_argument('--fresh', action='store_true',
                        help='Ignore an existing docker-compose.yml and generate everything from scratch')
    parser.add_argument('--allow-overlap', action='store_true',
                        help='Do not ask when a device interface is used by more than one connection (they are '
                             'joined into one shared segment). Needed together with --auto')
    parser.add_argument('--reset-startup', action='store_true',
                        help='Overwrite existing devices/<dev>/flash/startup-config with the generated default '
                             '(default: keep saved configs)')
    return parser.parse_args()


def setup_logging(verbose):
    if verbose:
        logging.basicConfig(
            filename='generate-lab.log',
            level=logging.INFO,
            format='%(asctime)s %(levelname)s: %(message)s'
        )
        logging.info("Logging started")


def normalize_linux_nodes(topo):
    """linux_nodes can be written the short way. All of these are the same node with the default image:
         linux_nodes: [Host1, Host2]          (a list of names)
         linux_nodes: {Host1: , Host2: }      (names without settings)
         linux_nodes: {Host1: pvlan-sw:latest} (a name with just an image)
       or the long way with image/isolated/vlan. Returns {name: settings dict}."""
    raw = topo.get('linux_nodes') or {}
    if isinstance(raw, str):
        raw = [raw]
    if isinstance(raw, list):
        raw = {n: None for n in raw}
    if not isinstance(raw, dict):
        raise ValueError("'linux_nodes' must be a list of names or a mapping of name to settings")
    nodes = {}
    for name, cfg in raw.items():
        if cfg is None:
            cfg = {}
        elif isinstance(cfg, str):
            cfg = {'image': cfg}
        elif not isinstance(cfg, dict):
            raise ValueError(f"linux_nodes '{name}': settings must be a mapping or an image name")
        nodes[str(name)] = cfg
    return nodes


def validate_topology(topo):
    if not isinstance(topo, dict):
        raise ValueError("Topology file is not a YAML dictionary")
    if 'connections' not in topo or not isinstance(topo['connections'], list):
        raise ValueError("Missing or invalid 'connections' section")
    for conn in topo['connections']:
        if conn.get('nat'):
            # one-ended link to a docker bridge that NATs to the outside: only device1 and intf1
            if not all(k in conn for k in ('device1', 'intf1')) or 'device2' in conn or 'intf2' in conn:
                raise ValueError(f"A 'nat: true' connection only has device1, intf1 and nat: {conn}")
        elif not all(k in conn for k in ('device1', 'intf1', 'device2', 'intf2')):
            raise ValueError(f"Invalid connection entry: {conn}")
    validate_segments(topo['connections'])
    validate_vm_nodes(topo)
    normalize_groups(topo)
    linux = normalize_linux_nodes(topo)
    for name, cfg in linux.items():
        labels = [i for c in topo['connections'] for d, i in conn_ends(c) if d == name]
        if not labels:
            continue      # not connected: main() warns and leaves it out
        for lbl in cfg.get('isolated', []) or []:
            if lbl not in labels:
                raise ValueError(f"linux_nodes '{name}': isolated port '{lbl}' is not in its connections")


GROUPS_FILE = 'lab-groups.json'


def normalize_groups(topo):
    """Optional 'groups' section, only used by start-lab.py to order its device menu:
         groups:
           PDC fabric: [PDC-Spine1, PDC-Spine2, "PDC-Leaf*"]     (names or patterns with * and ?)
           SD-WAN:     [SDWAN-*]
       Returns [(group name, [name or pattern, ...])] in the order written."""
    raw = topo.get('groups')
    if raw is None:
        return []
    if not isinstance(raw, dict):
        raise ValueError("'groups' must be a mapping of group name to a list of device names")
    out = []
    for name, members in raw.items():
        if isinstance(members, str):
            members = [members]
        if not isinstance(members, list) or not all(isinstance(m, (str, int)) for m in members):
            raise ValueError(f"groups '{name}': must be a list of device names or patterns")
        out.append((str(name), [str(m) for m in members]))
    return out


def resolve_groups(groups, devices):
    """Expand names and patterns against the devices of the lab. A device belongs to the first group that
    names it. Returns [{'name': ..., 'devices': [...]}] without empty groups, and a list of warnings."""
    taken = {}
    warnings = []
    resolved = []
    for name, members in groups:
        found = []
        for m in members:
            hits = [d for d in devices if fnmatch.fnmatchcase(d, m)]
            if not hits:
                warnings.append(f"groups '{name}': '{m}' matches no device of this lab")
            for d in hits:
                if d in taken and taken[d] != name:
                    if d == m:
                        warnings.append(f"groups: '{d}' is in '{taken[d]}' and '{name}', it stays in '{taken[d]}'")
                    continue
                if d not in found:
                    found.append(d)
                    taken[d] = name
        if found:
            resolved.append({'name': name, 'devices': found})
    return resolved, warnings


def write_groups_file(groups, devices):
    """Write lab-groups.json next to docker-compose.yml (start-lab.py reads it). No groups: remove a stale file.
    The file is not part of the compose project, so containers are never recreated because of it."""
    resolved, warnings = resolve_groups(groups, list(devices))
    for w in warnings:
        print(f"⚠️  {w}")
    if not resolved:
        if os.path.exists(GROUPS_FILE):
            os.remove(GROUPS_FILE)
            print(f"ℹ️  No groups in the topology: removed old {GROUPS_FILE}")
        return
    with open(GROUPS_FILE, 'w') as f:
        json.dump({'groups': resolved}, f, indent=2)
        f.write('\n')
    print(f"🗂  Device groups for the start-lab.py menu: {', '.join(g['name'] for g in resolved)} ({GROUPS_FILE})")


def group_connections(connections):
    """Connections that use the same device interface are joined into ONE segment (one docker network with
    more than two endpoints). A connection that shares nothing is a segment of its own, so a topology without
    overlaps gives exactly one segment per connection, in file order.
    Returns [{'ends': [(device, interface), ...], 'conns': [connection numbers, 1 based], 'nat': bool}]."""
    parent = list(range(len(connections)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    owner = {}
    for i, conn in enumerate(connections):
        for end in conn_ends(conn):
            if end in owner:
                parent[find(i)] = find(owner[end])
            else:
                owner[end] = i
    members = {}
    for i in range(len(connections)):
        members.setdefault(find(i), []).append(i)
    groups = []
    for idxs in sorted(members.values(), key=lambda g: g[0]):
        ends = []
        for i in idxs:
            for end in conn_ends(connections[i]):
                if end not in ends:
                    ends.append(end)
        groups.append({'ends': ends, 'conns': [i + 1 for i in idxs],
                       'nat': any(connections[i].get('nat') for i in idxs)})
    return groups


def shared_interfaces(connections):
    """[(device, interface, [connection numbers])] for every interface used by more than one connection."""
    used = defaultdict(list)
    for n, conn in enumerate(connections, 1):
        for end in conn_ends(conn):
            used[end].append(n)
    return [(dev, intf, nums) for (dev, intf), nums in used.items() if len(nums) > 1]


def describe_conn(conn):
    if conn.get('nat'):
        return f"{conn['device1']} {conn['intf1']} <-> NAT"
    return f"{conn['device1']} {conn['intf1']} <-> {conn['device2']} {conn['intf2']}"


def validate_segments(connections):
    """Hard errors that a confirmation cannot fix."""
    for g in group_connections(connections):
        if len(g['conns']) == 1:
            continue
        nums = ', #'.join(map(str, g['conns']))
        if g['nat']:
            raise ValueError(f"a 'nat: true' interface cannot be shared with other connections (connections #{nums})")
        devs = [d for d, _ in g['ends']]
        twice = sorted({d for d in devs if devs.count(d) > 1})
        if twice:
            raise ValueError(f"{', '.join(twice)} would get two interfaces on the same shared segment "
                             f"(connections #{nums}). Check the interface names")


def confirm_shared_interfaces(connections, allow=False, auto=False, dry_run=False):
    """An interface that is used by more than one connection is usually a typo, but it is also how a migration
    is built (an ECV port that is wired to the old and the new switch). Tell the user and ask."""
    shared = shared_interfaces(connections)
    if not shared:
        return
    print("\n⚠️  Interface conflict: these interfaces are used by more than one connection:")
    for dev, intf, nums in shared:
        print(f"   {dev} {intf}  (connections {', '.join('#' + str(n) for n in nums)})")
        for n in nums:
            print(f"      #{n}  {describe_conn(connections[n - 1])}")
    print("\n   If you go on, the connections that touch each other become ONE shared segment (a docker bridge with")
    print("   all of these ports on it, like a hub):")
    for g in group_connections(connections):
        if len(g['conns']) > 1:
            print("      " + "  <->  ".join(f"{d} {i}" for d, i in g['ends']))
    print("   Every port on a segment sees the frames of the others, so shut down the ports of the side you are not")
    print("   using (for example the old switch ports) inside the devices.")
    if allow or dry_run:
        return
    if auto:
        print("❌ Not continuing in --auto mode. Run again with --allow-overlap if this is intentional.")
        sys.exit(1)
    answer = input("\n👉 Is this intentional? Continue and build the shared segments? [y/N]: ").strip().lower()
    if answer not in ('y', 'yes'):
        print("Stopped. Fix the interface names in the topology file, or answer y if the overlap is intended.")
        sys.exit(1)


def validate_vm_nodes(topo):
    vm = normalize_vm_nodes(topo)
    clash = sorted(set(vm) & set(normalize_linux_nodes(topo)))
    if clash:
        raise ValueError(f"'{', '.join(clash)}' is listed in both linux_nodes and vm_nodes")
    subnet = topo.get('vm_mgmt_subnet')
    if subnet:
        try:
            subnet = ipaddress.ip_network(str(subnet))
        except ValueError:
            raise ValueError(f"'vm_mgmt_subnet' {topo['vm_mgmt_subnet']} is not a valid subnet")
    for name, cfg in vm.items():
        if cfg.get('mgmt_ip'):
            if cfg['mgmt'] == 'nat':
                if not subnet:
                    raise ValueError(f"vm_nodes '{name}': mgmt_ip in nat mode needs 'vm_mgmt_subnet' (the fixed subnet of the NAT network)")
                if ipaddress.ip_address(str(cfg['mgmt_ip'])) not in subnet:
                    raise ValueError(f"vm_nodes '{name}': mgmt_ip {cfg['mgmt_ip']} is not inside vm_mgmt_subnet {subnet}")
        labels = [i for c in topo['connections'] for d, i in conn_ends(c) if d == name]
        kind = VM_KINDS[cfg['kind']]
        for lbl in labels:
            if lbl in ('mgmt', 'mgmt0', 'fxp0'):
                raise ValueError(f"vm_nodes '{name}': {lbl} is connected to the management network automatically, remove it from the connections")
            if not kind['data_ports']:
                raise ValueError(f"vm_nodes '{name}': an {cfg['kind']} only uses mgmt0, remove its connection ({lbl})")
            slot = vm_slot(lbl, cfg['kind'])
            if slot is None:
                names = {'vsrx': 'ge-0/0/0, ge-0/0/1 ...', 'aoscx': '1/1/1, 1/1/2 ...'}.get(
                    cfg['kind'], 'wan0, lan0, wan1, lan1 ...')
                raise ValueError(f"vm_nodes '{name}': interface '{lbl}' is not valid, use {names}")
            top = {'vsrx': VSRX_MAX_SLOT, 'aoscx': AOSCX_MAX_SLOT}.get(cfg['kind'], VM_MAX_SLOT)
            if slot > top:
                raise ValueError(f"vm_nodes '{name}': interface '{lbl}' is above the supported maximum (slot {slot} > {top})")
    return vm


def get_existing_docker_subnets():
    output = subprocess.check_output(['docker', 'network', 'ls', '-q']).decode().splitlines()
    existing_subnets = set()
    for net_id in output:
        info = json.loads(subprocess.check_output(['docker', 'network', 'inspect', net_id]).decode())[0]
        ipam = info.get('IPAM')
        if not ipam or not ipam.get('Config'):
            continue
        for cfg in ipam['Config']:
            if 'Subnet' in cfg:
                existing_subnets.add(ipaddress.ip_network(cfg['Subnet']))
    return existing_subnets


def next_subnet(used_subnets, existing_docker_subnets, base_subnet, prefixlen=24):
    for subnet in base_subnet.subnets(new_prefix=prefixlen):
        if subnet in used_subnets or any(subnet.overlaps(existing) for existing in existing_docker_subnets):
            continue
        used_subnets.add(subnet)
        return subnet
    raise Exception("No more available subnets!")


# ---------------------------------------------------------------------------------------------
# Incremental update support
#
# A lab is a set of point to point links. Each link is one docker network (link01, link02 ...)
# and a device's interfaces are numbered eth1, eth2 ... in the order of the NAMES of the links
# it is attached to. The label list of a device (eth1=Ethernet1 ...) therefore follows the link
# numbers, not the order of the lines in the topology file. A fresh lab numbers links in file
# order, so both orders are the same. In update mode existing links keep their number, and new
# links get the next free numbers.
# ---------------------------------------------------------------------------------------------

def link_net_name(n):
    return f'link{n:02d}'


def link_number(net_name):
    return int(net_name[4:])


def conn_ends(conn):
    """The (device, interface) ends of a topology connection. A 'nat: true' connection has only one."""
    if conn.get('nat'):
        return ((conn['device1'], conn['intf1']),)
    return ((conn['device1'], conn['intf1']), (conn['device2'], conn['intf2']))


def link_ends(link):
    """The ends of a link dict. A shared segment has 'ends' (3 or more), a NAT link has no device2."""
    if link.get('ends'):
        return [tuple(e) for e in link['ends']]
    ends = [(link['device1'], link['intf1'])]
    if link.get('device2'):
        ends.append((link['device2'], link['intf2']))
    return ends


def ports_per_device(links):
    """Ordered interface labels per device: eth1 is the first one, eth2 the second ..."""
    per = defaultdict(list)
    for link in sorted(links, key=lambda l: l['net_name']):
        for dev, intf in link_ends(link):
            per[dev].append(intf)
    return dict(per)


def device_link_state(links):
    """device -> [(net_name, label), ...] in eth order. Used to see which devices changed."""
    per = defaultdict(list)
    for link in sorted(links, key=lambda l: l['net_name']):
        for dev, intf in link_ends(link):
            per[dev].append((link['net_name'], intf))
    return dict(per)


def load_lab_state(compose_path='docker-compose.yml', devices_dir='devices'):
    """Rebuild the links of the CURRENT lab from docker-compose.yml and the interface mapping of each
    device (devices/<dev>/flash/EosIntfMapping.json for cEOS, PORT_MAP for Linux nodes).
    Returns (links, services, mgmt_net). No extra state file is needed, so labs created by older
    versions of this script can be updated too."""
    with open(compose_path) as f:
        comp = yaml.safe_load(f) or {}
    nets = comp.get('networks') or {}
    services = comp.get('services') or {}
    mgmt_net = next((n for n, cfg in nets.items() if (cfg or {}).get('external')), None)
    link_nets = {}
    nat_nets = {n for n, cfg in nets.items() if ((cfg or {}).get('labels') or {}).get('lab.nat')}
    for name, cfg in nets.items():
        ipam_cfg = (((cfg or {}).get('ipam') or {}).get('config') or [])
        if name.startswith('link') and ipam_cfg:
            link_nets[name] = ipaddress.ip_network(ipam_cfg[0]['subnet'])

    ends_by_net = defaultdict(list)
    for dev, svc in services.items():
        env = svc.get('environment') or {}
        if isinstance(env, list):
            env = dict(e.split('=', 1) for e in env if '=' in e)
        if 'PORT_MAP' in env:
            pairs = [kv.split('=', 1) for kv in str(env['PORT_MAP']).split()]
            labels = [k for k, v in sorted(pairs, key=lambda kv: int(kv[1][3:]))]
        else:
            mapping_file = os.path.join(devices_dir, dev, 'flash', 'EosIntfMapping.json')
            if not os.path.isfile(mapping_file):
                raise ValueError(f"{mapping_file} not found, cannot read the interfaces of {dev}")
            with open(mapping_file) as f:
                eth = json.load(f)['EthernetIntf']
            labels = [eth[k] for k in sorted(eth, key=lambda k: int(k[3:]))]
        dev_nets = sorted(n for n in (svc.get('networks') or []) if n in link_nets)
        if len(dev_nets) != len(labels):
            raise ValueError(f"{dev}: {len(dev_nets)} link networks but {len(labels)} interface labels")
        for net, label in zip(dev_nets, labels):
            ends_by_net[net].append((dev, label))

    links = []
    for net, subnet in link_nets.items():
        ends = ends_by_net.get(net, [])
        if net in nat_nets:
            if len(ends) != 1:
                raise ValueError(f"{net} has {len(ends)} endpoints, expected 1 (NAT link)")
            links.append({'net_name': net, 'subnet': subnet, 'nat': True,
                          'device1': ends[0][0], 'intf1': ends[0][1], 'device2': None, 'intf2': None})
            continue
        if len(ends) < 2:
            raise ValueError(f"{net} has {len(ends)} endpoints, expected 2 or more")
        link = {'net_name': net, 'subnet': subnet,
                'device1': ends[0][0], 'intf1': ends[0][1],
                'device2': ends[1][0], 'intf2': ends[1][1]}
        if len(ends) > 2:
            link['ends'] = ends
        links.append(link)
    return links, services, mgmt_net


def plan_update(old_links, groups, base_subnet, existing_docker_subnets):
    """Compare the links of the running lab with the topology file.
    1. same two endpoints (device and interface)        -> kept: same network, same subnet
    2. same two devices but another interface label     -> changed: same network, same subnet
    3. anything else in the file                        -> added: next free link number, new subnet
    4. old links nobody claimed                         -> removed
    Returns (links in file order with 'status', removed links)."""
    left = list(old_links)
    claimed = [None] * len(groups)
    status = [None] * len(groups)

    for i, grp in enumerate(groups):
        key = frozenset(grp['ends'])
        for old in left:
            if frozenset(link_ends(old)) == key:
                claimed[i], status[i] = old, 'kept'
                left.remove(old)
                break
    for i, grp in enumerate(groups):
        if claimed[i] is not None:
            continue
        pair = frozenset(d for d, _ in grp['ends'])
        for old in left:
            if frozenset(d for d, _ in link_ends(old)) == pair and bool(old.get('nat')) == bool(grp['nat']):
                claimed[i], status[i] = old, 'changed'
                left.remove(old)
                break

    used_subnets = {o['subnet'] for o in old_links if o not in left}
    next_n = max([link_number(o['net_name']) for o in old_links] + [0]) + 1
    links = []
    for i, grp in enumerate(groups):
        old = claimed[i]
        if old is None:
            if next_n > 99:
                raise ValueError("More than 99 links: link names would no longer sort in order")
            link = {'net_name': link_net_name(next_n),
                    'subnet': next_subnet(used_subnets, existing_docker_subnets, base_subnet),
                    'status': 'added'}
            next_n += 1
        else:
            link = {'net_name': old['net_name'], 'subnet': old['subnet'], 'status': status[i]}
        link.update(segment_fields(grp))
        links.append(link)
    return links, left


def segment_fields(grp):
    """The link keys that describe one segment (see group_connections)."""
    ends = grp['ends']
    fields = {'device1': ends[0][0], 'intf1': ends[0][1],
              'device2': ends[1][0] if len(ends) > 1 else None,
              'intf2': ends[1][1] if len(ends) > 1 else None,
              'nat': bool(grp['nat'])}
    if len(ends) > 2:
        fields['ends'] = list(ends)
    return fields


def describe_link(l):
    if not l.get('device2'):
        return f"{l['device1']} {l['intf1']} <-> NAT (docker bridge, internet through the host)"
    text = "  <->  ".join(f"{d} {i}" for d, i in link_ends(l))
    return text + ("   (shared segment)" if len(link_ends(l)) > 2 else "")


def print_update_plan(links, removed, old_links, old_services, new_services=None, vm_nodes=None):
    """Show what changes. Returns the list of devices that must be (re)created."""
    old_state = device_link_state(old_links)
    new_state = device_link_state(links)
    # VM nodes without data links (an Orchestrator) still count as devices
    for d, svc in (old_services or {}).items():
        if (svc.get('labels') or {}).get('lab.kind') == 'vm':
            old_state.setdefault(d, [])
    for d in (vm_nodes or {}):
        new_state.setdefault(d, [])
    added = [l for l in links if l['status'] == 'added']
    changed = [l for l in links if l['status'] == 'changed']
    old_by_net = {o['net_name']: o for o in old_links}

    print("\n🔎 Changes compared with the running lab:")
    for l in added:
        print(f"  + link  {l['net_name']}  {describe_link(l)}   ({l['subnet']})")
    for l in changed:
        print(f"  ~ link  {l['net_name']}  {describe_link(old_by_net[l['net_name']])}  ->  {describe_link(l)}")
    for o in removed:
        print(f"  - link  {o['net_name']}  {describe_link(o)}")
    if not (added or changed or removed):
        print("  (no link changes)")

    new_devs = sorted(d for d in new_state if d not in old_state)
    gone_devs = sorted(d for d in old_state if d not in new_state)
    changed_devs = sorted(d for d in new_state if d in old_state and new_state[d] != old_state[d])
    # a service whose compose settings changed (image, isolated ports, ...) is recreated too
    if new_services is not None:
        for d in sorted(new_state):
            if d in old_state and d not in changed_devs and old_services.get(d) != new_services.get(d):
                changed_devs.append(d)
    for d in new_devs:
        print(f"  + device {d}")
    for d in gone_devs:
        print(f"  - device {d}   (its devices/{d} folder is kept)")
    for d in changed_devs:
        print(f"  ~ device {d}   interfaces changed, it will be recreated")
    return new_devs + changed_devs, gone_devs


def mac_from_name(name):
    h = hashlib.md5(name.encode()).hexdigest()
    return f'02:{h[0:2]}:{h[2:4]}:{h[4:6]}:{h[6:8]}:{h[8:10]}'


LINUX_DEFAULT_IMAGE = 'pvlan-sw:latest'


def linux_ports(device, connections):
    """Ordered list of the interface labels a device uses; label i becomes eth(i+1) in the container."""
    ports = []
    for conn in connections:
        for dev, intf in conn_ends(conn):
            if dev == device:
                ports.append(intf)
    return ports


def linux_env(device, cfg, connections, ports=None):
    """VLANs are NOT defined here, they are created inside the container with the pvlan command.
    Optional boot-time settings in the topology: isolated (list of port labels), vlan (pre-create it)."""
    cfg = cfg or {}
    ports = ports if ports is not None else linux_ports(device, connections)
    isolated = set(cfg.get('isolated') or [])
    env = {
        'PORT_MAP': ' '.join(f"{p}=eth{i+1}" for i, p in enumerate(ports)),
        'ISOLATED_PORTS': ' '.join(f"eth{i+1}" for i, p in enumerate(ports) if p in isolated),
    }
    if cfg.get('vlan') is not None:
        env['VLAN'] = str(cfg['vlan'])
    if cfg.get('lldp') is False:
        env['LLDP'] = '0'
    return env


# ---------------------------------------------------------------------------------------------
# VM nodes: qcow2 images (Silver Peak EdgeConnect virtual, Orchestrator) run inside a qemu-node container.
# eth0 of the container (the management network) is the VM's mgmt0. Every link of the topology file
# becomes one more VM NIC, placed in a fixed slot so the VM always sees the same NIC names:
#   slot 0 = mgmt0 (eth0)   wan0 = slot 1   lan0 = slot 2   wan1 = slot 3   lan1 = slot 4   ...
# ---------------------------------------------------------------------------------------------

VM_IMAGE = 'qemu-node:latest'
VM_DEFAULT_IMAGE_DIR = '/home/silverpeak'
VM_MAX_SLOT = 20
VM_NAT_NET = 'a-nat'   # sorts before linkNN so it becomes eth0 of the container
VM_MGMT_MODES = ('nat', 'macvlan')
VM_KINDS = {
    'ecv':          {'vcpu': 4, 'ram': 8192,  'data_ports': True},
    'orchestrator': {'vcpu': 4, 'ram': 16384, 'data_ports': False},
    'vsrx':         {'vcpu': 2, 'ram': 4096,  'data_ports': True},
    'aoscx':        {'vcpu': 4, 'ram': 8192,  'data_ports': True},
}
# AOS-CX simulator: VM NIC 0 is mgmt, NIC 1 is 1/1/1, NIC 2 is 1/1/2 ...
AOSCX_MAX_SLOT = 9
# vSRX3: VM NIC 0 is fxp0, NIC 1 is ge-0/0/0, NIC 2 is ge-0/0/1 ...
VSRX_MAX_SLOT = 9
VSRX_DEFAULT_PASSWORD = 'admin@123'   # lab only, change with 'password:' on the node
VSRX_HOSTFWD = 'tcp::443-:443 tcp::22-:22 tcp::830-:830'


def docker_network_subnets(name):
    """Subnets of a docker network, or None when docker cannot tell (not installed, network missing)."""
    try:
        info = json.loads(subprocess.check_output(['docker', 'network', 'inspect', name],
                                                  stderr=subprocess.DEVNULL).decode())[0]
        return [ipaddress.ip_network(c['Subnet']) for c in (info.get('IPAM') or {}).get('Config') or [] if 'Subnet' in c]
    except Exception:
        return None


def check_vm_mgmt_ips(vm_nodes, mgmt_net):
    """A mgmt_ip on the management network must be inside the docker subnet of that network, otherwise
    docker-compose fails at start with 'does not belong to any of this network's subnets'."""
    wanted = {n: c['mgmt_ip'] for n, c in vm_nodes.items() if c.get('mgmt_ip') and c.get('mgmt') == 'macvlan'}
    if not wanted:
        return
    subnets = docker_network_subnets(mgmt_net)
    if not subnets:
        return
    for name, ip in wanted.items():
        if not any(ipaddress.ip_address(str(ip)) in sn for sn in subnets):
            print(f"❌ vm_nodes '{name}': mgmt_ip {ip} is not inside the docker subnet of {mgmt_net} "
                  f"({', '.join(str(x) for x in subnets)}).")
            print("   mgmt_ip only reserves an address in docker. Use one inside that subnet or remove it; "
                  "the real IP of the VM is the one you set inside it.")
            sys.exit(1)


def normalize_vm_nodes(topo):
    """vm_nodes: {EC1: {image: ECV-9.5.9.2_104259.qcow2}, ORCH1: Orchestrator-9.5.10.40076.qcow2}
    A plain string is the image file. kind (ecv or orchestrator) is taken from the file name when not given.
    Returns {name: settings dict} with 'kind' and 'image' filled in."""
    raw = topo.get('vm_nodes') or {}
    if not isinstance(raw, dict):
        raise ValueError("'vm_nodes' must be a mapping of node name to settings (or image file name)")
    default_mgmt = str(topo.get('vm_mgmt', 'nat'))
    if default_mgmt not in VM_MGMT_MODES:
        raise ValueError(f"'vm_mgmt' must be one of {', '.join(VM_MGMT_MODES)}")
    nodes = {}
    for name, cfg in raw.items():
        if isinstance(cfg, str):
            cfg = {'image': cfg}
        elif not isinstance(cfg, dict):
            raise ValueError(f"vm_nodes '{name}': settings must be a mapping or an image file name")
        cfg = dict(cfg)
        if not cfg.get('image'):
            raise ValueError(f"vm_nodes '{name}': 'image' (the qcow2 file) is required")
        kind = cfg.get('kind')
        if not kind:
            low = str(cfg['image']).lower()
            kind = ('aoscx' if ('aoscx' in low or 'aos-cx' in low or 'arubaoscx' in low)
                    else 'vsrx' if 'vsrx' in low else 'orchestrator' if 'orchestrator' in low
                    else 'ecv' if ('ecv' in low or 'ec-v' in low) else None)
            if not kind:
                raise ValueError(f"vm_nodes '{name}': cannot tell the kind from the file name, add 'kind: ecv', 'kind: orchestrator', 'kind: vsrx' or 'kind: aoscx'")
        if kind not in VM_KINDS:
            raise ValueError(f"vm_nodes '{name}': kind '{kind}' is not one of {', '.join(VM_KINDS)}")
        cfg['kind'] = kind
        cfg['mgmt'] = str(cfg.get('mgmt', default_mgmt))
        if cfg['mgmt'] not in VM_MGMT_MODES:
            raise ValueError(f"vm_nodes '{name}': mgmt '{cfg['mgmt']}' is not one of {', '.join(VM_MGMT_MODES)}")
        cfg['_index'] = len(nodes) + 1   # order in the file, gives every NAT VM its own private subnet
        nodes[str(name)] = cfg
    return nodes


def vm_slot(label, kind='ecv'):
    """VM NIC slot of an interface label, or None when the label is not valid. mgmt0 / fxp0 is slot 0."""
    if kind == 'vsrx':
        m = re.fullmatch(r'ge-0/0/(\d+)', str(label))
        return int(m.group(1)) + 1 if m else None
    if kind == 'aoscx':
        m = re.fullmatch(r'1/1/([1-9]\d*)', str(label))
        return int(m.group(1)) if m else None
    m = re.fullmatch(r'(wan|lan)(\d+)', str(label))
    if not m:
        return None
    n = int(m.group(2))
    return 2 * n + (1 if m.group(1) == 'wan' else 2)


def vm_label(slot, kind='ecv'):
    if kind == 'vsrx':
        return 'fxp0' if slot == 0 else f'ge-0/0/{slot - 1}'
    if kind == 'aoscx':
        return 'mgmt' if slot == 0 else f'1/1/{slot}'
    if slot == 0:
        return 'mgmt0'
    return f"{'wan' if slot % 2 == 1 else 'lan'}{(slot - 1) // 2}"


def vm_image_path(cfg, image_dir):
    img = str(cfg['image'])
    return img if os.path.isabs(img) else os.path.join(image_dir, img)


def vm_slots(ports, kind='ecv'):
    """Sorted VM NIC slots used by a node's data links (slot 0 = mgmt0 is always there)."""
    return sorted(vm_slot(p, kind) for p in (ports or []))


def vm_env(device, cfg, ports=None):
    ports = list(ports or [])
    kind = VM_KINDS[cfg['kind']]
    nat = cfg.get('mgmt') == 'nat'
    vk = cfg['kind']
    slots = ['0=user' if nat else '0=eth0'] + [f"{vm_slot(p, vk)}=eth{i+1}" for i, p in enumerate(ports)]
    top = max([vm_slot(p, vk) for p in ports] + [2 if kind['data_ports'] else 0])
    env = {
        # label=ethN of the container: same format as PORT_MAP of the Linux nodes (read back by --update)
        'PORT_MAP': ' '.join(f"{p}=eth{i+1}" for i, p in enumerate(ports)),
        'NIC_SLOTS': ' '.join(slots),
        'VM_KIND': cfg['kind'],
        'VCPU': str(cfg.get('vcpu') or (kind['vcpu'] if vk in ('vsrx', 'aoscx') else max(kind['vcpu'], top + 2))),
        'RAM': str(cfg.get('ram') or kind['ram']),
        'MACHINE': str(cfg.get('machine', 'pc')),
    }
    if nat:
        env['SLIRP_NET'] = f"10.0.{cfg.get('_index', 1) + 9}.0/24"
        if cfg.get('hostfwd'):
            env['HOSTFWD'] = ' '.join(str(x) for x in cfg['hostfwd'])
        elif vk == 'vsrx':
            env['HOSTFWD'] = VSRX_HOSTFWD
    if vk == 'aoscx':
        env['DISK_BUS'] = 'ide'
    if vk == 'vsrx':
        # config drive: juniper.conf on a CD-ROM, attached on the first boot only
        env.update({'USER_DATA': '/seed/juniper.conf', 'SEED_NAME': 'juniper.conf', 'SEED_ONCE': '1'})
    for key, var in (('disk_gb', 'DISK_GB'), ('nic_model', 'NIC_MODEL'), ('disk_bus', 'DISK_BUS')):
        if cfg.get(key) is not None:
            env[var] = str(cfg[key])
    return env


def password_hash(password):
    """SHA-512 crypt hash, the form Junos wants in encrypted-password."""
    return subprocess.run(['openssl', 'passwd', '-6', '-stdin'], input=password, check=True,
                          capture_output=True, text=True).stdout.strip()


def seed_vsrx_config(name, cfg, mgmt_net, reset=False):
    """devices/<node>/juniper.conf: the first boot configuration. An existing file is kept."""
    target = os.path.join('devices', name, 'juniper.conf')
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if os.path.isfile(target) and not reset:
        print(f"  {name}: keeping existing juniper.conf")
        return
    address, gateway = 'dhcp;', None
    if cfg['mgmt'] == 'nat':
        base = f"10.0.{cfg.get('_index', 1) + 9}"
        address, gateway = f"address {base}.15/24;", f"{base}.2"
    elif cfg.get('mgmt_ip'):
        ip = ipaddress.ip_address(str(cfg['mgmt_ip']))
        net = next((n for n in (docker_network_subnets(mgmt_net) or []) if ip in n), None)
        if net:
            address = f"address {ip}/{net.prefixlen};"
            info = json.loads(subprocess.check_output(['docker', 'network', 'inspect', mgmt_net]).decode())[0]
            gateway = cfg.get('gateway') or next(
                (c.get('Gateway') for c in info['IPAM']['Config'] if c.get('Gateway')), None)
    pw = password_hash(str(cfg.get('password', VSRX_DEFAULT_PASSWORD)))
    lines = [
        'system {',
        f'    host-name {name.replace("_", "-")};',
        f'    root-authentication {{ encrypted-password "{pw}"; }}',
        '    login {',
        '        user admin {',
        '            class super-user;',
        f'            authentication {{ encrypted-password "{pw}"; }}',
        '        }',
        '    }',
        '    services { ssh; netconf { ssh; } }',
        '    management-instance;',
        '}',
        'interfaces {',
        f'    fxp0 {{ unit 0 {{ family inet {{ {address} }} }} }}',
        '}',
    ]
    if gateway:
        lines += ['routing-instances {',
                  f'    mgmt_junos {{ routing-options {{ static {{ route 0.0.0.0/0 next-hop {gateway}; }} }} }}',
                  '}']
    text = '\n'.join(lines) + '\n'
    if cfg.get('startup_config'):
        with open(cfg['startup_config']) as f:
            text += f.read()
    with open(target, 'w') as f:
        f.write(text)


def vm_first_boot_help(vm_nodes, ports, names, project):
    """Console and interface binding commands for new VM nodes. The EdgeConnect needs its logical
    interfaces tied to the VM NICs once; the setting is stored on the VM disk."""
    for name in names:
        cfg = vm_nodes[name]
        c = (f"$(docker ps -q --filter label=com.docker.compose.project={project} "
             f"--filter label=com.docker.compose.service={name})")
        print(f"🖥  {name} ({cfg['kind']}) first start:")
        print(f"   console: docker exec -it {c} socat -,raw,echo=0,escape=0x1d tcp:127.0.0.1:5000   (Ctrl+] to leave)")
        if cfg['kind'] == 'vsrx':
            print(f"   Boot takes several minutes. Log in as admin / {cfg.get('password', VSRX_DEFAULT_PASSWORD)}")
            print(f"   First boot config: devices/{name}/juniper.conf (no security zones, add your own)")
            if cfg['mgmt'] == 'nat':
                print("   fxp0 is NATed by QEMU; SSH, HTTPS and NETCONF answer on the container IP.")
            for p in (ports or {}).get(name, []):
                print(f"      {p} = VM NIC {vm_slot(p, 'vsrx')}")
            print()
            continue
        if cfg['kind'] == 'aoscx':
            print("   Log in as admin with an empty password, then set a new one.")
            if cfg['mgmt'] == 'nat':
                print("   mgmt gets its address by DHCP from QEMU; SSH and HTTPS answer on the container IP.")
            else:
                print("   Set the mgmt address inside the switch (interface mgmt / ip static ...).")
            for p in (ports or {}).get(name, []):
                print(f"      {p} = VM NIC {vm_slot(p, 'aoscx')}   (run 'no shutdown' on it)")
            print()
            continue
        if cfg['mgmt'] == 'nat':
            print(f"   mgmt0 is NATed by QEMU (DHCP gives {vm_env(name, cfg)['SLIRP_NET'].rsplit('.', 1)[0]}.15, no address to set). "
                  "It reaches the internet and the other VM nodes. Web UI: https://<container IP> on the Docker host.")
        else:
            print("   Its mgmt0 is on the management network. Set its address inside the VM yourself.")
        if cfg['kind'] == 'ecv':
            used = sorted(set([0, 1, 2]) | set(vm_slots((ports or {}).get(name))))
            print("   Log in (admin / admin), then bind the interfaces to the NICs once:")
            print("      enable")
            print("      configure terminal")
            for sl in used:
                print(f"      interface {vm_label(sl)} mac address eth{sl}")
            print("      write memory")
        print()


ENTROPY_SCRIPTS = ('setup_entropy.sh', 'enable_entropy.sh')


def seed_startup_config(device, device_dir, flash_dir, reset):
    """Create flash/startup-config without ever overwriting a saved config."""
    target = os.path.join(flash_dir, 'startup-config')
    legacy = os.path.join(device_dir, 'startup-config')  # old single-file mount location

    if os.path.isfile(target) and not reset:
        print(f"  {device}: keeping existing flash/startup-config")
        return
    if os.path.isfile(target) and reset:
        shutil.copy2(target, target + '.bak')
    if os.path.isfile(legacy) and not reset:
        shutil.copy2(legacy, target)  # migrate, legacy file is left in place as a backup
        print(f"  {device}: migrated legacy startup-config into flash/")
        return
    with open(target, 'w') as f:
        f.write(STARTUP_CONFIG)


def generate_device_files(devices, connections, dry_run, reset_startup=False, linux_nodes=None, ports=None,
                          vm_nodes=None):
    """Build devices/<device>/flash/, which is bind-mounted as a whole onto /mnt/flash.
    ports: device -> ordered interface labels (eth1, eth2 ...). Defaults to the order in the file."""
    volume_paths = {}
    interface_mapping_per_device = defaultdict(list)

    if ports is not None:
        interface_mapping_per_device.update(ports)
    else:
        for conn in connections:
            for dev, intf in conn_ends(conn):
                interface_mapping_per_device[dev].append(intf)

    if dry_run:
        print("📝 Dry-run: would generate device configs.")
        return {}

    os.makedirs('devices', exist_ok=True)

    for device, intfs in interface_mapping_per_device.items():
        if device in (linux_nodes or {}) or device in (vm_nodes or {}):
            continue  # plain Linux container or VM, no cEOS flash/config needed
        device_dir = os.path.join('devices', device)
        flash_dir = os.path.join(device_dir, 'flash')
        os.makedirs(flash_dir, exist_ok=True)

        with open(os.path.join(flash_dir, 'ceos-config'), 'w') as f:
            f.write(f"SERIALNUMBER={device.upper()}-SN\n")
            f.write(f"SYSTEMMACADDR={mac_from_name(device)}\n")
            f.write("TFA_VERSION=2\n")

        mapping = {
            "ManagementIntf": {"eth0": "Management1"},
            "EthernetIntf": {f"eth{i+1}": iface for i, iface in enumerate(intfs)}
        }
        with open(os.path.join(flash_dir, 'EosIntfMapping.json'), 'w') as f:
            json.dump(mapping, f, indent=2)

        seed_startup_config(device, device_dir, flash_dir, reset_startup)

        for name in ENTROPY_SCRIPTS:
            if os.path.isfile(name):
                shutil.copy2(name, os.path.join(flash_dir, name))
            else:
                print(f"⚠️ {name} not found next to the script, not copied to {device}/flash")

        volume_paths[device] = {'flash': os.path.abspath(flash_dir)}

    return volume_paths


def select_ceos_image(auto, dry_run):
    output = subprocess.check_output(['docker', 'images', '--format', '{{.Repository}}:{{.Tag}}']).decode()
    images = [line for line in output.splitlines() if line.startswith('ceos')]
    if not images:
        print("❌ No ceos images found. Please import one and try again.")
        sys.exit(1)

    print("\n📋 Available ceos images:")
    for idx, img in enumerate(images, 1):
        print(f"  {idx}. {img}")

    if auto or dry_run:
        print(f"✅ Auto/Dry-run: would select {images[0]}")
        return images[0]

    while True:
        choice = input("👉 Enter the number of the image you want to use: ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(images):
            return images[int(choice)-1]
        print("⚠️ Invalid choice. Try again.")


def generate_compose(devices, links, mgmt_net, volume_paths, ceos_image, dry_run, linux_nodes=None, connections=None,
                     ports=None, write=True, vm_nodes=None, image_dir=VM_DEFAULT_IMAGE_DIR, vm_mgmt_subnet=None):
    if dry_run:
        print("📝 Dry-run: would generate docker-compose.yml.")
        return

    compose = {'version': '3.7', 'services': {}, 'networks': {mgmt_net: {'external': True}}}

    for idx, link in enumerate(links, 1):
        net_name = link.get('net_name') or f'link{idx:02d}'
        link['net_name'] = net_name
        compose['networks'][net_name] = {
            'driver': 'bridge',
            'ipam': {'config': [{'subnet': str(link["subnet"])}]}
        }
        if link.get('nat'):
            compose['networks'][net_name]['labels'] = {'lab.nat': 'true'}

    for device in devices:
        nets = [mgmt_net] + sorted(link['net_name'] for link in links if device in [d for d, _ in link_ends(link)])
        paths = volume_paths.get(device, {})

        if device in (vm_nodes or {}):
            cfg = vm_nodes[device]
            first = VM_NAT_NET if cfg['mgmt'] == 'nat' else mgmt_net
            nets = [first] + nets[1:]
            if cfg['mgmt'] == 'nat' and VM_NAT_NET not in compose['networks']:
                nat = {'driver': 'bridge'}
                if vm_mgmt_subnet:
                    nat['ipam'] = {'config': [{'subnet': str(vm_mgmt_subnet)}]}
                compose['networks'][VM_NAT_NET] = nat
            if cfg.get('mgmt_ip'):
                # only reserves the address in docker so no other container gets it; nothing is set inside the VM
                vm_nets = {first: {'ipv4_address': str(cfg['mgmt_ip'])}}
                vm_nets.update({n: {} for n in nets[1:]})
            else:
                vm_nets = nets
            compose['services'][device] = {
                'image': cfg.get('container_image', VM_IMAGE),
                'hostname': device,
                'labels': {'lab.kind': 'vm'},
                'devices': ['/dev/kvm:/dev/kvm', '/dev/net/tun:/dev/net/tun'],
                'cap_add': ['NET_ADMIN'],
                'stop_grace_period': '120s',
                'environment': vm_env(device, cfg, (ports or {}).get(device)),
                'volumes': [
                    {'type': 'bind', 'source': vm_image_path(cfg, image_dir), 'target': '/images/base.qcow2',
                     'read_only': True},
                    {'type': 'bind', 'source': os.path.abspath(os.path.join('devices', device, 'data')),
                     'target': '/data'},
                ],
                'networks': vm_nets,
            }
            if cfg['kind'] == 'vsrx':
                compose['services'][device]['volumes'].append(
                    {'type': 'bind', 'source': os.path.abspath(os.path.join('devices', device, 'juniper.conf')),
                     'target': '/seed/juniper.conf', 'read_only': True})
            if cfg.get('publish'):
                # optional host ports, e.g. ['8443:443']; the container forwards them into the VM
                compose['services'][device]['ports'] = [str(x) for x in cfg['publish']]
            continue

        if device in (linux_nodes or {}):
            cfg = linux_nodes[device] or {}
            compose['services'][device] = {
                'image': cfg.get('image', LINUX_DEFAULT_IMAGE),
                'privileged': True,
                'hostname': device,
                'labels': {'lab.kind': 'linux'},
                'environment': linux_env(device, cfg, connections, (ports or {}).get(device)),
                'volumes': [
                    {'type': 'bind', 'source': os.path.abspath(os.path.join('devices', device, 'config')),
                     'target': '/config'},
                ],
                'networks': nets,
            }
            continue

        compose['services'][device] = {
            'image': ceos_image,
            'privileged': True,
            'hostname': device,
            'volumes': [
                {'type': 'bind', 'source': paths.get('flash', ''), 'target': '/mnt/flash'},
            ],
            'environment': {
                'CEOS': '1', 'EOS_PLATFORM': 'ceoslab', 'container': 'docker',
                'ETBA': '1', 'INTFTYPE': 'eth', 'SKIP_ZEROTOUCH_BARRIER_IN_SYSDBINIT': '1'
            },
            'command': (
                '/sbin/init systemd.setenv=INTFTYPE=eth systemd.setenv=ETBA=1 '
                'systemd.setenv=CEOS=1 systemd.setenv=EOS_PLATFORM=ceoslab '
                'systemd.setenv=container=docker systemd.setenv=MAPETH0=1 '
                'systemd.setenv=MGMT_INTF=eth0'
            ),
            'networks': nets
        }

    if write:
        with open('docker-compose.yml', 'w') as f:
            yaml.dump(compose, f, default_flow_style=False, sort_keys=False)
    return compose


def choose_mode(args):
    """'update' keeps the running lab's links and subnets, 'fresh' generates everything again."""
    if args.update and args.fresh:
        print("❌ Use either --update or --fresh, not both.")
        sys.exit(1)
    if not os.path.isfile('docker-compose.yml'):
        if args.update:
            print("❌ --update needs an existing docker-compose.yml in this folder.")
            sys.exit(1)
        return 'fresh'
    if args.fresh:
        return 'fresh'
    if args.update:
        return 'update'
    if args.auto or args.dry_run:
        return 'fresh'      # same behaviour as before, ask for --update explicitly
    print("\n📄 A docker-compose.yml already exists in this folder.")
    print("  [U] Update it in place: keep the existing links and subnets, change only what differs (default)")
    print("  [F] Fresh: generate everything again (new subnets, meant for a lab that is stopped or deleted)")
    print("  [C] Cancel")
    while True:
        choice = input("👉 Choose [U/f/c]: ").strip().lower() or 'u'
        if choice in ('u', 'update'):
            return 'update'
        if choice in ('f', 'fresh'):
            return 'fresh'
        if choice in ('c', 'cancel'):
            sys.exit(0)


def lab_project_name():
    return re.sub(r'[^a-z0-9_-]', '', os.path.basename(os.getcwd()).lower())


def print_nat_help(links):
    """Tell how to configure the device end of every NAT link. The container interface is under the control of
    the device, so the address is set inside it (cEOS: no switchport + ip address, or keep it a switch port)."""
    nats = [l for l in links if l.get('nat')]
    if not nats:
        return
    print("🌐 NAT links (docker bridge, the Docker host translates to the outside):")
    for l in nats:
        net = ipaddress.ip_network(str(l['subnet']))
        gw, first = net.network_address + 1, net.network_address + 2
        print(f"   {l['device1']} {l['intf1']}: {net}, gateway {gw} (the Docker host). Docker gives the container {first}.")
        print(f"      routed port:  no switchport / ip address {first}/{net.prefixlen}, default route via {gw}")
        print(f"      Traffic from this {net} is translated by Docker. Traffic from other subnets that is routed through this")
        print("      port is not, add on the Docker host: iptables -t nat -A POSTROUTING -s <subnet> -j MASQUERADE")
        print("      and a return route to that subnet via " + str(first) + ", or keep the addresses inside this subnet.")
    print()


def print_apply_commands(recreate, gone, removed, old_services=None, linux_nodes=None, vm_nodes=None):
    project = lab_project_name()
    old_services = old_services or {}
    # running Linux nodes whose settings are not on disk yet (started before the /config mount existed):
    # their pvlan settings are saved by hand once, before the node is recreated
    legacy = [d for d in recreate if d in (linux_nodes or {}) and d in old_services
              and not os.path.isfile(os.path.join('devices', d, 'config', 'pvlan.conf'))]
    step = 1
    if legacy:
        print("👉 Step 1: save the pvlan settings of these running Linux nodes (needed once, no saved config on the host yet):")
        for d in legacy:
            c = f'$(docker ps -q --filter label=com.docker.compose.project={project} --filter label=com.docker.compose.service={d})'
            print(f"   c={c}; docker cp pvlan-sw/pvlan $c:/root/pvlan && docker exec $c sh -c 'chmod +x /root/pvlan && /root/pvlan save'"
                  f" && docker cp $c:/config/pvlan.conf devices/{d}/config/pvlan.conf")
        step = 2
        print(f"\n👉 Step {step}: apply the changes to the running lab:")
    else:
        print("👉 Apply the changes to the running lab:")
    print("   docker-compose up -d --remove-orphans" + (" --force-recreate " + " ".join(recreate) if recreate else ""))
    if recreate:
        print("   Devices listed above are recreated: cEOS keeps its saved config (run 'write memory' first),")
        print("   Linux nodes restore their pvlan settings (vlans, vrfs, IPs, tags) from devices/<node>/config.")
        print("   All other devices keep running untouched.")
        if any(d in (linux_nodes or {}) for d in recreate):
            print("   Rebuild the pvlan-sw image first if you have not since the save/restore feature was added.")
        if any(d in (vm_nodes or {}) for d in recreate):
            print("   VM nodes keep their disk (devices/<node>/data). Save the VM configuration first ('write memory');")
            print("   the guest is asked to shut down and Docker waits up to 2 minutes before it stops it.")
    if removed:
        print("\n🧹 Afterwards remove the networks of the deleted links (optional):")
        for o in removed:
            print(f"   docker network rm {project}_{o['net_name']}")
    print()


def main():
    args = parse_args()
    setup_logging(args.verbose)

    if not os.path.isfile(args.topology):
        print(f"❌ Topology file '{args.topology}' does not exist.")
        sys.exit(1)

    with open(args.topology) as f:
        topo = yaml.safe_load(f)

    try:
        validate_topology(topo)
    except Exception as e:
        print(f"❌ Invalid topology file: {e}")
        sys.exit(1)

    base_subnet = ipaddress.ip_network(topo.get('subnet_pool', str(DEFAULT_SUBNET_POOL)))
    connections = topo['connections']
    confirm_shared_interfaces(connections, allow=args.allow_overlap, auto=args.auto, dry_run=args.dry_run)
    groups = group_connections(connections)

    mgmt_net, _ = ensure_or_select_mgmt_network(args.topology, auto=args.auto, dry_run=args.dry_run, parent=args.parent)

    mode = choose_mode(args)
    existing_docker_subnets = get_existing_docker_subnets()
    linux_nodes = normalize_linux_nodes(topo)
    vm_nodes = normalize_vm_nodes(topo)
    check_vm_mgmt_ips(vm_nodes, mgmt_net)
    image_dir = str(topo.get('image_dir', VM_DEFAULT_IMAGE_DIR))
    seen = {d for c in connections for d, _ in conn_ends(c)}
    for name in [n for n in linux_nodes if n not in seen]:
        print(f"⚠️  linux node '{name}' has no connection, it is left out. Add a link to it to create it.")
        del linux_nodes[name]
    old_links = old_services = None
    removed = []

    if mode == 'update':
        try:
            old_links, old_services, old_mgmt = load_lab_state()
        except Exception as e:
            print(f"❌ Cannot read the current lab from docker-compose.yml: {e}")
            print("   Use --fresh to generate everything from scratch.")
            sys.exit(1)
        if old_mgmt and old_mgmt != mgmt_net:
            print(f"❌ The management network changed ({old_mgmt} -> {mgmt_net}). Use --fresh.")
            sys.exit(1)
        try:
            links, removed = plan_update(old_links, groups, base_subnet, existing_docker_subnets)
        except ValueError as e:
            print(f"❌ {e}")
            sys.exit(1)
    else:
        used_subnets = set()
        links = []
        for idx, grp in enumerate(groups, 1):
            subnet = next_subnet(used_subnets, existing_docker_subnets, base_subnet)
            link = {'net_name': link_net_name(idx), 'subnet': subnet}
            link.update(segment_fields(grp))
            links.append(link)

    devices = {}
    for link in links:
        for dev, intf in link_ends(link):
            devices.setdefault(dev, set()).add(intf)
    for d in vm_nodes:
        devices.setdefault(d, set())          # an Orchestrator has no data links but still exists
    ports = ports_per_device(links)

    if linux_nodes:
        print("\n🐧 Linux nodes: " + ", ".join(linux_nodes))
    if vm_nodes:
        print("\n🖥  VM nodes: " + ", ".join(f"{n} ({c['kind']})" for n, c in vm_nodes.items()))
        for n, c in vm_nodes.items():
            path = vm_image_path(c, image_dir)
            if not os.path.isfile(path):
                if args.dry_run:
                    print(f"⚠️  {n}: image file {path} not found (dry-run, continuing)")
                else:
                    print(f"❌ {n}: image file {path} not found. Put the qcow2 there or set 'image_dir' in the topology file.")
                    sys.exit(1)
    ceos_image = None
    if any(d not in linux_nodes and d not in vm_nodes for d in devices):
        old_ceos = [svc['image'] for svc in (old_services or {}).values()
                    if (svc.get('labels') or {}).get('lab.kind') not in ('linux', 'vm') and svc.get('image')]
        if old_ceos:
            ceos_image = old_ceos[0]
            print(f"\n✅ Keeping the cEOS image of the running lab: {ceos_image}")
        else:
            ceos_image = select_ceos_image(auto=args.auto, dry_run=args.dry_run)

    recreate = []
    if mode == 'update':
        preview_paths = {d: {'flash': os.path.abspath(os.path.join('devices', d, 'flash'))} for d in devices}
        preview = generate_compose(devices, [dict(l) for l in links], mgmt_net, preview_paths, ceos_image,
                                   dry_run=False, linux_nodes=linux_nodes, connections=connections,
                                   ports=ports, write=False, vm_nodes=vm_nodes, image_dir=image_dir,
                                   vm_mgmt_subnet=topo.get("vm_mgmt_subnet"))
        recreate, gone = print_update_plan(links, removed, old_links, old_services, preview['services'],
                                           vm_nodes=vm_nodes)

    if args.dry_run:
        print("\n📝 Dry-run completed successfully, nothing was written.")
        return

    volume_paths = generate_device_files(devices, connections, dry_run=False,
                                         reset_startup=args.reset_startup, linux_nodes=linux_nodes, ports=ports,
                                         vm_nodes=vm_nodes)
    for d in devices:
        if d in linux_nodes:
            os.makedirs(os.path.join('devices', d, 'config'), exist_ok=True)
        if d in vm_nodes:
            os.makedirs(os.path.join('devices', d, 'data'), exist_ok=True)
            if vm_nodes[d]['kind'] == 'vsrx':
                seed_vsrx_config(d, vm_nodes[d], mgmt_net)
    generate_compose(devices, links, mgmt_net, volume_paths, ceos_image, dry_run=False,
                     vm_mgmt_subnet=topo.get('vm_mgmt_subnet'),
                     linux_nodes=linux_nodes, connections=connections, ports=ports,
                     vm_nodes=vm_nodes, image_dir=image_dir)

    print("\n✅ docker-compose.yml generated successfully. 🎉\n")
    write_groups_file(normalize_groups(topo), devices)
    print_nat_help(links)
    new_vms = [n for n in vm_nodes if n not in (old_services or {})]
    if new_vms:
        vm_first_boot_help(vm_nodes, ports, new_vms, lab_project_name())
    if mode == 'update':
        print_apply_commands(recreate, gone, removed, old_services, linux_nodes, vm_nodes)
        return
    print("👉 To start your lab:\n   docker-compose up -d\n\n👉 To tear it down:\n   docker-compose down\n")
    show = input("👀 Would you like to see the contents of docker-compose.yml? [y/N]: ").strip().lower()
    if show == 'y':
        with open('docker-compose.yml') as f:
            print("\n" + f.read())


if __name__ == "__main__":
    main()
