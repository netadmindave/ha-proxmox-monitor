<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/netadmindave/ha-proxmox-monitor/main/custom_components/proxmox_monitor/brand/dark_logo@2x.png">
    <img alt="Proxmox Monitor" src="https://raw.githubusercontent.com/netadmindave/ha-proxmox-monitor/main/custom_components/proxmox_monitor/brand/logo@2x.png" height="110">
  </picture>
</p>

# Proxmox Monitor (PVE + PBS) for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories/)
[![Validate](https://github.com/netadmindave/ha-proxmox-monitor/actions/workflows/validate.yml/badge.svg)](https://github.com/netadmindave/ha-proxmox-monitor/actions/workflows/validate.yml)
[![Tests](https://github.com/netadmindave/ha-proxmox-monitor/actions/workflows/tests.yml/badge.svg)](https://github.com/netadmindave/ha-proxmox-monitor/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/netadmindave/ha-proxmox-monitor)](https://github.com/netadmindave/ha-proxmox-monitor/releases)

Read-only monitoring of **Proxmox VE** clusters/nodes and **Proxmox Backup Server** over the REST API, using API tokens only. Set up entirely from the UI, one entry per PVE cluster (or standalone node) and one per PBS.

Built against the Proxmox source (pve-manager, qemu-server, pve-container, pve-storage, pve-access-control, proxmox-backup) for PVE 9 / PBS 4; PVE 8 / PBS 3 also work with the limitations noted below.

## What you get

### Proxmox VE

| Device | Sensors | Binary sensors |
|---|---|---|
| **Cluster** | Nodes online (+ list), Guests running (+ full VM/CT list with node and status), Failed backups, Guests with backup problems, Pending updates (all nodes), Storage *X* usage for shared storages | Backup problem, Updates available, Node offline |
| **Node** | CPU %, IO wait %, Load 1 min, Memory %, Memory used\*, Swap %\*, Root disk %, Pending updates (+ package list), Last boot, PVE version, Storage *X* usage for local storages | Online, Updates available, Backup running, Backup job failed (last 24 h) |
| **VM / container** | Status, CPU %, Memory %, Memory used\*, Disk usage %, IO pressure %, CPU pressure %\*, Memory pressure %\*, Disk read/write rate, Network in/out\*, Last boot\*, Backup status (ok / warning / failed / running / none), Last backup | Running, Backup problem |

\* disabled by default — enable in the entity settings.

New VMs/CTs/nodes/storages appear automatically. Destroyed guests go unavailable; delete their devices from the device page (the integration allows it once the guest no longer exists).

### Proxmox Backup Server

| Device | Sensors | Binary sensors |
|---|---|---|
| **Server** | CPU %, IO wait %, Load, Memory %, Root disk %, Pending updates, Failed tasks (window, + warnings), Last boot, PBS version | Updates available, Backup problem |
| **Datastore** | Usage %, Used, Available, Estimated full (date), Snapshots (+ groups, unverified), Last backup (+ per-group last backup), Failed verifications (+ list), Failed tasks, Garbage collection status, Deduplication factor | Problem (with reasons) |

A datastore is a **Problem** when: the datastore reports an error, usage is above the threshold (default 90 %), a GC/verify/sync/prune job's last run failed, a task for that store failed within the window, or any snapshot failed verification. Every problem sensor carries a `reasons` attribute, so a notification automation can just send that.

## How it gets the data (and why other integrations show nothing)

- **Everything comes from one `/cluster/resources` call** per poll plus one `/nodes/{node}/status` per online node. Per-guest `status/current` is only called for running guests to get pressure (PSI) and the guest-agent flag.
- **Backups (PVE):** listing backup archives on a storage requires `Datastore.AllocateSpace` *and* `VM.Backup` (see `PVE::Storage::check_volume_access`) — a read-only auditor token silently gets an **empty list**. Instead this integration reads the **vzdump task logs** (`Sys.Audit` is enough) and parses every `Starting/Finished Backup of VM …` and `Backup of VM … failed - …` line. That gives the real per-guest result, the error text, duration, size and target, for PBS, NFS, local, anything. Finished task logs are cached, so each is only read once.
- **"Not in any backup job"** comes from `/cluster/backup-info/not-backed-up`.
- **Per-guest IO wait** doesn't exist in Proxmox. The correct equivalent is **IO pressure stall information** (PSI, `pressureiosome` — % of time at least one task in the guest's cgroup was stalled on IO, 10 s average), which PVE 9 exposes per VM/CT. The `full` value is in the attributes. Node IO wait is the real `/proc/stat` iowait.
- **VM disk usage** comes from the QEMU guest agent (`get-fsinfo`) — the hypervisor can't see inside a VM's filesystem. Without the agent the sensor stays `unknown` and says so in its attributes. The state is the sum over real filesystems (squashfs/ISO/tmpfs ignored, duplicate btrfs/bind mounts de-duplicated); `fullest_mountpoint` / `fullest_percent` / per-filesystem list are attributes. Container disk usage is the rootfs.
- **Updates** are the cached APT list (`/nodes/{node}/apt/update`), i.e. what `pveupdate`/the GUI already fetched daily. The integration never triggers a refresh.
- Slow data (task logs, APT, guest-agent filesystems, PBS snapshot lists, jobs) is polled every 10 min by default; metrics every 30 s (PVE) / 60 s (PBS).

## Installation

### HACS (recommended)

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=netadmindave&repository=ha-proxmox-monitor&category=integration)

Or manually: *HACS → ⋮ → Custom repositories*, add `https://github.com/netadmindave/ha-proxmox-monitor` with type **Integration**, then download *Proxmox Monitor* and restart Home Assistant.

### Manual

Copy `custom_components/proxmox_monitor` into `/config/custom_components/` and restart.

### Then

[![Open your Home Assistant instance and start setting up the integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=proxmox_monitor)

Or *Settings → Devices & services → Add integration → Proxmox Monitor* and pick PVE or PBS. Add it twice for both.

## Creating the tokens

### Proxmox VE (run on any node)

```bash
pveum user add hass@pve --comment "Home Assistant (read-only)"
pveum acl modify / --users hass@pve --roles PVEAuditor
pveum user token add hass@pve homeassistant --privsep 0
```

Token ID: `hass@pve!homeassistant`. Copy the secret (shown once).

`PVEAuditor` on `/` covers everything except APT update counts. On PVE 9 it includes `VM.GuestAgent.Audit` (VM disk usage). On **PVE 8**, guest-agent reads need `VM.Monitor` instead:

```bash
pveum role add HAGuestAgent --privs VM.Monitor
pveum acl modify /vms --users hass@pve --roles HAGuestAgent
```

**Optional — pending update counts.** PVE's `GET /nodes/{node}/apt/update` checks `Sys.Modify` on `/nodes/{node}` even though it only reads the cached list. `Sys.Modify` also allows real changes (network config, services, etc.) on that node, so only grant it if you accept that:

```bash
pveum role add HAUpdates --privs Sys.Modify
pveum acl modify /nodes --users hass@pve --roles HAUpdates
```

Without it, the update entities are simply unavailable (one warning in the log).

### Proxmox Backup Server

```bash
proxmox-backup-manager user create hass@pbs --comment "Home Assistant (read-only)"
proxmox-backup-manager user generate-token hass@pbs homeassistant
proxmox-backup-manager acl update / Audit --auth-id hass@pbs
proxmox-backup-manager acl update / Audit --auth-id 'hass@pbs!homeassistant'
```

PBS tokens are always capped by their user's permissions, so the ACL has to be on **both** the user and the token. `Audit` on `/` gives `Sys.Audit` (node status, APT, everyone's tasks) and `Datastore.Audit` (usage, snapshots, jobs). Unlike PVE, PBS's APT list only needs `Sys.Audit`.

## Options

| Option | Default | Notes |
|---|---|---|
| Metrics interval | 30 s / 60 s | |
| Backups / updates / guest-agent interval | 10 min | |
| Backup stale after | 30 h | Raise to e.g. 192 h for weekly backups |
| Backup history to scan | 8 days | Must cover your schedule |
| Flag guests not in any backup job | on | Turn off if some guests are intentionally not backed up |
| Per-guest pressure polling | on | One request per running guest per cycle |
| PBS failed-task window | 24 h | |
| PBS usage problem threshold | 90 % | |

## Example automation

```yaml
automation:
  - alias: Proxmox backup problem
    triggers:
      - trigger: state
        entity_id:  # adjust to your entity ids
          - binary_sensor.proxmox_ve_homelab_backup_problem
          - binary_sensor.proxmox_backup_server_pbs_backup_problem
        to: "on"
    actions:
      - action: notify.notify
        data:
          title: "Backup problem: {{ trigger.to_state.name }}"
          message: >
            {{ trigger.to_state.attributes.guests
               | default(trigger.to_state.attributes.datastores) }}
```

## Limitations

- Package updates **inside** guests aren't visible through the Proxmox API (that would need an agent exec, which this integration deliberately never does).
- Per-guest pressure needs PVE 9; on PVE 8 those entities aren't created.
- The integration never writes, starts, stops or refreshes anything.
- The integration icon/logo are shipped in `custom_components/proxmox_monitor/brand/`, which Home Assistant reads from **2026.3** on. Older versions work fine but show a placeholder icon.

## Translations

English, Spanish (es, thanks to @jokinzengotita) and Basque (eu, thanks to @jokinzengotita).

To add a language, copy `custom_components/proxmox_monitor/translations/en.json` to `<language code>.json` and translate the values only: keep every key, and keep placeholders such as `{host}` and `{storage}` exactly as they are. The test suite checks this.

## Development

```bash
pip install -r requirements_test.txt
pytest
```

The tests run the full config flow and both coordinators against a mocked PVE cluster (online + offline node, VM with guest agent, containers, a template, local + shared storage, two vzdump tasks including a failed one) and a mocked PBS (two datastores, namespaces, failed verification, failed GC, a 403 on sync jobs).
