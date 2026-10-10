"""Diagnostics for Proxmox Monitor."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import ProxmoxConfigEntry
from .const import CONF_TOKEN_SECRET

TO_REDACT = {CONF_TOKEN_SECRET}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ProxmoxConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    data = coordinator.data
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "options": dict(entry.options),
        "features": coordinator.features.state,
        "data": asdict(data) if data is not None else None,
    }
