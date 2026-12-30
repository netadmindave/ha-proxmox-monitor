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

Monitoring of **Proxmox VE** clusters/nodes and **Proxmox Backup Server** over the REST API, using API tokens only, with optional start / shut down / reboot / stop controls for every VM and container (off until you turn them on). Set up entirely from the UI, one entry per PVE cluster (or standalone node) and one per PBS.

Built against the Proxmox source (pve-manager, qemu-server, pve-container, pve-storage, pve-access-control, proxmox-backup) for PVE 9 / PBS 4; PVE 8 / PBS 3 also work with the limitations noted below.

## What you get

### Proxmox VE

| Device | Sensors | Binary sensors |
|---|---|---|
| **Cluster** | Nodes online (+ list), Guests running (+ full VM/CT list with node and status), Failed backups, Guests with backup problems, Pending updates (all nodes), Storage *X* usage for shared storages | Backup problem, Updates available, Node offline |
| **Node** | CPU %, IO wait %, Load 1 min, Memory %, Memory used\*, Swap %\*, Root disk %, Pending updates (+ package list), Last boot, PVE version, Storage *X* usage for local storages | Online, Updates available, Backup running, Backup job failed (last 24 h) |
| **VM / container** | *Info:* IP address (+ every interface's addresses and MACs), Operating system (+ kernel, hostname), Node it runs on, vCPUs, Memory size, Disk size<br>*Stats:* Status, CPU %, Memory %, Memory used, Disk usage %, Swap % (containers), IO pressure %, CPU pressure %\*, Memory pressure %\*, Disk read/write rate, Network in/out rate, Network received/sent totals, Disk read/written totals\*, Last boot<br>*Backups:* Backup status (ok / warning / failed / running / none), Last backup | Running, Backup problem, Start at boot, Guest agent (VMs) |
| **VM / container controls** (opt-in) | Buttons: Start, Shut down, Reboot, Stop (force); for VMs also Reset (force)\*, Pause\*, Resume\*<br>Switch: Power (on = start, off = graceful shutdown) | |

\* disabled by default — enable in the entity settings.

VM IP addresses and OS names come from the QEMU guest agent (install `qemu-guest-agent` in the VM and tick *QEMU Guest Agent* in its Options); without it you still get Proxmox's OS type, e.g. "Linux" or "Windows 11". Containers report their IPs directly (PVE 8.1+).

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
| Enable power controls | off | Adds the buttons and power switch; see [Power controls](#power-controls-optional) |
| Protected guests | none | Comma-separated VMIDs that never get controls, e.g. the VM running Home Assistant |
| PBS failed-task window | 24 h | |
| PBS usage problem threshold | 90 % | |

## Power controls (optional)

Turn on **Enable power controls** in the integration's options (*Settings → Devices & services → Proxmox Monitor → Configure*). Every VM and container then gets:

| Control | What Proxmox does |
|---|---|
| **Start** | Starts the guest (resumes a hibernated VM) |
| **Shut down** | Asks the guest OS to shut down cleanly (ACPI for VMs, `poweroff` for containers). Proxmox waits 60 s (or the guest's own shutdown timeout); if the guest hasn't stopped by then the task fails and you get a notification |
| **Reboot** | Clean reboot through the guest OS |
| **Stop (force)** | Pulls the plug immediately, like holding the power button |
| **Reset (force)**, **Pause**, **Resume** | VMs only, disabled by default |
| **Power** switch | On = Start, off = Shut down. Handy for dashboards and automations |

Buttons are only clickable when they make sense (Start when stopped, Shut down/Reboot/Stop when running). Failures (guest locked by a backup, VM refusing to shut down, missing permission) show up as an error in the UI, and long shutdowns that fail later raise a notification. HA-managed guests are handled by Proxmox's HA manager as usual.

**Give the token permission.** The read-only setup above can't control guests. Add a role with only the power privilege:

```bash
pveum role add HAPower --privs VM.PowerMgmt
pveum acl modify /vms --users hass@pve --roles HAPower          # all guests
# or only some:  pveum acl modify /vms/105 --users hass@pve --roles HAPower
```

Don't use the built-in `PVEVMUser` role for this: it also allows console access, backups and writing files inside guests. If the token can't control some guests, their controls stay unavailable and a repair notice under *Settings → Repairs* lists them.

**Protect guests you never want touched from HA**, at least the VM Home Assistant itself runs in: list their VMIDs under *Protected guests* and they get no controls at all. Turning controls off again removes all the buttons and switches.

## Dashboard: one card per guest

Replace `haos` with your guest's name as it appears in the entity IDs:

```yaml
type: vertical-stack
cards:
  - type: tile
    entity: switch.haos_power        # or sensor.haos_status without controls
    name: haos
  - type: glance
    columns: 4
    entities:
      - entity: sensor.haos_cpu_usage
        name: CPU
      - entity: sensor.haos_memory_usage
        name: RAM
      - entity: sensor.haos_disk_usage
        name: Disk
      - entity: sensor.haos_io_pressure
        name: IO
  - type: entities
    entities:
      - sensor.haos_ip_address
      - sensor.haos_operating_system
      - sensor.haos_node
      - sensor.haos_last_boot
      - sensor.haos_network_in
      - sensor.haos_network_out
      - sensor.haos_backup_status
  - type: horizontal-stack       # remove if controls are off
    cards:
      - {type: button, entity: button.haos_start, show_state: false}
      - {type: button, entity: button.haos_shut_down, show_state: false}
      - {type: button, entity: button.haos_reboot, show_state: false}
      - type: button
        entity: button.haos_stop_force
        show_state: false
        tap_action:
          action: perform-action
          perform_action: button.press
          target: {entity_id: button.haos_stop_force}
          confirmation:
            text: Force-stop haos?
```

Every guest is also its own device (*Settings → Devices & services → Proxmox Monitor → devices*), which shows all of this without building a dashboard.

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
- Without power controls enabled the integration only reads. With them on, the only things it ever changes are the power state of guests you didn't protect. It never refreshes APT lists, edits configs or touches backups.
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
