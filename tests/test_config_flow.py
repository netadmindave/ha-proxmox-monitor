"""Config and options flow."""

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.proxmox_monitor.const import DOMAIN
from tests.test_pve import BASE, register

USER = {
    "host": "pve.local",
    "port": 8006,
    "token_id": "hass@pve!ha",
    "token_secret": "secret",
    "verify_ssl": False,
}


async def test_flow_pve(hass: HomeAssistant, aioclient_mock) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "pve"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pve"

    # malformed token id
    bad = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER, "token_id": "hass@pve"}
    )
    assert bad["errors"] == {"token_id": "invalid_token_id"}

    # rejected token
    aioclient_mock.get(f"{BASE}/version", status=401)
    bad = await hass.config_entries.flow.async_configure(bad["flow_id"], USER)
    assert bad["errors"] == {"base": "invalid_auth"}

    aioclient_mock.clear_requests()
    register(aioclient_mock)
    done = await hass.config_entries.flow.async_configure(bad["flow_id"], USER)
    assert done["type"] is FlowResultType.CREATE_ENTRY
    assert done["title"] == "Proxmox VE homelab"
    assert done["data"]["kind"] == "pve"
    await hass.async_block_till_done()

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    opts = await hass.config_entries.options.async_init(entry.entry_id)
    assert opts["type"] is FlowResultType.FORM
    opts = await hass.config_entries.options.async_configure(
        opts["flow_id"],
        {
            "scan_interval": 20,
            "slow_interval": 5,
            "backup_stale_hours": 200,
            "backup_lookback_days": 9,
            "flag_unscheduled": False,
            "guest_pressure": True,
        },
    )
    assert opts["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.runtime_data.options["backup_stale_hours"] == 200
