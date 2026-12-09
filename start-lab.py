#!/usr/bin/env python3

import argparse
import os, subprocess, sys, signal, threading, time, re, shutil, socket, json
from shutil import which

# === COLORS ===
class Colors:
    RED = '\033[91m'
    GREEN = '\033[92m'
    YELLOW = '\033[93m'
    BLUE = '\033[94m'
    CYAN = '\033[96m'
    RESET = '\033[0m'
    BOLD = '\033[1m'

def cprint(text, color=Colors.RESET):
    print(f"{color}{text}{Colors.RESET}")

def cprint_centered(text, color=Colors.RESET, fill=' '):
    columns = shutil.get_terminal_size((80, 20)).columns
    line = text.center(columns, fill)
    cprint(line, color)

# === TMUX ===

def tmux_panes_running_for_container(container):
    """
    Return True if there is already a tmux pane running docker exec for this container.
    """
    result = subprocess.run(
        ['tmux', 'list-panes', '-a', '-F', '#{pane_current_command} #{pane_start_command}'],
        capture_output=True, text=True
    )
    for line in result.stdout.splitlines():
        if container in line and 'docker' in line:
            return True
    return False

# === SPINNER ===
def spinner(msg, stop_event):
    symbols = ['⏳', '⌛', '🕒', '🕓', '🕔', '🕕']
    i = 0
    while not stop_event.is_set():
        print(f"\r{msg} {symbols[i % len(symbols)]}", end='', flush=True)
        i += 1
        time.sleep(0.2)
    print('\r', end='', flush=True)

def run_with_spinner(cmd, msg):
    stop_event = threading.Event()
    t = threading.Thread(target=spinner, args=(msg, stop_event))
    t.start()
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    stop_event.set()
    t.join()

signal.signal(signal.SIGINT, lambda s,f: print("\n⚠️ Use menu to quit. Press 'q'."))

# === UTILS ===
def get_project_name():
    return os.path.basename(os.getcwd())

def list_containers(project):
    result = subprocess.run(['docker', 'ps', '-a', '--filter', f'name={project}', '--format', '{{.Names}}'],
                            capture_output=True, text=True)
    return result.stdout.strip().splitlines()

def container_is_running(container):
    result = subprocess.run(['docker', 'inspect', '-f', '{{.State.Running}}', container],
                            capture_output=True, text=True)
    return result.stdout.strip() == 'true'

def any_container_running(project):
    containers = list_containers(project)
    for c in containers:
        if container_is_running(c):
            return True
    return False

def detect_methods():
    m = []
    if which('tmux'): m.append('tmux')
    m.append('inline')
    return m

# === DOCKER ACTIONS ===
def start_lab():
    if not os.path.exists('docker-compose.yml'):
        cprint("\n❌ docker-compose.yml not found!", Colors.RED)
        return
    project = get_project_name()
    running = [c for c in list_containers(project) if container_is_running(c)]
    if running:
        cprint_centered("✅ Lab is already running!", Colors.GREEN, fill='-')
        for c in running:
            print(f"   🔷 {c}")
        print("ℹ️ Use the menu to connect or stop the lab.")
        return
    run_with_spinner(['docker-compose', 'up', '-d'], "🚀 Starting lab…")
    cprint("✅ Lab started.", Colors.GREEN)


def start_lab_containers():
    project = get_project_name()
    all_containers = list_containers(project)
    if not all_containers:
        cprint_centered("⚠️ No containers exist. Please use 'Start lab (fresh)' instead.", Colors.YELLOW, fill='-')
        return
    stopped = [c for c in all_containers if not container_is_running(c)]
    if not stopped:
        cprint_centered("ℹ️ All containers already running!", Colors.GREEN, fill='-')
        return
    for c in stopped:
        run_with_spinner(['docker', 'start', c], f"🚀 Starting {c}…")
    cprint("✅ All stopped containers started.", Colors.GREEN)

