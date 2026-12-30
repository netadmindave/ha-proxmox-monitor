"""Sensors for Proxmox VE and Proxmox Backup Server."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfDataRate,
    UnitOfInformation,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from . import ProxmoxConfigEntry
from .const import (
    CONF_GUEST_PRESSURE,
    FEATURE_PRESSURE,
    FEATURE_UPDATES,
    KIND_PVE,
    MAX_ATTR_ITEMS,
)
from .coordinator import boot_time, pct
from .entity import (
    CLUSTER,
    DATASTORE,
    GUEST,
    NODE,
    SERVER,
    STORAGE,
    Coordinator,
    ProxmoxEntity,
    setup_dynamic_entities,
)

PARALLEL_UPDATES = 0

Subject = dict[str, Any]


@dataclass(frozen=True, kw_only=True)
class ProxmoxSensorDescription(SensorEntityDescription):
    """Sensor description with accessors into the subject dict."""

    value_fn: Callable[[Subject], StateType | datetime]
    attr_fn: Callable[[Subject], dict[str, Any]] | None = None
    available_fn: Callable[[Subject, Coordinator], bool] | None = None
    exists_fn: Callable[[Subject, Coordinator], bool] | None = None
    unrecorded: frozenset[str] = frozenset()


def _load(s: Subject) -> float | None:
    return round(s["loadavg"][0], 2) if s.get("loadavg") else None


def _load_attrs(s: Subject) -> dict[str, Any]:
    la = s.get("loadavg")
    if not la:
        return {}
    return {"load_5m": la[1], "load_15m": la[2], "cpus": s.get("maxcpu")}


def _updates_value(s: Subject) -> int | None:
    pkgs = s.get("updates")
    return None if pkgs is None else len(pkgs)


def _updates_attrs(s: Subject) -> dict[str, Any]:
    pkgs = s.get("updates") or []
    return {
        "packages": [
            f"{p.get('Package')}: {p.get('OldVersion') or '?'} -> {p.get('Version')}"
            for p in pkgs[:MAX_ATTR_ITEMS]
        ]
    }


def _gib(value: float | None) -> float | None:
    return None if value is None else round(value / 2**30, 2)


# ----------------------------------------------------------------------------
# Common host metrics (PVE node + PBS server share the same dict layout)
# ----------------------------------------------------------------------------


def _host_sensors() -> tuple[ProxmoxSensorDescription, ...]:
    return (
        ProxmoxSensorDescription(
            key="cpu_usage",
            translation_key="cpu_usage",
            native_unit_of_measurement=PERCENTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1,
            value_fn=lambda s: s.get("cpu"),
        ),
        ProxmoxSensorDescription(
            key="io_wait",
            translation_key="io_wait",
            native_unit_of_measurement=PERCENTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2,
            value_fn=lambda s: s.get("io_wait"),
        ),
        ProxmoxSensorDescription(
            key="load_1m",
            translation_key="load_1m",
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2,
            value_fn=_load,
            attr_fn=_load_attrs,
        ),
        ProxmoxSensorDescription(
            key="memory_usage",
            translation_key="memory_usage",
            native_unit_of_measurement=PERCENTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1,
            value_fn=lambda s: pct(s.get("mem_used"), s.get("mem_total")),
            attr_fn=lambda s: {
                "used_gib": _gib(s.get("mem_used")),
                "total_gib": _gib(s.get("mem_total")),
            },
        ),
        ProxmoxSensorDescription(
            key="memory_used",
            translation_key="memory_used",
            device_class=SensorDeviceClass.DATA_SIZE,
            native_unit_of_measurement=UnitOfInformation.BYTES,
            suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
            entity_registry_enabled_default=False,
            value_fn=lambda s: s.get("mem_used"),
        ),
        ProxmoxSensorDescription(
            key="swap_usage",
            translation_key="swap_usage",
            native_unit_of_measurement=PERCENTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1,
            entity_registry_enabled_default=False,
            value_fn=lambda s: pct(s.get("swap_used"), s.get("swap_total")),
        ),
        ProxmoxSensorDescription(
            key="root_disk_usage",
            translation_key="root_disk_usage",
            native_unit_of_measurement=PERCENTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1,
            value_fn=lambda s: pct(s.get("rootfs_used"), s.get("rootfs_total")),
            attr_fn=lambda s: {
                "used_gib": _gib(s.get("rootfs_used")),
                "total_gib": _gib(s.get("rootfs_total")),
            },
        ),
        ProxmoxSensorDescription(
            key="last_boot",
            translation_key="last_boot",
            device_class=SensorDeviceClass.TIMESTAMP,
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda s: boot_time(s.get("uptime")),
            attr_fn=lambda s: {"kernel": s.get("kversion")},
        ),
        ProxmoxSensorDescription(
            key="updates",
            translation_key="updates",
            state_class=SensorStateClass.MEASUREMENT,
            value_fn=_updates_value,
            attr_fn=_updates_attrs,
            available_fn=lambda s, c: (
                c.features.allowed(FEATURE_UPDATES) and s.get("updates") is not None
            ),
            unrecorded=frozenset({"packages"}),
        ),
    )


HOST_SENSORS = _host_sensors()

# ----------------------------------------------------------------------------
# PVE
# ----------------------------------------------------------------------------


def _guests_list(s: Subject) -> list[dict[str, Any]]:
    guests = s["_data"].guests.values()
    return [
        {
            "vmid": g["vmid"],
            "name": g["name"],
            "type": g["type"],
            "node": g["node"],
            "status": g["status"],
        }
        for g in sorted(guests, key=lambda g: g["vmid"])
    ]


def _backup_problem_attrs(s: Subject) -> dict[str, Any]:
    out = {}
    for g in sorted(s["_data"].guests.values(), key=lambda g: g["vmid"]):
        if g.get("backup_problem"):
            out[f"{g['vmid']} {g['name']}"] = "; ".join(g["backup_problem_reasons"])
    return {"guests": out}


def _backup_failed_attrs(s: Subject) -> dict[str, Any]:
    failed = {}
    for g in sorted(s["_data"].guests.values(), key=lambda g: g["vmid"]):
        b = g.get("backup") or {}
        if b.get("last_status") == "failed":
            failed[f"{g['vmid']} {g['name']}"] = b.get("last_error")
    return {"guests": failed}


CLUSTER_SENSORS: tuple[ProxmoxSensorDescription, ...] = (
    ProxmoxSensorDescription(
        key="nodes_online",
        translation_key="nodes_online",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: sum(1 for n in s["_data"].nodes.values() if n["online"]),
        attr_fn=lambda s: {
            "nodes": {n: d["status"] for n, d in sorted(s["_data"].nodes.items())},
            "total": len(s["_data"].nodes),
        },
    ),
    ProxmoxSensorDescription(
        key="guests_running",
        translation_key="guests_running",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: sum(1 for g in s["_data"].guests.values() if g["running"]),
        attr_fn=lambda s: {
            "total": len(s["_data"].guests),
            "vms": sum(1 for g in s["_data"].guests.values() if g["type"] == "qemu"),
            "containers": sum(
                1 for g in s["_data"].guests.values() if g["type"] == "lxc"
            ),
            "guests": _guests_list(s),
        },
        unrecorded=frozenset({"guests"}),
    ),
    ProxmoxSensorDescription(
        key="backup_failures",
        translation_key="backup_failures",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: sum(
            1
            for g in s["_data"].guests.values()
            if (g.get("backup") or {}).get("last_status") == "failed"
        ),
        attr_fn=_backup_failed_attrs,
        available_fn=lambda s, c: s["_data"].backups_available,
        unrecorded=frozenset({"guests"}),
    ),
    ProxmoxSensorDescription(
        key="backup_problems",
        translation_key="backup_problems",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: sum(
            1 for g in s["_data"].guests.values() if g.get("backup_problem")
        ),
        attr_fn=_backup_problem_attrs,
        available_fn=lambda s, c: s["_data"].backups_available,
        unrecorded=frozenset({"guests"}),
    ),
    ProxmoxSensorDescription(
        key="updates_total",
        translation_key="updates_total",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: sum(
            len(n.get("updates") or []) for n in s["_data"].nodes.values()
        ),
        attr_fn=lambda s: {
            "nodes": {
                n: len(d["updates"])
                for n, d in sorted(s["_data"].nodes.items())
                if d.get("updates") is not None
            }
        },
        available_fn=lambda s, c: (
            c.features.allowed(FEATURE_UPDATES)
            and any(n.get("updates") is not None for n in s["_data"].nodes.values())
        ),
    ),
)

NODE_SENSORS: tuple[ProxmoxSensorDescription, ...] = (
    *HOST_SENSORS,
    ProxmoxSensorDescription(
        key="pve_version",
        translation_key="pve_version",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: (
            (s.get("pveversion") or "").split("/")[1]
            if s.get("pveversion") and "/" in s["pveversion"]
            else s.get("pveversion")
        ),
    ),
)


def _guest_backup_status(s: Subject) -> str:
    b = s.get("backup")
    return b["last_status"] if b else "none"


def _guest_backup_attrs(s: Subject) -> dict[str, Any]:
    b = s.get("backup") or {}
    return {
        "last_attempt": b.get("last_time"),
        "last_success": b.get("last_success"),
        "error": b.get("last_error"),
        "warnings": b.get("last_warnings") or None,
        "duration": b.get("last_duration"),
        "size": b.get("last_size"),
        "target": b.get("last_target"),
        "node": b.get("last_node"),
        "in_backup_job": s.get("backup_scheduled"),
        "upid": b.get("last_upid"),
    }


def _disk_attrs(s: Subject) -> dict[str, Any]:
    attrs: dict[str, Any] = {
        "source": s.get("disk_source"),
        "used_gib": _gib(s.get("disk_used")),
        "total_gib": _gib(s.get("disk_total")),
    }
    if fs := s.get("filesystems"):
        attrs["fullest_mountpoint"] = fs[0]["mountpoint"]
        attrs["fullest_percent"] = fs[0]["used_percent"]
        attrs["filesystems"] = fs[:MAX_ATTR_ITEMS]
    if s.get("type") == "qemu" and not s.get("agent"):
        attrs["note"] = "enable the QEMU guest agent to report VM disk usage"
    return attrs


def _pressure_exists(s: Subject, c: Coordinator) -> bool:
    return bool(c.options[CONF_GUEST_PRESSURE]) and (
        c.features.state.get(FEATURE_PRESSURE) is not False
    )


def _rate(key: str) -> Callable[[Subject], float | None]:
    return lambda s: s.get(key) if s.get("running") else 0.0


GUEST_SENSORS: tuple[ProxmoxSensorDescription, ...] = (
    ProxmoxSensorDescription(
        key="status",
        translation_key="guest_status",
        value_fn=lambda s: s.get("status"),
        attr_fn=lambda s: {
            "vmid": s["vmid"],
            "type": s["type"],
            "node": s["node"],
            "tags": s.get("tags") or None,
            "lock": s.get("lock"),
            "ha_state": s.get("hastate"),
        },
    ),
    ProxmoxSensorDescription(
        key="cpu_usage",
        translation_key="cpu_usage",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda s: s.get("cpu"),
        attr_fn=lambda s: {"cpus": s.get("maxcpu")},
    ),
    ProxmoxSensorDescription(
        key="memory_usage",
        translation_key="memory_usage",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda s: pct(s.get("mem_used"), s.get("mem_total")),
        attr_fn=lambda s: {
            "used_gib": _gib(s.get("mem_used")),
            "total_gib": _gib(s.get("mem_total")),
        },
    ),
    ProxmoxSensorDescription(
        key="memory_used",
        translation_key="memory_used",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.get("mem_used"),
    ),
    ProxmoxSensorDescription(
        key="disk_usage",
        translation_key="disk_usage",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda s: pct(s.get("disk_used"), s.get("disk_total")),
        attr_fn=_disk_attrs,
        unrecorded=frozenset({"filesystems"}),
    ),
    ProxmoxSensorDescription(
        key="io_pressure",
        translation_key="io_pressure",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda s: s.get("pressure_io_some") if s.get("running") else 0.0,
        attr_fn=lambda s: {"full": s.get("pressure_io_full")},
        available_fn=lambda s, c: (
            (not s.get("running")) or s.get("pressure_io_some") is not None
        ),
        exists_fn=_pressure_exists,
    ),
    ProxmoxSensorDescription(
        key="cpu_pressure",
        translation_key="cpu_pressure",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s.get("pressure_cpu_some") if s.get("running") else 0.0,
        available_fn=lambda s, c: (
            (not s.get("running")) or s.get("pressure_cpu_some") is not None
        ),
        exists_fn=_pressure_exists,
    ),
    ProxmoxSensorDescription(
        key="memory_pressure",
        translation_key="memory_pressure",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s.get("pressure_mem_some") if s.get("running") else 0.0,
        attr_fn=lambda s: {"full": s.get("pressure_mem_full")},
        available_fn=lambda s, c: (
            (not s.get("running")) or s.get("pressure_mem_some") is not None
        ),
        exists_fn=_pressure_exists,
    ),
    ProxmoxSensorDescription(
        key="disk_read",
        translation_key="disk_read",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_rate("diskread_rate"),
    ),
    ProxmoxSensorDescription(
        key="disk_write",
        translation_key="disk_write",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_rate("diskwrite_rate"),
    ),
    ProxmoxSensorDescription(
        key="network_in",
        translation_key="network_in",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_rate("netin_rate"),
    ),
    ProxmoxSensorDescription(
        key="network_out",
        translation_key="network_out",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_rate("netout_rate"),
    ),
    ProxmoxSensorDescription(
        key="last_boot",
        translation_key="last_boot",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: boot_time(s.get("uptime")) if s.get("running") else None,
    ),
    ProxmoxSensorDescription(
        key="swap_usage",
        translation_key="swap_usage",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda s: (
            pct(s.get("swap_used"), s.get("swap_total")) if s.get("running") else 0.0
        ),
        exists_fn=lambda s, c: s.get("type") == "lxc",
        available_fn=lambda s, c: (not s.get("running")) or bool(s.get("swap_total")),
    ),
    ProxmoxSensorDescription(
        key="network_received",
        translation_key="network_received",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=2,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda s: s.get("netin_total"),
    ),
    ProxmoxSensorDescription(
        key="network_sent",
        translation_key="network_sent",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=2,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda s: s.get("netout_total"),
    ),
    ProxmoxSensorDescription(
        key="disk_read_total",
        translation_key="disk_read_total",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=2,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s.get("diskread_total"),
    ),
    ProxmoxSensorDescription(
        key="disk_written_total",
        translation_key="disk_written_total",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=2,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s.get("diskwrite_total"),
    ),
    # --- info ---------------------------------------------------------------
    ProxmoxSensorDescription(
        key="ip_address",
        translation_key="ip_address",
        value_fn=lambda s: s.get("primary_ip"),
        attr_fn=lambda s: {
            "addresses": s.get("ip_addresses") or None,
            "mac_addresses": s.get("mac_addresses") or None,
            "note": "enable the QEMU guest agent to report VM IP addresses"
            if s.get("type") == "qemu" and not s.get("agent")
            else None,
        },
        unrecorded=frozenset({"addresses", "mac_addresses"}),
    ),
    ProxmoxSensorDescription(
        key="os",
        translation_key="os",
        value_fn=lambda s: s.get("os"),
        attr_fn=lambda s: {
            "kernel": s.get("kernel"),
            "hostname": s.get("hostname"),
            "ostype": s.get("ostype"),
        },
    ),
    ProxmoxSensorDescription(
        key="node",
        translation_key="node",
        value_fn=lambda s: s.get("node"),
    ),
    ProxmoxSensorDescription(
        key="vcpus",
        translation_key="vcpus",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.get("maxcpu"),
    ),
    ProxmoxSensorDescription(
        key="memory_size",
        translation_key="memory_size",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.get("mem_total"),
    ),
    ProxmoxSensorDescription(
        key="disk_size",
        translation_key="disk_size",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.get("maxdisk"),
    ),
    ProxmoxSensorDescription(
        key="backup_status",
        translation_key="backup_status",
        device_class=SensorDeviceClass.ENUM,
        options=["ok", "warning", "failed", "running", "none"],
        value_fn=_guest_backup_status,
        attr_fn=_guest_backup_attrs,
        available_fn=lambda s, c: c.data.backups_available,
    ),
    ProxmoxSensorDescription(
        key="last_backup",
        translation_key="last_backup",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda s: (s.get("backup") or {}).get("last_success"),
        available_fn=lambda s, c: c.data.backups_available,
    ),
)

STORAGE_SENSORS: tuple[ProxmoxSensorDescription, ...] = (
    ProxmoxSensorDescription(
        key="usage",
        translation_key="storage_usage",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda s: pct(s.get("used"), s.get("total")),
        attr_fn=lambda s: {
            "used_gib": _gib(s.get("used")),
            "total_gib": _gib(s.get("total")),
            "type": s.get("plugintype"),
            "content": s.get("content"),
            "shared": s.get("shared"),
            "status": s.get("status"),
        },
        available_fn=lambda s, c: (
            s.get("status") == "available" and bool(s.get("total"))
        ),
    ),
)

# ----------------------------------------------------------------------------
# PBS
# ----------------------------------------------------------------------------


def _pbs_failed_attrs(s: Subject) -> dict[str, Any]:
    tasks = s["_data"].failed_tasks or []
    return {
        "warnings": sum(1 for t in tasks if t["state"] == "warning"),
        "tasks": [
            {
                "type": t["type"],
                "id": t["id"],
                "status": t["status"],
                "end": t["end"],
            }
            for t in tasks[:MAX_ATTR_ITEMS]
        ],
    }


SERVER_SENSORS: tuple[ProxmoxSensorDescription, ...] = (
    *HOST_SENSORS,
    ProxmoxSensorDescription(
        key="pbs_version",
        translation_key="pbs_version",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s["_data"].version,
    ),
    ProxmoxSensorDescription(
        key="failed_tasks",
        translation_key="failed_tasks",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: sum(
            1 for t in s["_data"].failed_tasks or [] if t["state"] == "error"
        ),
        attr_fn=_pbs_failed_attrs,
        available_fn=lambda s, c: s["_data"].failed_tasks is not None,
        unrecorded=frozenset({"tasks"}),
    ),
)


def _gc_state(s: Subject) -> str | None:
    for job in s.get("jobs") or []:
        if job["kind"] == "gc":
            return job["state"]
    return None


def _gc_attrs(s: Subject) -> dict[str, Any]:
    for job in s.get("jobs") or []:
        if job["kind"] == "gc":
            return {
                "status": job["status"],
                "last_run": job["last_run"],
                "next_run": job["next_run"],
                "pending_gib": _gib(s.get("gc_pending_bytes")),
                "removed_gib": _gib(s.get("gc_removed_bytes")),
            }
    return {}


DATASTORE_SENSORS: tuple[ProxmoxSensorDescription, ...] = (
    ProxmoxSensorDescription(
        key="usage",
        translation_key="datastore_usage",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda s: s.get("usage"),
        attr_fn=lambda s: {
            "used_gib": _gib(s.get("used")),
            "available_gib": _gib(s.get("avail")),
            "total_gib": _gib(s.get("total")),
            "error": s.get("error"),
            "mount_status": s.get("mount_status"),
        },
    ),
    ProxmoxSensorDescription(
        key="used",
        translation_key="datastore_used",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.TEBIBYTES,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.get("used"),
    ),
    ProxmoxSensorDescription(
        key="available",
        translation_key="datastore_available",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.TEBIBYTES,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.get("avail"),
    ),
    ProxmoxSensorDescription(
        key="estimated_full",
        translation_key="estimated_full",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda s: s.get("estimated_full"),
    ),
    ProxmoxSensorDescription(
        key="snapshots",
        translation_key="snapshots",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.get("snapshots"),
        attr_fn=lambda s: {
            "groups": s.get("groups"),
            "unverified": s.get("unverified"),
        },
        available_fn=lambda s, c: s.get("snapshots") is not None,
    ),
    ProxmoxSensorDescription(
        key="last_backup",
        translation_key="last_backup",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda s: s.get("last_backup"),
        attr_fn=lambda s: {
            "groups": dict(sorted((s.get("group_last_backup") or {}).items())[:200])
        },
        available_fn=lambda s, c: s.get("snapshots") is not None,
        unrecorded=frozenset({"groups"}),
    ),
    ProxmoxSensorDescription(
        key="failed_verifications",
        translation_key="failed_verifications",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: len(s.get("failed_verifications") or []),
        attr_fn=lambda s: {
            "snapshots": (s.get("failed_verifications") or [])[:MAX_ATTR_ITEMS]
        },
        available_fn=lambda s, c: s.get("snapshots") is not None,
        unrecorded=frozenset({"snapshots"}),
    ),
    ProxmoxSensorDescription(
        key="task_errors",
        translation_key="task_errors",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: sum(
            1 for t in s.get("task_errors") or [] if t["state"] == "error"
        ),
        attr_fn=lambda s: {
            "warnings": sum(
                1 for t in s.get("task_errors") or [] if t["state"] == "warning"
            ),
            "tasks": [
                {
                    "type": t["type"],
                    "id": t["id"],
                    "status": t["status"],
                    "end": t["end"],
                }
                for t in (s.get("task_errors") or [])[:MAX_ATTR_ITEMS]
            ],
            "failed_jobs": [
                f"{j['kind']} {j['id']}: {j['status']}"
                for j in s.get("failed_jobs") or []
            ],
        },
        available_fn=lambda s, c: s.get("task_errors") is not None,
        unrecorded=frozenset({"tasks"}),
    ),
    ProxmoxSensorDescription(
        key="gc_status",
        translation_key="gc_status",
        device_class=SensorDeviceClass.ENUM,
        options=["ok", "warning", "error", "unknown", "running", "never"],
        value_fn=_gc_state,
        attr_fn=_gc_attrs,
    ),
    ProxmoxSensorDescription(
        key="dedup_factor",
        translation_key="dedup_factor",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.get("dedup_factor"),
    ),
)


class ProxmoxSensor(ProxmoxEntity, SensorEntity):
    """A Proxmox sensor."""

    entity_description: ProxmoxSensorDescription

    def __init__(self, coordinator, description, kind, key) -> None:
        super().__init__(coordinator, description, kind, key)
        self._unrecorded_attributes = description.unrecorded

    @property
    def native_value(self) -> StateType | datetime:
        subject = self.subject
        return None if subject is None else self.entity_description.value_fn(subject)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        subject = self.subject
        if subject is None or self.entity_description.attr_fn is None:
            return None
        attrs = self.entity_description.attr_fn(subject)
        return {k: v for k, v in attrs.items() if v is not None} or None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ProxmoxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensors."""
    coordinator = entry.runtime_data
    if coordinator.kind == KIND_PVE:
        factories = [
            (CLUSTER, CLUSTER_SENSORS, ProxmoxSensor),
            (NODE, NODE_SENSORS, ProxmoxSensor),
            (GUEST, GUEST_SENSORS, ProxmoxSensor),
            (STORAGE, STORAGE_SENSORS, ProxmoxSensor),
        ]
    else:
        factories = [
            (SERVER, SERVER_SENSORS, ProxmoxSensor),
            (DATASTORE, DATASTORE_SENSORS, ProxmoxSensor),
        ]
    entry.async_on_unload(
        setup_dynamic_entities(coordinator, async_add_entities, factories)
    )
