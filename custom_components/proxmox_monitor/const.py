"""Constants for the Proxmox Monitor integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "proxmox_monitor"
MANUFACTURER: Final = "Proxmox Server Solutions"

CONF_KIND: Final = "kind"
KIND_PVE: Final = "pve"
KIND_PBS: Final = "pbs"

CONF_TOKEN_ID: Final = "token_id"
CONF_TOKEN_SECRET: Final = "token_secret"

DEFAULT_PORT: Final = {KIND_PVE: 8006, KIND_PBS: 8007}

# Options
CONF_SCAN_INTERVAL: Final = "scan_interval"  # seconds, fast metrics
CONF_SLOW_INTERVAL: Final = "slow_interval"  # minutes, backups/updates/disk-by-agent
CONF_BACKUP_STALE_HOURS: Final = "backup_stale_hours"
CONF_BACKUP_LOOKBACK_DAYS: Final = "backup_lookback_days"
CONF_GUEST_PRESSURE: Final = "guest_pressure"
CONF_FLAG_UNSCHEDULED: Final = "flag_unscheduled"
CONF_ERROR_WINDOW_HOURS: Final = "error_window_hours"
CONF_USAGE_WARN_PERCENT: Final = "usage_warn_percent"
CONF_ENABLE_CONTROLS: Final = "enable_controls"
CONF_PROTECTED_VMIDS: Final = "protected_vmids"

DEFAULT_SCAN_INTERVAL: Final = {KIND_PVE: 30, KIND_PBS: 60}
DEFAULT_SLOW_INTERVAL: Final = 10
DEFAULT_BACKUP_STALE_HOURS: Final = 30
DEFAULT_BACKUP_LOOKBACK_DAYS: Final = 8
DEFAULT_GUEST_PRESSURE: Final = True
DEFAULT_FLAG_UNSCHEDULED: Final = True
DEFAULT_ERROR_WINDOW_HOURS: Final = 24
DEFAULT_USAGE_WARN_PERCENT: Final = 90
DEFAULT_ENABLE_CONTROLS: Final = False
DEFAULT_PROTECTED_VMIDS: Final = ""

# Feature flags tracked by the coordinators (permission / version dependent)
FEATURE_UPDATES: Final = "updates"
FEATURE_BACKUP_TASKS: Final = "backup_tasks"
FEATURE_BACKUP_COVERAGE: Final = "backup_coverage"
FEATURE_PRESSURE: Final = "pressure"
FEATURE_GUEST_AGENT: Final = "guest_agent"
FEATURE_SNAPSHOTS: Final = "snapshots"
FEATURE_TASKS: Final = "tasks"
FEATURE_JOBS: Final = "jobs"
FEATURE_GUEST_INFO: Final = "guest_info"

# Guest power actions -> Proxmox endpoint name (POST .../status/<action>)
ACTION_START: Final = "start"
ACTION_SHUTDOWN: Final = "shutdown"
ACTION_STOP: Final = "stop"
ACTION_REBOOT: Final = "reboot"
ACTION_RESET: Final = "reset"
ACTION_SUSPEND: Final = "suspend"
ACTION_RESUME: Final = "resume"
QEMU_ONLY_ACTIONS: Final = frozenset({ACTION_RESET, ACTION_SUSPEND, ACTION_RESUME})

# Proxmox ostype codes -> readable names (used when no guest agent reports one)
OSTYPE_NAMES: Final = {
    "l26": "Linux",
    "l24": "Linux 2.4",
    "win11": "Windows 11 / Server 2022+",
    "win10": "Windows 10 / Server 2016-2019",
    "win8": "Windows 8 / Server 2012",
    "win7": "Windows 7 / Server 2008 R2",
    "w2k8": "Windows Vista / Server 2008",
    "wvista": "Windows Vista",
    "w2k3": "Windows Server 2003",
    "wxp": "Windows XP",
    "w2k": "Windows 2000",
    "solaris": "Solaris",
    "other": "Other",
    "archlinux": "Arch Linux",
    "opensuse": "openSUSE",
    "nixos": "NixOS",
    "centos": "CentOS",
}

# Interfaces that never hold the address people mean by "the guest's IP"
IGNORED_IFACE_PREFIXES: Final = (
    "lo",
    "docker",
    "br-",
    "veth",
    "virbr",
    "cni",
    "flannel",
    "kube",
    "vxlan",
    "cali",
    "tun",
    "tap",
    "wg",
    "tailscale",
    "zt",
    "hassio",
)

# Guest agent filesystem types that should never count toward disk usage
IGNORED_FS_TYPES: Final = frozenset(
    {
        "squashfs",
        "iso9660",
        "udf",
        "cdfs",
        "tmpfs",
        "devtmpfs",
        "overlay",
        "ramfs",
        "proc",
        "sysfs",
    }
)

MAX_ATTR_ITEMS: Final = 50