def stop_containers_parallel(containers):
    """Stop all containers at the same time. The wait is then the slowest container (a VM node waits for its
    guest to power off, up to 2 minutes) instead of the sum of all of them."""
    def stop_one(c):
        subprocess.run(['docker', 'stop', c], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    msg = f"🛑 Stopping {len(containers)} containers (VM nodes can take up to 2 minutes)…"
    stop_event = threading.Event()
    spin = threading.Thread(target=spinner, args=(msg, stop_event))
    spin.start()
    workers = [threading.Thread(target=stop_one, args=(c,)) for c in containers]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    stop_event.set()
    spin.join()

def stop_lab_containers():
    project = get_project_name()
    running = [c for c in list_containers(project) if container_is_running(c)]
    if not running:
        cprint_centered("🛑 Lab is already stopped", Colors.YELLOW, fill='-')
        print("👉 You can start the lab from the main menu if you want to bring it up.\n")
        return
    stop_containers_parallel(running)
    cprint("✅ All lab containers stopped (but not removed).", Colors.GREEN)


def delete_lab():
    project = get_project_name()

    if not os.path.exists('docker-compose.yml'):
        cprint("\n❌ docker-compose.yml not found!", Colors.RED)
        return

    containers = list_containers(project)
    if not containers:
        cprint_centered("ℹ️ No lab found to delete!", Colors.YELLOW, fill='-')
        return

    run_with_spinner(['docker-compose', 'down'], "🗑️ Deleting lab…")
    cprint("✅ Lab deleted (containers & networks removed).", Colors.GREEN)

def restart_container(container):
    run_with_spinner(['docker', 'restart', container], f"🔄 Restarting {container}…")
    cprint(f"✅ {container} restarted.", Colors.GREEN)

def start_container(container):
    project = get_project_name()
    containers = list_containers(project)
    #print(f"Project name {project}")
    #print(f"Project Name {containers}")
    if not containers:
        cprint("\nℹ️ No containers found.", Colors.BOLD)
        return
    run_with_spinner(['docker', 'start', container], f"🚀 Starting {container}…")
    cprint(f"✅ {container} started.", Colors.GREEN)

def stop_container(container):
    run_with_spinner(['docker', 'stop', container], f"🛑 Stopping {container}…")
    cprint(f"✅ {container} stopped.", Colors.GREEN)

# === STATUS ===
def lab_status():
    project = get_project_name()
    containers = list_containers(project)
    if not containers:
        cprint("\nℹ️ No containers found.", Colors.BOLD)
        return
    cprint_centered(f"🧩 Lab Name: {project}", Colors.YELLOW, fill='-')
    print("📊 Lab Status:")
    for c in containers:
        status = "🟢 running" if container_is_running(c) else "🔴 stopped"
        print(f"  {c} — {status}")

# === DEVICE LIST: sorting, grouping and filtering for the menus ===
# The default order is the one docker prints, as before (it suits spine and leaf labs). Press s in a menu to
# sort by name, type, site (the part of the name before the first - or _) or status. When the topology has a
# 'groups' section, generate-lab.py writes lab-groups.json and that grouping becomes the default.
GROUPS_FILE = 'lab-groups.json'
SORT_LABELS = {
    'default': 'lab order',
    'name': 'name',
    'type': 'type (cEOS, Linux, VM)',
    'site': 'site (name prefix)',
    'status': 'status',
    'group': 'topology groups',
}

def natural_key(text):
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r'(\d+)', text)]

def site_of(name):
    m = re.match(r'^([^-_]+)[-_]', name)
    return m.group(1) if m else name

def device_name_from_container(container, project):
    """Fallback when the compose service label is missing: lab1-silverpeak-SDWAN-ORCH-1 -> SDWAN-ORCH."""
    name = re.sub(rf'^{re.escape(project)}[-_]', '', container)
    return re.sub(r'[-_]\d+$', '', name)

