"""Proxmox Monitor: read-only monitoring of Proxmox VE and Proxmox Backup Server."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_VERIFY_SSL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import ProxmoxClient
from .const import CONF_KIND, CONF_TOKEN_ID, CONF_TOKEN_SECRET, KIND_PVE
from .coordinator import PbsCoordinator, ProxmoxCoordinator, PveCoordinator

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.SENSOR,
    Platform.SWITCH,
]

type ProxmoxConfigEntry = ConfigEntry[ProxmoxCoordinator]


def build_client(hass: HomeAssistant, data: dict) -> ProxmoxClient:
    """Create an API client from config entry data."""
    session = async_get_clientsession(hass, verify_ssl=data.get(CONF_VERIFY_SSL, False))
    return ProxmoxClient(
        session,
        data[CONF_KIND],
        data[CONF_HOST],
        int(data[CONF_PORT]),
        data[CONF_TOKEN_ID],
        data[CONF_TOKEN_SECRET],
    )


async def async_setup_entry(hass: HomeAssistant, entry: ProxmoxConfigEntry) -> bool:
    """Set up a PVE or PBS entry."""
    client = build_client(hass, dict(entry.data))
    coordinator_cls = (
        PveCoordinator if entry.data[CONF_KIND] == KIND_PVE else PbsCoordinator
    )
    coordinator = coordinator_cls(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    _purge_control_entities(hass, entry, coordinator)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


def _purge_control_entities(
    hass: HomeAssistant, entry: ProxmoxConfigEntry, coordinator: ProxmoxCoordinator
) -> None:
    """Drop power buttons/switches that controls are no longer enabled for."""
    registry = er.async_get(hass)
    prefix = f"{entry.entry_id}_guest_"
    for ent in er.async_entries_for_config_entry(registry, entry.entry_id):
        if ent.domain not in (Platform.BUTTON, Platform.SWITCH):
            continue
        rest = ent.unique_id.removeprefix(prefix)
        vmid = rest.split("_", 1)[0]
        keep = (
            coordinator.kind == KIND_PVE
            and vmid.isdigit()
            and coordinator.controls_for(int(vmid))
        )
        if not keep:
            registry.async_remove(ent.entity_id)


async def _async_reload(hass: HomeAssistant, entry: ProxmoxConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ProxmoxConfigEntry) -> bool:
    """Unload an entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ProxmoxConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Allow deleting devices (e.g. destroyed VMs) that no longer exist."""
    from .entity import device_identifiers_in_use

    in_use = device_identifiers_in_use(entry.runtime_data)
    return not any(ident in in_use for _, ident in device.identifiers)
