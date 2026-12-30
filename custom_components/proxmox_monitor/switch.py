"""Power switch for Proxmox VE guests: on = start, off = graceful shutdown."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProxmoxConfigEntry
from .const import ACTION_SHUTDOWN, ACTION_START, KIND_PVE
from .entity import GUEST, Coordinator, ProxmoxEntity, setup_dynamic_entities

PARALLEL_UPDATES = 1

# How long to show the requested state before trusting Proxmox again
OPTIMISTIC_SECONDS = 180


@dataclass(frozen=True, kw_only=True)
class _PowerDescription(SwitchEntityDescription):
    """Description with the hooks setup_dynamic_entities looks for."""

    @staticmethod
    def exists_fn(subject: dict[str, Any], coordinator: Coordinator) -> bool:
        return coordinator.controls_for(subject["vmid"])

    @staticmethod
    def available_fn(subject: dict[str, Any], coordinator: Coordinator) -> bool:
        return subject.get("can_power") is not False


POWER = _PowerDescription(key="power", translation_key="power")


class ProxmoxPowerSwitch(ProxmoxEntity, SwitchEntity):
    """Running state of a guest, switchable."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self._requested: tuple[bool, float] | None = None

    @property
    def is_on(self) -> bool | None:
        subject = self.subject
        if subject is None:
            return None
        running = bool(subject.get("running"))
        if self._requested is not None:
            wanted, since = self._requested
            if running == wanted or time.monotonic() - since > OPTIMISTIC_SECONDS:
                self._requested = None
            else:
                return wanted
        return running

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._act(True, ACTION_START)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._act(False, ACTION_SHUTDOWN)

    async def _act(self, wanted: bool, action: str) -> None:
        self._requested = (wanted, time.monotonic())
        self.async_write_ha_state()
        try:
            await self.coordinator.async_guest_action(self._key, action)
        except Exception:
            self._requested = None
            self.async_write_ha_state()
            raise


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ProxmoxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up guest power switches."""
    coordinator = entry.runtime_data
    if coordinator.kind != KIND_PVE or not coordinator.controls_enabled:
        return
    entry.async_on_unload(
        setup_dynamic_entities(
            coordinator, async_add_entities, [(GUEST, (POWER,), ProxmoxPowerSwitch)]
        )
    )