def lab_devices(project):
    """One docker call for the whole list: [{'container', 'name', 'kind', 'running'}] in docker order.
    kind is the lab.kind label: 'vm', 'linux' or '' (cEOS)."""
    fmt = '{{.Names}}\t{{.Label "com.docker.compose.service"}}\t{{.Label "lab.kind"}}\t{{.State}}'
    out = subprocess.run(['docker', 'ps', '-a', '--filter', f'name={project}', '--format', fmt],
                         capture_output=True, text=True).stdout
    devices = []
    for line in out.splitlines():
        parts = line.split('\t')
        if len(parts) < 4 or not parts[0]:
            continue
        running = parts[3] == 'running' if parts[3] else container_is_running(parts[0])
        devices.append({'container': parts[0], 'kind': parts[2], 'running': running,
                        'name': parts[1] or device_name_from_container(parts[0], project)})
    return devices

def load_groups():
    """[(group name, [device names])] from lab-groups.json, or [] when the topology has no groups."""
    try:
        with open(GROUPS_FILE) as f:
            data = json.load(f)
        return [(g['name'], list(g['devices'])) for g in data.get('groups', [])]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []

def build_view(devices, mode, groups, flt=''):
    """[(section title or None, [devices])]. Sections without devices are left out."""
    if flt:
        devices = [d for d in devices if flt in d['name'].lower() or flt in d['container'].lower()]
    by_name = lambda items: sorted(items, key=lambda d: natural_key(d['name']))
    if mode == 'name':
        return [(None, by_name(devices))]
    if mode == 'type':
        kinds = [('', 'cEOS switches'), ('linux', 'Linux hosts'), ('vm', 'VM nodes')]
        known = {k for k, _ in kinds}
        sections = [(t, by_name([d for d in devices if d['kind'] == k])) for k, t in kinds]
        sections.append(('Other', by_name([d for d in devices if d['kind'] not in known])))
    elif mode == 'status':
        sections = [('Running', by_name([d for d in devices if d['running']])),
                    ('Stopped', by_name([d for d in devices if not d['running']]))]
    elif mode == 'site':
        count = {}
        for d in devices:
            count[site_of(d['name'])] = count.get(site_of(d['name']), 0) + 1
        keys = sorted((k for k, n in count.items() if n > 1), key=natural_key)
        sections = [(k, by_name([d for d in devices if site_of(d['name']) == k])) for k in keys]
        sections.append(('Other', by_name([d for d in devices if count[site_of(d['name'])] == 1])))
    elif mode == 'group':
        index = {d['name']: d for d in devices}
        listed = {m for _, members in groups for m in members}
        sections = [(g, [index[m] for m in members if m in index]) for g, members in groups]
        sections.append(('Other', [d for d in devices if d['name'] not in listed]))
    else:
        return [(None, devices)]
    return [(f"{title} ({len(items)})", items) for title, items in sections if items]

def device_menu(project, title, all_text, on_device, on_many, on_back=None, back_text="Back"):
    """Numbered device list with sort (s), whole section (g), filter (/text) and an 'all' action.
    on_device(container) runs for one number, on_many([containers]) for 'a' and 'g'."""
    groups = load_groups()
    modes = ['default', 'name', 'type', 'site', 'status'] + (['group'] if groups else [])
    mode = 'group' if groups else 'default'
    flt = ''
    while True:
        devices = lab_devices(project)
        if not devices:
            print("❌ No containers found.")
            return
        sections = build_view(devices, mode, groups, flt)
        shown = [d for _, items in sections for d in items]
        has_sections = any(h for h, _ in sections)
        print(f"\n{title}")
        n = 0
        for header, items in sections:
            if header:
                cprint(f"\n  > {header}", Colors.CYAN)
            for d in items:
                n += 1
                status = "🟢 (running)" if d['running'] else "🔴 (stopped)"
                print(f"  {n}. {d['container']} {status}")
        if not shown:
            cprint(f"  (nothing matches the filter '{flt}')", Colors.YELLOW)
        print(f"\n  Sort: {SORT_LABELS[mode]}" + (f"    Filter: {flt}" if flt else ""))
        print("  s. Change the sort order")
        if has_sections:
            print("  g. Pick a whole section")
        print("  /text. Filter by name ('/' alone clears the filter)")
        print(f"  a. {all_text}" + (f" ({len(shown)} shown)" if flt else ""))
        print(f"  q. {back_text}")
        raw = input("👉 Enter number, 'a', 's', 'g', '/text' or 'q': ").strip()
        choice = raw.lower()
        if choice == 'q':
            if on_back:
                on_back()
            return
        elif choice == 'a':
            if shown:
                on_many([d['container'] for d in shown])
        elif choice == 's':
            mode = modes[(modes.index(mode) + 1) % len(modes)]
        elif choice == 'g' and has_sections:
            named = [(h, items) for h, items in sections if h]
            print("\n📂 Sections:")
            for idx, (h, _) in enumerate(named, 1):
                print(f"  {idx}. {h}")
            pick = input("👉 Section number (Enter to cancel): ").strip()
            if pick.isdigit() and 1 <= int(pick) <= len(named):
                on_many([d['container'] for d in named[int(pick) - 1][1]])
        elif raw.startswith('/'):
            flt = raw[1:].strip().lower()
        elif choice.isdigit() and 1 <= int(choice) <= len(shown):
            on_device(shown[int(choice) - 1]['container'])
        else:
            cprint("\n⚠️ Invalid choice", Colors.YELLOW)

