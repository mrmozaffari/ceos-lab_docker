# 🚀 Docker Topology Generator for cEOS

This Python script generates a `docker-compose.yml` and per-device configuration files for a cEOS lab topology based on an input YAML topology file.  
It also detects existing `ceos` Docker images and allows the user to pick one interactively.

---

## 📑 Table of Contents

- [🚀 Docker Topology Generator for cEOS](#-docker-topology-generator-for-ceos)
  - [📑 Table of Contents](#-table-of-contents)
  - [Requirements](#requirements)
  - [🛑 Before you Begin](#-before-you-begin)
    - [📝 Available Options](#-available-options)
  - [Docker Installation/Downgrade](#docker-installationdowngrade)
  - [📋 Features](#-features)
  - [📂 Directory Structure](#-directory-structure)
  - [🔧 Requirements](#-requirements)
    - [📡 Management Network](#-management-network)
  - [⏩ Quick Start](#-quick-start)
    - [Interactive](#interactive)
      - [1️⃣ Generate the docker-compose.yml](#1️⃣-generate-the-docker-composeyml)
      - [2️⃣ Interactive Mode](#2️⃣-interactive-mode)
    - [Manual](#manual)
      - [1️⃣ Generate the docker-compose.yml](#1️⃣-generate-the-docker-composeyml-1)
      - [2️⃣ Start the Lab and Containers](#2️⃣-start-the-lab-and-containers)
      - [3️⃣ Fix LLDP](#3️⃣-fix-lldp)
      - [4️⃣ Change MTU(Optional)](#4️⃣-change-mtuoptional)
      - [5️⃣ Connect to Containers](#5️⃣-connect-to-containers)
      - [6️⃣ Terminate the lab](#6️⃣-terminate-the-lab)
  - [📝 Usage](#-usage)
    - [Topology File Example](#topology-file-example)
    - [Command Line Options](#command-line-options)
  - [📦 Example Output](#-example-output)
  - [📄 Key Files Generated](#-key-files-generated)
    - [🔷  What is `TFA_VERSION=2`?](#--what-is-tfa_version2)
  - [🐳 Run the lab with Docker](#-run-the-lab-with-docker)
    - [🔬🧪 Name of the Lab](#-name-of-the-lab)
  - [🖥 Silver Peak VM nodes](#-silver-peak-vm-nodes)
  - [🔁 Change a running lab](#-change-a-running-lab)
  - [🛑 Tear Down the Lab](#-tear-down-the-lab)
  - [🔄 Entropy and cEOS](#-entropy-and-ceos)
    - [Why does entropy matter?](#why-does-entropy-matter)
  - [🧰 Enabling Haveged in cEOS](#-enabling-haveged-in-ceos)
  - [🛑 Notes](#-notes)
  - [📚 Extending](#-extending)

---

## Requirements

- Virtual machine or Bare metal with 24G memory
- Ubuntu LTS
- Docker 24.0.6 a and Docker Compose 2.22.0
- One of the cEOS container image, you can download from Arista website
- Some Linux Knowledge

---

## 🛑 Before you Begin

It’s important to run this lab on a host that already supports LLDP and LACP. You might be able to enable LLDP (using lab-helper.py), which can also adjust the MTU on bridge interfaces. However, on most Linux machines, LACP cannot be enabled simply by changing the group_fwd_mask.  

### 📝 Available Options

- Use a Linux with custom kernel to allow LLDP, LACP (Advanced)
- Use available Linux version used for iOU, EVE-NG, Container-Lab
- Download the Kernel included in this Repo - You can find it in the main folder - 📄 [Kernel Installation Instructions](KERNEL_INSTALLATION.md)

---

## Docker Installation/Downgrade

⚠️ **Important:**
Downgrade/Install Docker on Ubuntu [Kernel Installation Instructions](KERNEL_INSTALLATION.md)

---

## 📋 Features

- Parses a YAML topology file describing devices and connections.
- Validates topology file structure & contents.
- Detects existing macvlan networks and lets you pick one.
- Or guides you through creating a new macvlan tied to a physical host interface.
- Automatically updates `topology.yml` with the chosen management network.
- Detects existing Docker networks (subnets) to avoid conflicts.
- Automatically assigns non-overlapping subnets to each link.
- Lists available `ceos` / `ceos64` Docker images and lets you choose.
- Runs Silver Peak EdgeConnect virtual and Orchestrator qcow2 images as `vm_nodes` (QEMU/KVM in a container).
- Generates:
  - `docker-compose.yml` to deploy the topology.
  - `devices/<device>/ceos-config` and `EosIntfMapping.json` for each device.
- Supports:
  - 📝 Dry-run mode (`--dry-run`)
  - 🤖 Automation-friendly mode (`--auto`)
  - 🪵 Verbose logging (`--verbose`)

---

## 📂 Directory Structure

After running the script:

```text
.
├── docker-compose.yml
├── devices/
│   ├── device1/
│   │   ├── ceos-config
│   │   └── EosIntfMapping.json
│   ├── device2/
│   │   ├── ceos-config
│   │   └── EosIntfMapping.json
│   └── ...
```

---

## 🔧 Requirements

- Python 3
- Docker installed & running
- At least one cEOS Docker image (`ceos` or `ceos64`) imported

If you don’t already have a cEOS image, you can download it from the [Arista support portal](https://www.arista.com/en/support/software-download).  
Once downloaded (typically as a `.tar.xz` file), import it into Docker using:

```bash
docker import cEOS64-lab-4.34.1F.tar.xz ceos64:4.34.1F
```

Replace the filename and tag with the version you downloaded.

---

### 📡 Management Network

⚠️ **Important:**

The script now fully manages the Docker macvlan network used for management.
If no macvlan network exists, or if you want to use a different one, the script will:

- Detect all existing macvlan networks and let you pick one.
- Or guide you through creating a new macvlan tied to a physical host interface.
- Automatically update `topology.yml` with the chosen network name.
  
You no longer need to manually create or configure the management network beforehand — the script handles it for you interactively or in `--auto` mode.  

If you still prefer to create a macvlan network manually or want to learn more, see:

📄 [Setup Management Network](SETUP_MANAGEMENT_NETWORK.md)

---

## ⏩ Quick Start

### Interactive

#### 1️⃣ Generate the docker-compose.yml  

```bash
python3 generate-lab.py topology.yml
```

#### 2️⃣ Interactive Mode  

```bash
python3 start-lab.py
```

### Manual

#### 1️⃣ Generate the docker-compose.yml  

```bash
python3 generate-lab.py topology.yml
```

#### 2️⃣ Start the Lab and Containers  

```bash
docker-compose up -d
```

#### 3️⃣ Fix LLDP  

```bash
python3 lab-helper.py -f ceos-lab_docker
```

#### 4️⃣ Change MTU(Optional)  

```bash
python3 lab-helper.py -m 9000 ceos-lab_docker
```

#### 5️⃣ Connect to Containers

```bash
python3 connect_to_lab.py
```

Or with tmux:

```bash
python3 connect_to_lab.py --method tmux
```

#### 6️⃣ Terminate the lab

```bash
docker-compose down
```

---

## 📝 Usage

### Topology File Example

```yaml
management_network: a-135
subnet_pool: 172.16.0.0/16
connections:
  - { device1: SPINE1, intf1: Ethernet1/1,  device2: LEAF1,  intf2: Ethernet1 }
  - { device1: SPINE1, intf1: Ethernet1/2,  device2: LEAF1,  intf2: Ethernet2 }
```

---

### Command Line Options

| Option          | Default        | Description                                |
|-----------------|----------------|--------------------------------------------|
| filename.yml    | `topology.yml` | Topology YAML file                        |
| `--auto`        | `False`        | Non-interactive mode                      |
| `--dry-run`     | `False`        | Validate & show actions, no changes      |
| `--verbose`     | `False`        | Detailed logging                         |
| `--update`      | `False`        | Change a lab that is already running, see [Change a running lab](#-change-a-running-lab) |
| `--fresh`       | `False`        | Ignore an existing `docker-compose.yml` and generate everything again |
| `--allow-overlap` | `False`      | Do not ask when an interface is used by more than one connection, see [Shared interfaces](#shared-interfaces-migration-labs). Needed with `--auto` |
| `-h`, `--help`  |                | Show help & exit                         |

---

## 📦 Example Output

```text
✅ docker-compose.yml generated successfully. 🎉
👉 To start your lab:
   docker-compose up -d

👉 To tear it down:
   docker-compose down
```

---

## 📄 Key Files Generated

| File                                | Purpose                                 |
|------------------------------------|-----------------------------------------|
| `docker-compose.yml`              | Docker Compose file                    |
| `devices/<device>/ceos-config`    | Device config with MAC & serial        |
| `devices/<device>/EosIntfMapping.json` | Interface mappings                |
| `lab-groups.json`                 | Device groups for the `start-lab.py` menu (only when the topology has `groups`) |

---

### 🔷  What is `TFA_VERSION=2`?

Use the newer single-file cEOS image with integrated persistent filesystem (TFA v2).  
Simplifies deployment — no need for separate `ceos-config` tarball.

---

## 🐳 Run the lab with Docker

```bash
docker-compose up -d
```

### 🔬🧪 Name of the Lab

The lab name is the folder name where `docker-compose.yml` resides.  
You’ll need it for LLDP/MTU fixes.

---

## Shared interfaces (migration labs)

Normally an interface belongs to one connection, so the generator treats a second use of the same interface as a mistake and asks before it goes on:

```
⚠️  Interface conflict: these interfaces are used by more than one connection:
   SDWAN-RO1 lan0  (connections #17, #43)
      #17  SDWAN-RO1 lan0 <-> PDC-BorderLeaf1 Ethernet4
      #43  Legacy-Core1 Ethernet4 <-> SDWAN-RO1 lan0
👉 Is this intentional? Continue and build the shared segments? [y/N]:
```

Answer `y` when the overlap is intended, for example to mimic a migration where one device port is wired to the old and the new switch. The connections that touch each other become one shared segment: one Docker bridge with every port on it, like a hub (`SDWAN-RO1 lan0`, `PDC-BorderLeaf1 Ethernet4` and `Legacy-Core1 Ethernet4` in the example). The device keeps one interface for it. Every port on a segment sees the frames of the others, so shut down the ports of the side you are not using inside the devices.

- `--auto` stops with an error unless you also pass `--allow-overlap`. `--dry-run` shows the conflicts and continues.
- `--update` reads shared segments back from the running lab, so adding or removing one end of a segment is shown as a normal change.
- Still an error (no question): a `nat: true` interface that is also used elsewhere, or two interfaces of one device ending up on the same segment.
- Example: `topology-sdwan-migration.yml`.

---

## Device menu: sort order and groups

The numbered device lists of `start-lab.py` (Connect and the control panel) keep the order Docker prints, which
suits spine and leaf labs. For other labs you can change the view while the menu is open:

| Key | What it does |
|-----|--------------|
| `s` | Next sort order: lab order, name (natural, so `Host3` comes before `Host10`), type (cEOS, Linux, VM), site (the part of the name before the first `-` or `_`), status (running first), and topology groups when the topology has them |
| `g` | Pick one section of the current view and connect to (or restart) all its devices |
| `/text` | Show only devices whose name contains the text, `/` alone clears it |
| `a` | All devices, or all shown devices while a filter is set |

Numbers are given again in every view, so read the number from the screen.

To choose your own sections, add `groups` to the topology file. Names and patterns (`*`, `?`) are allowed, a device
goes to the first group that lists it, and devices in no group are shown under "Other". The groups open as the
default view:

```yaml
groups:
  SD-WAN:      [SDWAN-ORCH, "SDWAN-*"]
  PDC fabric:  [Spine1, Spine2, "PDC-*"]
  Legacy:      [CCF, "Legacy-*"]
```

`generate-lab.py` writes them to `lab-groups.json` next to `docker-compose.yml`. The file is not part of the
compose project, so changing groups never recreates a container: regenerate and reopen the menu. A topology
without `groups` removes the file and the menu behaves as before. Example: `topology-sdwan-migration.yml`.

---

## 🖥 Silver Peak VM nodes

EdgeConnect virtual (ECV) and Orchestrator run from their qcow2 images in `qemu-node` containers and are wired in
with `vm_nodes` and the normal `connections` list. Full guide: **[silverpeak.md](silverpeak.md)**. Any cEOS, Linux or VM port can also be connected to a Docker bridge that NATs to the outside with `{ device1: Internet-sw, intf1: Ethernet6, nat: true }`. Example
topology: `topology-silverpeak.yml`. Container details: `qemu-node/README.md`.

```yaml
vm_nodes:
  ORCH1: { image: Orchestrator-9.5.10.40076.qcow2, mgmt: macvlan }
  EC1:   ECV-9.5.9.2_104259.qcow2
connections:
  - { device1: EC1, intf1: wan0, device2: LEAF1A, intf2: Ethernet1 }
  - { device1: EC1, intf1: lan0, device2: LEAF1A, intf2: Ethernet2 }
```

---

## 🔁 Change a running lab

You can edit the topology file while the lab is running: add a device, add or remove links, or change an interface name. Run the generator again with `--update` (or answer `U` when it finds an existing `docker-compose.yml`):

```bash
python3 generate-lab.py topology-pvlan.yml --update
```

The generator reads the current lab from `docker-compose.yml`, keeps every link and subnet that already exists, and only creates, changes or removes what differs. Without `--update` it would pick new subnets for links that are already running, which breaks the running lab.

It prints what it found and the exact command to apply it:

```text
🔎 Changes compared with the running lab:
  + link  link07  LEAF1A Ethernet5 <-> LEAF1B Ethernet5   (172.16.6.0/24)
  + link  link08  LEAF1A Ethernet6 <-> LEAF1B Ethernet6   (172.16.7.0/24)
  + device LEAF1B
  ~ device LEAF1A   interfaces changed, it will be recreated

👉 Apply the changes to the running lab:
   docker-compose up -d --remove-orphans --force-recreate LEAF1B LEAF1A
```

| Change in the topology file | What happens |
| --- | --- |
| New link | A new network and subnet (next free `linkNN`). Both devices on it are recreated. |
| Same two devices, another interface name | The network and subnet are kept. Both devices are recreated so the new name is applied. |
| Link removed | The network is no longer in the file. The devices on it are recreated. The command to delete the old network is printed. |
| New device | Its container and `devices/<name>` folder are created. |
| Device without any link left | Its container is removed (`--remove-orphans`). Its `devices/<name>` folder is kept. |

Good to know:

- **Devices that are not listed keep running untouched.** The ones that are listed are recreated. cEOS keeps its saved configuration because `devices/<name>/flash` is a bind mount, so run `write memory` first. Linux nodes (`pvlan-sw`) keep their `pvlan` settings (VLANs, tags, VRFs, IPs, subinterfaces, isolation) because they are saved in `devices/<name>/config` and restored at boot. A Linux node that was started before this feature existed gets a one-time save command printed by the generator.
- **Interface numbers follow the link numbers, not the order of the lines in the file.** A new link always becomes the next `ethN` on its devices, wherever you put the line.
- **An interface name should be used once per device.** If two connections use the same interface the generator reports the conflict and asks before it goes on, see [Shared interfaces](#shared-interfaces-migration-labs).
- The cEOS image of the running lab is reused. You are only asked for an image if the lab has no cEOS node yet.
- `--update --dry-run` shows the plan and writes nothing.

---

## 🛑 Tear Down the Lab

```bash
docker-compose down
```

---

## 🔄 Entropy and cEOS

### Why does entropy matter?

Low entropy can cause SSH, key generation, and boot to hang.  
Use haveged inside cEOS containers to fix.

---

## 🧰 Enabling Haveged in cEOS

```bash
docker exec -it <container> bash
cd /mnt/flash
./enable_entropy.sh
```

---

## 🛑 Notes

- Detects or creates management network as needed.
- Subnet pool defaults to `172.16.0.0/16`.

---

## 📚 Extending

Ideas:

- More validations & tests
- Parallel deployment & scaling
