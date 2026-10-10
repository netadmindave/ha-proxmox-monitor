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

DEFAULT_SCAN_INTERVAL: Final = {KIND_PVE: 30, KIND_PBS: 60}
DEFAULT_SLOW_INTERVAL: Final = 10
DEFAULT_BACKUP_STALE_HOURS: Final = 30
DEFAULT_BACKUP_LOOKBACK_DAYS: Final = 8
DEFAULT_GUEST_PRESSURE: Final = True
DEFAULT_FLAG_UNSCHEDULED: Final = True
DEFAULT_ERROR_WINDOW_HOURS: Final = 24
DEFAULT_USAGE_WARN_PERCENT: Final = 90

# Feature flags tracked by the coordinators (permission / version dependent)
FEATURE_UPDATES: Final = "updates"
FEATURE_BACKUP_TASKS: Final = "backup_tasks"
FEATURE_BACKUP_COVERAGE: Final = "backup_coverage"
FEATURE_PRESSURE: Final = "pressure"
FEATURE_GUEST_AGENT: Final = "guest_agent"
FEATURE_SNAPSHOTS: Final = "snapshots"
FEATURE_TASKS: Final = "tasks"
FEATURE_JOBS: Final = "jobs"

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