# === CONTROL PANEL ===
def lab_control_panel():
    project = get_project_name()
    if not list_containers(project):
        cprint_centered("ℹ️ No containers to control", Colors.YELLOW, fill='-')
        return

    def restart_many(containers):
        for c in containers:
            restart_container(c)

    device_menu(project, "📋 Containers:", "🔄 Restart ALL", container_action, restart_many,
                back_text="🔙 Back")

# === CONNECT ===
def connect_to_lab(method=None):
    project = get_project_name()

    if not any_container_running(project):
        cprint_centered("⚠️ No running containers found! Start the lab first.", Colors.YELLOW, fill='-')
        return
    
    methods = detect_methods()
    if method is None:
        method = choose_method(methods)
        if not method:
            return
    if method == 'tmux' and 'TMUX' not in os.environ:
        start_tmux_session(project)
        return
    if method == 'tmux':
        show_tmux_cheat_sheet()
    container_menu(method, project)

def choose_method(methods):
    print("\n📋 Choose terminal method:")
    for idx, m in enumerate(methods, 1):
        print(f"  {idx}. {m}")
    print("  q. Back")
    while True:
        choice = input("👉 Your choice [number or 'q']: ").strip().lower()
        if choice == 'q':
            return None
        elif choice.isdigit() and 1 <= int(choice) <= len(methods):
            return methods[int(choice)-1]
        print("⚠️ Invalid choice.")

def start_tmux_session(project):
    result = subprocess.run(['tmux', 'ls'], capture_output=True, text=True)
    if project in result.stdout:
        subprocess.run(['tmux', 'attach-session', '-t', project])
    else:
        subprocess.Popen([
            'tmux', 'new-session', '-s', project,
            f'python3 {sys.argv[0]} --method tmux --action connect'
        ]).wait()

def container_menu(method, project):
    def connect_many(containers):
        for c in containers:
            if not container_is_running(c):
                cprint(f"⚠️ {c} is stopped - skipped.", Colors.YELLOW)
                continue
            if method == 'tmux' and tmux_panes_running_for_container(c):
                cprint(f"🔷 Already connected to {c} - skipping.", Colors.YELLOW)
                continue
            connect(c, method, project)

    def close_tmux():
        if method == 'tmux' and 'TMUX' in os.environ:
            cprint("\n🛑 Closing tmux session…", Colors.YELLOW)
            subprocess.run(['tmux', 'kill-session', '-t', project])

    device_menu(project, "📋 Available containers:", "Connect to ALL", container_action, connect_many,
                on_back=close_tmux, back_text="Back & close tmux (if any)")

