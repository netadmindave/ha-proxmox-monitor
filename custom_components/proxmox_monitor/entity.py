"""Base entity, device registry helpers and dynamic entity management."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, KIND_PVE, MANUFACTURER
from .coordinator import PbsCoordinator, PveCoordinator

# Subject kinds
CLUSTER = "cluster"
NODE = "node"
GUEST = "guest"
STORAGE = "storage"
SERVER = "server"
DATASTORE = "datastore"

type Coordinator = PveCoordinator | PbsCoordinator


def _base_url(coordinator: Coordinator) -> str:
    entry = coordinator.config_entry
    host = entry.data[CONF_HOST]
    if host.count(":") > 1 and not host.startswith("["):
        host = f"[{host}]"
    return f"https://{host}:{entry.data[CONF_PORT]}"


def _pve_version(raw: str | None) -> str | None:
    # "pve-manager/9.0.10/abcdef" -> "9.0.10"
    if not raw:
        return None
    parts = raw.split("/")
    return parts[1] if len(parts) > 1 else raw


def get_subject(coordinator: Coordinator, kind: str, key: Any) -> dict[str, Any] | None:
    """Return the data dict an entity describes (None when it vanished)."""
    data = coordinator.data
    if data is None:
        return None
    if kind == CLUSTER:
        return {"_data": data}
    if kind == NODE:
        return data.nodes.get(key)
    if kind == GUEST:
        return data.guests.get(key)
    if kind == STORAGE:
        return data.storages.get(key)
    if kind == SERVER:
        return {**data.node, "updates": data.updates, "_data": data}
    if kind == DATASTORE:
        return data.datastores.get(key)
    return None


def device_info(coordinator: Coordinator, kind: str, key: Any) -> DeviceInfo:
    """Build the DeviceInfo for a subject."""
    entry = coordinator.config_entry
    eid = entry.entry_id
    url = _base_url(coordinator)

    if kind in (CLUSTER, SERVER):
        is_pve = coordinator.kind == KIND_PVE
        sw = coordinator.data.version if not is_pve and coordinator.data else None
        return DeviceInfo(
            identifiers={(DOMAIN, f"{eid}_{kind}")},
            name=entry.title,
            manufacturer=MANUFACTURER,
            model="Proxmox VE" if is_pve else "Proxmox Backup Server",
            sw_version=sw,
            configuration_url=url,
        )
    if kind == NODE:
        node = coordinator.data.nodes.get(key, {}) if coordinator.data else {}
        return DeviceInfo(
            identifiers={(DOMAIN, f"{eid}_node_{key}")},
            name=key,
            manufacturer=MANUFACTURER,
            model="Proxmox VE node",
            model_id=node.get("cpu_model"),
            sw_version=_pve_version(node.get("pveversion")),
            configuration_url=f"{url}/#v1:0:=node%2F{key}",
            via_device=(DOMAIN, f"{eid}_{CLUSTER}"),
        )
    if kind == GUEST:
        guest = coordinator.data.guests.get(key, {}) if coordinator.data else {}
        gtype = guest.get("type", "qemu")
        return DeviceInfo(
            identifiers={(DOMAIN, f"{eid}_guest_{key}")},
            name=guest.get("name") or str(key),
            manufacturer=MANUFACTURER,
            model="Virtual machine" if gtype == "qemu" else "LXC container",
            serial_number=str(key),
            configuration_url=f"{url}/#v1:0:={gtype}%2F{key}",
            via_device=(DOMAIN, f"{eid}_node_{guest.get('node')}")
            if guest.get("node")
            else (DOMAIN, f"{eid}_{CLUSTER}"),
        )
    if kind == STORAGE:
        storage = coordinator.data.storages.get(key, {}) if coordinator.data else {}
        if storage.get("node"):
            return device_info(coordinator, NODE, storage["node"])
        return device_info(coordinator, CLUSTER, None)
    if kind == DATASTORE:
        return DeviceInfo(
            identifiers={(DOMAIN, f"{eid}_ds_{key}")},
            name=f"Datastore {key}",
            manufacturer=MANUFACTURER,
            model="PBS datastore",
            configuration_url=f"{url}/#DataStore-{key}",
            via_device=(DOMAIN, f"{eid}_{SERVER}"),
        )
    raise ValueError(kind)


def device_identifiers_in_use(coordinator: Coordinator) -> set[str]:
    """Identifiers of every device the current data still describes."""
    eid = coordinator.config_entry.entry_id
    data = coordinator.data
    ids: set[str] = set()
    if data is None:
        return ids
    if coordinator.kind == KIND_PVE:
        ids.add(f"{eid}_{CLUSTER}")
        ids.update(f"{eid}_node_{n}" for n in data.nodes)
        ids.update(f"{eid}_guest_{v}" for v in data.guests)
    else:
        ids.add(f"{eid}_{SERVER}")
        ids.update(f"{eid}_ds_{s}" for s in data.datastores)
    return ids


def subjects(coordinator: Coordinator, kind: str) -> Iterable[Any]:
    """Keys of all current subjects of a kind."""
    data = coordinator.data
    if data is None:
        return []
    if kind in (CLUSTER, SERVER):
        return [None]
    if kind == NODE:
        return list(data.nodes)
    if kind == GUEST:
        return list(data.guests)
    if kind == STORAGE:
        return list(data.storages)
    if kind == DATASTORE:
        return list(data.datastores)
    return []


class ProxmoxEntity(CoordinatorEntity[Coordinator]):
    """Common base: unique ids, device info, availability."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: Coordinator,
        description: EntityDescription,
        kind: str,
        key: Any,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._kind = kind
        self._key = key
        eid = coordinator.config_entry.entry_id
        suffix = "" if key is None else f"_{key}"
        self._attr_unique_id = f"{eid}_{kind}{suffix}_{description.key}"
        self._attr_device_info = device_info(coordinator, kind, key)
        if kind == STORAGE:
            storage = coordinator.data.storages.get(key, {})
            self._attr_translation_placeholders = {
                "storage": storage.get("storage", str(key))
            }

    @property
    def subject(self) -> dict[str, Any] | None:
        return get_subject(self.coordinator, self._kind, self._key)

    @property
    def available(self) -> bool:
        if not super().available or self.subject is None:
            return False
        avail_fn = getattr(self.entity_description, "available_fn", None)
        if avail_fn is not None:
            return bool(avail_fn(self.subject, self.coordinator))
        return True


def setup_dynamic_entities(
    coordinator: Coordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
    factories: list[tuple[str, tuple[EntityDescription, ...], Callable[..., Entity]]],
) -> Callable[[], None]:
    """Add entities now and whenever new nodes/guests/storages/datastores appear."""
    known: set[tuple[str, Any, str]] = set()

    @callback
    def _add_new() -> None:
        new: list[Entity] = []
        for kind, descriptions, cls in factories:
            for key in subjects(coordinator, kind):
                subject = get_subject(coordinator, kind, key)
                for desc in descriptions:
                    ident = (kind, key, desc.key)
                    if ident in known:
                        continue
                    exists_fn = getattr(desc, "exists_fn", None)
                    if exists_fn is not None and not exists_fn(subject, coordinator):
                        continue
                    known.add(ident)
                    new.append(cls(coordinator, desc, kind, key))
        if new:
            async_add_entities(new)

    _add_new()
    return coordinator.async_add_listener(_add_new)
