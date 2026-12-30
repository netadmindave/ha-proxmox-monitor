"""Binary sensors for Proxmox VE and Proxmox Backup Server."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProxmoxConfigEntry
from .const import FEATURE_UPDATES, KIND_PVE, MAX_ATTR_ITEMS
from .entity import (
    CLUSTER,
    DATASTORE,
    GUEST,
    NODE,
    SERVER,
    Coordinator,
    ProxmoxEntity,
    setup_dynamic_entities,
)

PARALLEL_UPDATES = 0

Subject = dict[str, Any]


@dataclass(frozen=True, kw_only=True)
class ProxmoxBinarySensorDescription(BinarySensorEntityDescription):
    """Binary sensor description with accessors into the subject dict."""

    is_on_fn: Callable[[Subject], bool | None]
    attr_fn: Callable[[Subject], dict[str, Any]] | None = None
    available_fn: Callable[[Subject, Coordinator], bool] | None = None
    exists_fn: Callable[[Subject, Coordinator], bool] | None = None
    unrecorded: frozenset[str] = frozenset()


def _updates_on(s: Subject) -> bool | None:
    pkgs = s.get("updates")
    return None if pkgs is None else len(pkgs) > 0


def _updates_available(s: Subject, c: Coordinator) -> bool:
    return c.features.allowed(FEATURE_UPDATES) and s.get("updates") is not None


def _task_list(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "status": t.get("status"),
            "start": t.get("start"),
            "end": t.get("end"),
            "guests": t.get("guests"),
            "errors": t.get("errors") or None,
        }
        for t in tasks[:MAX_ATTR_ITEMS]
    ]


# ---------------------------------------------------------------- PVE cluster


def _cluster_backup_problem(s: Subject) -> bool | None:
    data = s["_data"]
    if not data.backups_available:
        return None
    if any(g.get("backup_problem") for g in data.guests.values()):
        return True
    return any(t["failed_tasks"] for t in data.backup_tasks.values())


def _cluster_backup_attrs(s: Subject) -> dict[str, Any]:
    data = s["_data"]
    return {
        "guests": {
            f"{g['vmid']} {g['name']}": "; ".join(g["backup_problem_reasons"])
            for g in sorted(data.guests.values(), key=lambda g: g["vmid"])
            if g.get("backup_problem")
        },
        "failed_tasks": {
            node: _task_list(summary["failed_tasks"])
            for node, summary in data.backup_tasks.items()
            if summary["failed_tasks"]
        },
    }


CLUSTER_BINARY: tuple[ProxmoxBinarySensorDescription, ...] = (
    ProxmoxBinarySensorDescription(
        key="backup_problem",
        translation_key="backup_problem",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=_cluster_backup_problem,
        attr_fn=_cluster_backup_attrs,
        available_fn=lambda s, c: s["_data"].backups_available,
        unrecorded=frozenset({"guests", "failed_tasks"}),
    ),
    ProxmoxBinarySensorDescription(
        key="updates_available",
        translation_key="updates_available",
        device_class=BinarySensorDeviceClass.UPDATE,
        is_on_fn=lambda s: any(n.get("updates") for n in s["_data"].nodes.values()),
        available_fn=lambda s, c: (
            c.features.allowed(FEATURE_UPDATES)
            and any(n.get("updates") is not None for n in s["_data"].nodes.values())
        ),
    ),
    ProxmoxBinarySensorDescription(
        key="nodes_offline",
        translation_key="nodes_offline",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda s: any(not n["online"] for n in s["_data"].nodes.values()),
        attr_fn=lambda s: {
            "offline": [
                n for n, d in sorted(s["_data"].nodes.items()) if not d["online"]
            ]
        },
    ),
)

# ---------------------------------------------------------------- PVE node


def _node_tasks(c: Coordinator, node: str) -> dict[str, Any]:
    return c.data.backup_tasks.get(node) or {}


class _NodeBinary(ProxmoxEntity, BinarySensorEntity):
    """Node binary sensors may need the coordinator (backup task summary)."""

    entity_description: ProxmoxBinarySensorDescription

    def __init__(self, coordinator, description, kind, key) -> None:
        super().__init__(coordinator, description, kind, key)
        self._unrecorded_attributes = description.unrecorded

    def _subject_plus(self) -> Subject | None:
        subject = self.subject
        if subject is None:
            return None
        return {**subject, "_tasks": _node_tasks(self.coordinator, self._key)}

    @property
    def is_on(self) -> bool | None:
        s = self._subject_plus()
        return None if s is None else self.entity_description.is_on_fn(s)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        s = self._subject_plus()
        if s is None or self.entity_description.attr_fn is None:
            return None
        attrs = self.entity_description.attr_fn(s)
        return {k: v for k, v in attrs.items() if v is not None} or None


def _last_task_attrs(s: Subject) -> dict[str, Any]:
    last = s["_tasks"].get("last_task")
    if not last:
        return {}
    return {
        "last_status": last["status"],
        "last_start": last["start"],
        "last_end": last["end"],
        "last_guests": last["guests"],
    }


NODE_BINARY: tuple[ProxmoxBinarySensorDescription, ...] = (
    ProxmoxBinarySensorDescription(
        key="online",
        translation_key="online",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        is_on_fn=lambda s: s.get("online"),
    ),
    ProxmoxBinarySensorDescription(
        key="updates_available",
        translation_key="updates_available",
        device_class=BinarySensorDeviceClass.UPDATE,
        is_on_fn=_updates_on,
        available_fn=_updates_available,
    ),
    ProxmoxBinarySensorDescription(
        key="backup_running",
        translation_key="backup_running",
        device_class=BinarySensorDeviceClass.RUNNING,
        is_on_fn=lambda s: bool(s["_tasks"].get("running")),
        attr_fn=_last_task_attrs,
        available_fn=lambda s, c: c.data.backups_available,
    ),
    ProxmoxBinarySensorDescription(
        key="backup_job_failed",
        translation_key="backup_job_failed",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda s: bool(s["_tasks"].get("failed_tasks")),
        attr_fn=lambda s: {"tasks": _task_list(s["_tasks"].get("failed_tasks") or [])},
        available_fn=lambda s, c: c.data.backups_available,
        unrecorded=frozenset({"tasks"}),
    ),
)

# ---------------------------------------------------------------- PVE guest

GUEST_BINARY: tuple[ProxmoxBinarySensorDescription, ...] = (
    ProxmoxBinarySensorDescription(
        key="running",
        translation_key="running",
        device_class=BinarySensorDeviceClass.RUNNING,
        is_on_fn=lambda s: s.get("running"),
    ),
    ProxmoxBinarySensorDescription(
        key="backup_problem",
        translation_key="backup_problem",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda s: s.get("backup_problem"),
        attr_fn=lambda s: {"reasons": s.get("backup_problem_reasons") or None},
        available_fn=lambda s, c: s.get("backup_problem") is not None,
    ),
)

GUEST_BINARY = (
    *GUEST_BINARY,
    ProxmoxBinarySensorDescription(
        key="start_at_boot",
        translation_key="start_at_boot",
        entity_category=EntityCategory.DIAGNOSTIC,
        is_on_fn=lambda s: s.get("onboot"),
        available_fn=lambda s, c: s.get("onboot") is not None,
    ),
    ProxmoxBinarySensorDescription(
        key="guest_agent",
        translation_key="guest_agent",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        is_on_fn=lambda s: bool(s.get("agent_running")),
        exists_fn=lambda s, c: s.get("type") == "qemu",
        available_fn=lambda s, c: s.get("onboot") is not None,
    ),
)

# ---------------------------------------------------------------- PBS


def _server_problem(s: Subject) -> bool:
    data = s["_data"]
    if any(ds.get("problem") for ds in data.datastores.values()):
        return True
    return any(t["state"] == "error" for t in data.failed_tasks or [])


SERVER_BINARY: tuple[ProxmoxBinarySensorDescription, ...] = (
    ProxmoxBinarySensorDescription(
        key="updates_available",
        translation_key="updates_available",
        device_class=BinarySensorDeviceClass.UPDATE,
        is_on_fn=_updates_on,
        available_fn=_updates_available,
    ),
    ProxmoxBinarySensorDescription(
        key="backup_problem",
        translation_key="backup_problem",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=_server_problem,
        attr_fn=lambda s: {
            "datastores": {
                name: ds["problem_reasons"]
                for name, ds in sorted(s["_data"].datastores.items())
                if ds.get("problem")
            }
        },
    ),
)

DATASTORE_BINARY: tuple[ProxmoxBinarySensorDescription, ...] = (
    ProxmoxBinarySensorDescription(
        key="problem",
        translation_key="datastore_problem",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda s: s.get("problem"),
        attr_fn=lambda s: {"reasons": s.get("problem_reasons") or None},
    ),
)


class ProxmoxBinarySensor(ProxmoxEntity, BinarySensorEntity):
    """A Proxmox binary sensor."""

    entity_description: ProxmoxBinarySensorDescription

    def __init__(self, coordinator, description, kind, key) -> None:
        super().__init__(coordinator, description, kind, key)
        self._unrecorded_attributes = description.unrecorded

    @property
    def is_on(self) -> bool | None:
        subject = self.subject
        return None if subject is None else self.entity_description.is_on_fn(subject)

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
    """Set up binary sensors."""
    coordinator = entry.runtime_data
    if coordinator.kind == KIND_PVE:
        factories = [
            (CLUSTER, CLUSTER_BINARY, ProxmoxBinarySensor),
            (NODE, NODE_BINARY, _NodeBinary),
            (GUEST, GUEST_BINARY, ProxmoxBinarySensor),
        ]
    else:
        factories = [
            (SERVER, SERVER_BINARY, ProxmoxBinarySensor),
            (DATASTORE, DATASTORE_BINARY, ProxmoxBinarySensor),
        ]
    entry.async_on_unload(
        setup_dynamic_entities(coordinator, async_add_entities, factories)
    )