def container_action(container):
    is_vm = container_kind(container) == 'vm'
    while True:
        is_running = container_is_running(container)
        print(f"\n📋 Actions for {container}:")
        if is_running:
            print("  1. 🔗 Connect")
            print("  2. 🔄 Restart")
            print("  3. 🛑 Stop")
            if is_vm:
                shown = "  (relay running)" if container in VNC_PROXIES else ""
                print(f"  4. 🖥  Graphical console (VNC){shown}")
        else:
            print("  1. 🔗 Connect (unavailable — stopped)")
            print("  2. 🔄 Restart")
            print("  3. 🚀 Start")
        print("  q. Back")
        choice = input("👉 Your choice: ").strip().lower()
        if choice == '1' and is_running:
            connect(container, 'inline', get_project_name())
        elif choice == '2':
            restart_container(container)
        elif choice == '3':
            if is_running:
                stop_container(container)
            else:
                start_container(container)
        elif choice == '4' and is_running and is_vm:
            vnc_console(container)
        elif choice == 'x' and container in VNC_PROXIES:
            stop_vnc_proxy(container)
            cprint("✅ Screen relay stopped.", Colors.GREEN)
        elif choice == 'q':
            return
        else:
            cprint("\n⚠️ Invalid choice", Colors.YELLOW)

VM_CONSOLE = 'socat -,raw,echo=0,escape=0x1d tcp:127.0.0.1:5000'

# === VM SCREEN (VNC) ===
# The qemu-node container serves the VM screen on a unix socket (/tmp/vnc.sock) inside the container, so
# nothing is exposed by Docker. A small relay in this script listens on a TCP port of the Docker host and pipes
# every connection into that socket with 'docker exec'. It runs as long as this script runs.
VNC_SOCKET = '/tmp/vnc.sock'
VNC_PROXIES = {}      # container -> {'port': int, 'bind': str, 'server': socket}

