"""Power buttons for Proxmox VE guests (only when controls are enabled)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProxmoxConfigEntry
from .const import (
    ACTION_REBOOT,
    ACTION_RESET,
    ACTION_RESUME,
    ACTION_SHUTDOWN,
    ACTION_START,
    ACTION_STOP,
    ACTION_SUSPEND,
    KIND_PVE,
    QEMU_ONLY_ACTIONS,
)
from .entity import GUEST, Coordinator, ProxmoxEntity, setup_dynamic_entities

# One action at a time per entry; Proxmox queues them anyway
PARALLEL_UPDATES = 1

Subject = dict[str, Any]


@dataclass(frozen=True, kw_only=True)
class ProxmoxButtonDescription(ButtonEntityDescription):
    """A guest power action."""

    action: str
    when: Callable[[Subject], bool]

    def exists_fn(self, subject: Subject, coordinator: Coordinator) -> bool:
        if not coordinator.controls_for(subject["vmid"]):
            return False
        return self.action not in QEMU_ONLY_ACTIONS or subject["type"] == "qemu"

    def available_fn(self, subject: Subject, coordinator: Coordinator) -> bool:
        return subject.get("can_power") is not False and self.when(subject)


def _stopped(s: Subject) -> bool:
    return not s.get("running")


def _running(s: Subject) -> bool:
    return bool(s.get("running"))


GUEST_BUTTONS: tuple[ProxmoxButtonDescription, ...] = (
    ProxmoxButtonDescription(
        key="start", translation_key="start", action=ACTION_START, when=_stopped
    ),
    ProxmoxButtonDescription(
        key="shutdown",
        translation_key="shutdown",
        action=ACTION_SHUTDOWN,
        when=_running,
    ),
    ProxmoxButtonDescription(
        key="reboot", translation_key="reboot", action=ACTION_REBOOT, when=_running
    ),
    ProxmoxButtonDescription(
        key="stop", translation_key="stop", action=ACTION_STOP, when=_running
    ),
    ProxmoxButtonDescription(
        key="reset",
        translation_key="reset",
        action=ACTION_RESET,
        when=_running,
        entity_registry_enabled_default=False,
    ),
    ProxmoxButtonDescription(
        key="suspend",
        translation_key="suspend",
        action=ACTION_SUSPEND,
        when=lambda s: s.get("running") and s.get("status") == "running",
        entity_registry_enabled_default=False,
    ),
    ProxmoxButtonDescription(
        key="resume",
        translation_key="resume",
        action=ACTION_RESUME,
        when=lambda s: s.get("status") in ("paused", "suspended"),
        entity_registry_enabled_default=False,
    ),
)


class ProxmoxGuestButton(ProxmoxEntity, ButtonEntity):
    """Press to run a power action on a VM or container."""

    entity_description: ProxmoxButtonDescription

    async def async_press(self) -> None:
        await self.coordinator.async_guest_action(
            self._key, self.entity_description.action
        )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ProxmoxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up guest power buttons."""
    coordinator = entry.runtime_data
    if coordinator.kind != KIND_PVE or not coordinator.controls_enabled:
        return
    entry.async_on_unload(
        setup_dynamic_entities(
            coordinator,
            async_add_entities,
            [(GUEST, GUEST_BUTTONS, ProxmoxGuestButton)],
        )
    )