def _vnc_relay(conn, container):
    p = subprocess.Popen(['docker', 'exec', '-i', container, 'socat', '-', f'UNIX-CONNECT:{VNC_SOCKET}'],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def to_vm():
        try:
            while True:
                data = conn.recv(65536)
                if not data:
                    break
                p.stdin.write(data)
                p.stdin.flush()
        except (OSError, ValueError):
            pass
        finally:
            try:
                p.stdin.close()
            except OSError:
                pass

    threading.Thread(target=to_vm, daemon=True).start()
    try:
        while True:
            data = os.read(p.stdout.fileno(), 65536)
            if not data:
                break
            conn.sendall(data)
    except OSError:
        pass
    finally:
        try:
            conn.close()
        except OSError:
            pass
        p.terminate()

def start_vnc_proxy(container, bind):
    """Listen on the first free TCP port from 5900 up and relay it to the VM screen. Returns the port."""
    server = None
    for port in range(5900, 5960):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind((bind, port))
        except OSError:
            srv.close()
            continue
        server = srv
        break
    if server is None:
        raise OSError("no free port between 5900 and 5959")
    server.listen(5)

    def serve():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=_vnc_relay, args=(conn, container), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    VNC_PROXIES[container] = {'port': port, 'bind': bind, 'server': server}
    return port

def stop_vnc_proxy(container):
    info = VNC_PROXIES.pop(container, None)
    if info:
        try:
            info['server'].shutdown(socket.SHUT_RDWR)      # wakes up the accept() of the listener thread
        except OSError:
            pass
        info['server'].close()

def host_address():
    try:
        out = subprocess.run(['hostname', '-I'], capture_output=True, text=True).stdout.split()
        if out:
            return out[0]
    except OSError:
        pass
    return socket.gethostname()

def vnc_console(container):
    """The graphical console of a VM node, for images that only show their login on the screen."""
    ok = subprocess.run(['docker', 'exec', container, 'test', '-S', VNC_SOCKET],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    if not ok:
        cprint("\n❌ This VM has no screen socket. Rebuild the qemu-node image (docker build -t qemu-node qemu-node)", Colors.RED)
        cprint("   and recreate the VM (docker-compose up -d --force-recreate <node>). Save its configuration first.", Colors.RED)
        return
    info = VNC_PROXIES.get(container)
    if info is None:
        answer = input("👉 Listen on all interfaces, to connect from another computer? [y/N] "
                       "(N = only this host, use an ssh tunnel): ").strip().lower()
        bind = '0.0.0.0' if answer in ('y', 'yes') else '127.0.0.1'
        try:
            start_vnc_proxy(container, bind)
        except OSError as e:
            cprint(f"\n❌ Cannot start the screen relay: {e}", Colors.RED)
            return
        info = VNC_PROXIES[container]
    port, bind = info['port'], info['bind']
    cprint(f"\n🖥  Screen of {container} (no password, the VM login is the protection):", Colors.GREEN)
    if bind == '0.0.0.0':
        print(f"   Open a VNC client on  {host_address()}:{port}   (macOS: Finder, Go, Connect to Server, vnc://{host_address()}:{port})")
    else:
        user = os.environ.get('USER') or 'root'
        print(f"   On your computer run:  ssh -L {port}:127.0.0.1:{port} {user}@{host_address()}")
        print(f"   then open a VNC client on  127.0.0.1:{port}   (macOS: vnc://127.0.0.1:{port})")
    print("   The relay stays up while this menu is open. Type x in the container menu to stop it.")

def container_kind(container):
    """The lab.kind label: 'vm', 'linux' or empty (cEOS)."""
    return subprocess.run(['docker', 'inspect', '-f', '{{index .Config.Labels "lab.kind"}}', container],
                          capture_output=True, text=True).stdout.strip()

def container_shell(container):
    """Command to run inside the container: the EOS CLI for cEOS, a shell for plain Linux nodes
    (label lab.kind=linux), the serial console of the VM for Silver Peak nodes (label lab.kind=vm)."""
    out = container_kind(container)
    if out == 'vm':
        return VM_CONSOLE
    return 'sh' if out == 'linux' else 'Cli'

def connect(container, method, project):
    shell = container_shell(container)
    if shell == VM_CONSOLE:
        cprint("ℹ️  VM serial console. Press Enter to get the login prompt, Ctrl+] to leave.", Colors.YELLOW)
        cprint("   Nothing appears? Some images show their login only on the screen: use the graphical console "
               "(lab menu, the container, option 4).", Colors.YELLOW)
    if method == 'tmux':
        subprocess.Popen(['tmux', 'split-window', '-v', f"docker exec -it {container} {shell}"])
        subprocess.Popen(['tmux', 'select-layout', 'tiled'])
    else:
        subprocess.run(['docker', 'exec', '-it', container] + shell.split())

def show_tmux_cheat_sheet():
    sheet = "\n🎹 Tmux Cheat Sheet\n" + "-"*30 + """
🪄 Prefix: Ctrl+b
🔷 Navigate Panes: Prefix + arrows
🔷 Split Horizontally: Prefix + "
🔷 Split Vertically: Prefix + %
🔷 Zoom Pane: Prefix + z
🔷 Cycle Layouts: Prefix + Space
🔷 Detach: Prefix + d
"""
    print(sheet)
    with open("tmux-cheatsheet.txt", "w") as f:
        f.write(re.sub(r'\x1B\[[0-?]*[ -/]*[@-~]', '', sheet))
    print("📄 Cheat sheet saved to tmux-cheatsheet.txt")


# === NETWORK TOOLS ===
def lab_network_tools():
    lab = get_project_name()
    bridges = list_lab_bridges(lab)
    if not bridges:
        cprint_centered("⚠️ No bridges found for this lab ⚠️", Colors.YELLOW, fill='-')
        return
    while True:
        print("\n📡 Lab Network Tools")
        print("  1. Enable LLDP on bridges")
        print("  2. Set MTU on ve* interfaces")
        print("  3. Report MTU on ve* interfaces")
        print("  q. Back")
        choice = input("👉 Your choice: ").strip().lower()
        if choice == '1':
            fix_lldp(bridges)
        elif choice == '2':
            mtu = input("👉 Enter MTU (e.g., 9214): ").strip()
            if mtu.isdigit():
                set_mtu(bridges, mtu)
            else:
                cprint("\n⚠️ Invalid MTU", Colors.YELLOW)
        elif choice == '3':
            report_mtu(bridges)
        elif choice == 'q':
            return
        else:
            cprint("\n⚠️ Invalid choice.", Colors.YELLOW)

def list_lab_bridges(lab):
    output = subprocess.check_output(["docker", "network", "ls"]).decode()
    pattern = r'{}_(?!default\b)\S+'.format(lab)
    lab_items = re.findall(pattern, output)
    bridges = []
    for line in output.splitlines():
        for item in lab_items:
            if item in line:
                bridges.append(line.split()[0])
    return bridges

def fix_lldp(bridges):
    for b in bridges:
        print(f"🔷 Enabling LLDP on br-{b}")
        subprocess.run(f"echo 16384 > /sys/class/net/br-{b}/bridge/group_fwd_mask", shell=True)

def set_mtu(bridges, mtu_size):
    for b in bridges:
        out = subprocess.check_output(f"brctl show br-{b}", shell=True).decode()
        for line in out.splitlines():
            matches = re.findall(r've\w+', line)
            for iface in matches:
                print(f"🔷 Setting MTU {mtu_size} on {iface}")
                subprocess.run(["ip", "link", "set", "dev", iface, "mtu", str(mtu_size)])

def report_mtu(bridges):
    """
    Report the current MTU for all ve* interfaces on the lab's bridges.
    """
    cprint_centered("📋 Current MTU Settings", Colors.CYAN, fill='=')
    for b in bridges:
        cprint(f"\n🔷 Bridge: br-{b}", Colors.BOLD)
        try:
            output = subprocess.check_output(f"brctl show br-{b}", shell=True).decode()
            for line in output.splitlines():
                matches = re.findall(r'(ve\w+)', line)
                for iface in matches:
                    mtu = get_interface_mtu(iface)
                    print(f"   {iface}: {mtu}")
        except subprocess.CalledProcessError as e:
            cprint(f"⚠️ Failed to inspect bridge br-{b}: {e}", Colors.RED)

def get_interface_mtu(interface):
    """
    Get the MTU of a given interface.
    """
    try:
        output = subprocess.check_output(
            ["ip", "-o", "link", "show", interface],
            text=True
        )
        m = re.search(r"mtu (\d+)", output)
        if m:
            return m.group(1)
        return "unknown"
    except subprocess.CalledProcessError:
        return "unknown"

# === MAIN ===
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument('--method', choices=['tmux', 'inline'])
    parser.add_argument('--action', choices=['connect'])
    args = parser.parse_args()

    if args.action == 'connect' and args.method == 'tmux':
        connect_to_lab(method='tmux')
    else:
        while True:
            print("\n📋 What would you like to do?")
            print("  1. 🚀 Fresh Start lab (docker-compose up -d ) Fresh Start")
            print("  2. 🚀 Start lab (existing containers only)")
            print("  3. 🔗 Connect to containers")
            print("  4. ⏸️ Stop lab (containers only)")
            print("  5. 🗑️ Delete lab (docker-compose down) Will Clean Everything")
            print("  6. 🔄 Lab control panel (restart/shutdown containers)")
            print("  7. 📊 Lab status")
            print("  8. ⚙️ Lab network tools (LLDP & MTU)")
            print("  q. ❌ Quit")
            choice = input("👉 Your choice: ").strip().lower()
            if choice == '1':
                start_lab()
            elif choice == '2':
                start_lab_containers()
            elif choice == '3':
                connect_to_lab()
            elif choice == '4':
                stop_lab_containers()
            elif choice == '5':
                delete_lab()
            elif choice == '6':
                lab_control_panel()
            elif choice == '7':
                lab_status()
            elif choice == '8':
                lab_network_tools()
            elif choice == 'q':
                cprint("👋 Goodbye!", Colors.CYAN)
                sys.exit(0)
            else:
                cprint("\n⚠️ Invalid choice", Colors.YELLOW)
